"""Bounded inspection copies. Audio streams never share an encoder or a mixer."""
from array import array
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


FORMATS = {".avi":"avi", ".dv":"dv", ".mov":"mov", ".mp4":"mov", ".m4v":"mov"}
MAX_MOVIE = 12 << 20
MAX_TRACKS = 4
MAX_WORK = 192 << 20


def _video(clip):
    return next((s for s in clip.get("streams", []) if s.get("codec_type") == "video"), {})


def _seekable(clip, w):
    """Fast path only for indexed intra-frame CFR material with a known zero origin."""
    v = _video(clip)
    return (v.get("codec_name") == "prores" and v.get("start_time") is not None
            and Fraction(v["start_time"]) == 0 and int(v.get("nb_frames") or 0) == clip["frames"]
            and Fraction(v.get("r_frame_rate","0")) == w.rate
            and Fraction(v.get("avg_frame_rate","0")) == w.rate
            and not clip.get("events",{}).get("cadence_break_frames")
            and all(str(t.get("codec","")).startswith("pcm_") and
                    t.get("start") is not None and Fraction(t["start"]) == 0
                    for t in clip.get("audio",[])))


def _audio(clip, start, w, side, number, notes):
    track = clip["audio"][number]
    rate, channels = track["rate"],track["channels"]
    label = f"{'AB'[side]} · track {number+1}"
    video = _video(clip)
    if (type(rate) is not int or not 8000 <= rate <= 96000 or type(channels) is not int
            or (channels,track.get("layout")) not in ((1,"mono"),(2,"stereo"))):
        notes.append(f"{label} has an unsupported or unknown channel layout or rate.")
        return None
    if track.get("start") is None or video.get("start_time") is None:
        notes.append(f"{label} timing is unknown.")
        return None
    # Convert the same video window to each native sample clock independently.
    # Preserve a delayed start as a MOV edit. Never pad an incomplete track.
    delta = Fraction(video["start_time"]) - Fraction(track["start"])
    origin = round((start/w.rate + delta)*rate)
    first = max(0,origin)
    expected = origin + round(w.frames*rate/w.rate)
    end = min(track["samples"],expected)
    if end <= first:
        notes.append(f"{label} has no samples in this window.")
        return None
    if first > origin:
        notes.append(f"{label} starts {(first-origin)*1000/rate:.2f} ms into this excerpt.")
    if end < expected:
        notes.append(f"{label} ends {(expected-end)*1000/rate:.2f} ms before the picture.")
    return dict(side=side,track=number,rate=rate,channels=channels,layout=track["layout"],
                first=first,count=end-first,delay=first-origin)


def _peaks(raw, track, w):
    """Use the same amplitude scale and video-time bins for every native channel."""
    values = array("i",raw)
    if sys.byteorder != "little":
        values.byteswap()
    size = round(w.frames*track["rate"]/w.rate)
    result = []
    for i in range(track["channels"]):
        channel = values[i::track["channels"]]
        peaks = []
        for k in range(360):
            a,b = (max(0,size*n//360-track["delay"]) for n in (k,k+1))
            part = channel[a:b]
            peaks.append(round(max(map(abs,part))*100/2**31,3) if part else None)
        result.append(peaks)
    return result


def _refine(a,b,raw_a,raw_b):
    """First and last different native PCM samples, without inferring a continuous fault."""
    if any(a[k] != b[k] for k in ("rate","channels","layout","delay")):
        return None
    width = a["channels"]*4
    n = min(a["count"],b["count"])
    if raw_a[:n*width] == raw_b[:n*width]:
        return None
    def different(i):
        return raw_a[i*width:(i+1)*width] != raw_b[i*width:(i+1)*width]
    first = next(i for i in range(n) if different(i))
    last = next(i for i in reversed(range(n)) if different(i))
    return dict(first=(first+a["delay"])/a["rate"],end=(last+1+a["delay"])/a["rate"],
                a=a["first"]+first,b=b["first"]+first,rate=a["rate"])


def _inspect(path, w, track):
    info = subprocess.run(["ffprobe","-v","error","-count_frames","-show_streams","-of","json",str(path)],
                          check=True,capture_output=True,timeout=30)
    streams = json.loads(info.stdout)["streams"]
    video = streams[0]
    if (info.stderr or video["codec_name"] != "h264" or int(video["nb_read_frames"]) != w.frames
            or abs(float(Fraction(video["avg_frame_rate"])-w.rate)) > .01
            or len(streams) != 1+int(track is not None) or not 0 < path.stat().st_size < MAX_MOVIE):
        raise ValueError("Unexpected movie size, frame count or cadence")
    if track:
        audio = streams[1]
        rate = track["rate"]
        # AAC packets can encompass part of an extra frame. Check the container
        # presentation interval separately from the native PCM used for evidence.
        if (audio["codec_name"] != "aac" or audio["channels"] != track["channels"]
                or int(audio["sample_rate"]) != rate or int(audio["nb_read_frames"]) < 1
                or abs(float(audio["start_time"])*rate-track["delay"]) > 1025
                or abs(float(audio["duration"])*rate-track["count"]) > 1025):
            raise ValueError("Unexpected channel count or preview audio timing")


def _capture(work, fds, clips, w, tracks, indices, fast):
    base = work/"picture.mp4"
    cmd = ["ffmpeg","-nostdin","-hide_banner","-nostats","-v","repeat+level+info","-xerror",
           "-filter_complex_threads","2"]
    if fast:
        cmd.append("-copyts")
    graph, extra = [], []
    unit = f"{w.rate.denominator}/{w.rate.numerator}"
    for i,(fd,clip,start) in enumerate(zip(fds,clips,w.starts)):
        fmt = FORMATS[Path(clip["path"]).suffix.lower()]
        if fast:
            cmd += ["-ss",str(max(0,int(start/w.rate)-2))]
        cmd += ["-threads","2","-protocol_whitelist","file","-f",fmt,"-i",f"/dev/fd/{fd}"]
        trim = "pts" if fast else "frame"
        # Verify every sought frame against the scan's presentation clock.
        chain = (f"[{i}:v:0]settb=expr={unit},trim=start_{trim}={start}:end_{trim}={start+w.frames},"
                 f"showinfo@v{i}=checksum=0,setpts=N")
        if indices:
            graph.append(chain+f",split=2[p{i}][s{i}]")
            select = "+".join(f"eq(n,{n})" for n in indices)
            graph.append(f"[s{i}]select='{select}'[still{i}]")
            extra += ["-map",f"[still{i}]","-fps_mode","passthrough","-threads","1",
                      "-c:v","png","-pix_fmt","rgb24",str(work/f"still{i}-%02d.png")]
            chain = f"[p{i}]null"
        field = _video(clip).get("field_order")
        if field in ("tt","bb","tb","bt"):
            parity = "tff" if field.endswith("t") else "bff"
            chain += f",bwdif=mode=send_frame:parity={parity},settb=expr={unit},setpts=N"
        graph.append(chain+",scale=w='max(2,2*trunc(min(512,384*dar)/2))':"
                     "h='max(2,2*trunc(min(384,512/dar)/2))':flags=lanczos,"
                     f"setsar=1,pad=512:384:(ow-iw)/2:(oh-ih)/2,format=yuv420p[v{i}]")
    graph.append("[v0][v1]hstack=inputs=2:shortest=1[v]")
    for n,t in enumerate(tracks):
        first = t["first"]
        trim = "pts" if fast else "sample"
        graph.append(f"[{t['side']}:a:{t['track']}]asettb=1/{t['rate']},"
                     f"atrim=start_{trim}={first}:end_{trim}={first+t['count']},"
                     f"ashowinfo@a{n},asetpts=N/SR/TB[a{n}]")
        extra += ["-map",f"[a{n}]","-c:a","pcm_s32le","-f","s32le",str(work/f"{n}.raw")]
    # hstack can leave the last packet with zero duration, hiding it in MP4.
    # Set one frame's duration in muxer ticks without altering PTS or frame count.
    cmd += ["-filter_complex",";".join(graph),"-map","[v]","-map_metadata","-1","-map_chapters","-1",
            "-fps_mode","passthrough","-enc_time_base:v",unit,"-c:v","libx264",
            "-bsf:v",f"setts=duration=round(({unit})/TB)",
            "-threads","2","-g",str(max(1,round(w.rate/2))),"-preset","veryfast","-crf","18",
            "-maxrate","5M","-bufsize","6M","-bf","0","-movflags","+faststart","-fs",str(MAX_MOVIE),str(base)]
    proc = subprocess.run(cmd+extra,pass_fds=tuple(fds),capture_output=True,timeout=180)
    log = proc.stderr
    if proc.returncode or any(b"Concealing bitstream errors" not in line for line in log.splitlines()
                              if b"[error]" in line or b"[fatal]" in line):
        raise ValueError("Could not decode both recordings reliably")
    if fast:
        def pts(name):
            return [int(x) for x in re.findall(rb"showinfo@"+name.encode()+rb" [^\n]+?n:\s*\d+ pts:\s*(-?\d+)",log)]
        for i,start in enumerate(w.starts):
            if pts(f"v{i}") != list(range(start,start+w.frames)):
                raise ValueError("Seek did not reach the requested picture")
        for n,t in enumerate(tracks):
            if pts(f"a{n}")[:1] != [t["first"]]:
                raise ValueError("Seek did not reach the requested sound")
    return base, b"Concealing bitstream errors" in log


def _name(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()+path.suffix


def movie(work, fds, clips, w):
    notes, tracks, stills, assets = [], [], [], {}
    for i,c in enumerate(clips):
        audio = c.get("audio",[])
        if not audio:
            notes.append(f"{'AB'[i]} has no audio stream.")
        if len(audio) > MAX_TRACKS:
            notes.append(f"{'AB'[i]} has {len(audio)} tracks. Only the first {MAX_TRACKS} are available.")
        for j in range(min(MAX_TRACKS,len(audio))):
            t = _audio(c,w.starts[i],w,i,j,notes)
            if t:
                tracks.append(t)
    indices = set()
    if w.kind == "Picture" and w.total <= 5:
        for x,y in w.marks:
            indices.update(range(max(0,x-1),min(w.frames,y+1)))
    # Keep full-resolution RGB stills separate from the deinterlaced player.
    if indices and any(int(_video(c).get("width",0))*int(_video(c).get("height",0)) > 1280*720 for c in clips):
        notes.append("Full-size stills exceed the SD preview budget.")
        indices.clear()
    fast = all(_seekable(c,w) for c in clips) and max(w.starts) > w.rate*3
    base,concealed = _capture(work,fds,clips,w,tracks,sorted(indices),fast)
    for n,frame in enumerate(sorted(indices),1):
        paths = [work/f"still{i}-{n:02d}.png" for i in range(2)]
        images = [_name(p) for p in paths]
        assets.update(zip(images,paths))
        stills.append(dict(frame=frame,images=images))
    if not tracks:
        _inspect(base,w,None)
        assets[_name(base)] = base
    raw = {}
    for n,t in enumerate(tracks):
        pcm = work/f"{n}.raw"
        if pcm.stat().st_size != t["count"]*t["channels"]*4:
            raise ValueError("Decoded audio sample count changed")
        data = raw[t["side"],t["track"]] = pcm.read_bytes()
        t["peaks"] = _peaks(data,t,w)
        dst = work/f"listen-{n}.mp4"
        # Each selection gets the very same compressed H.264 stream and one
        # unaltered channel layout. Native media playback works even on file://.
        subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(base),
                        "-itsoffset",str(t["delay"]/t["rate"]),"-f","s32le","-ar",str(t["rate"]),
                        "-ac",str(t["channels"]),"-i",str(pcm),"-map","0:v:0","-map","1:a:0",
                        "-map_metadata","-1","-c:v","copy","-c:a","aac","-b:a","256k",
                        "-movflags","+faststart",str(dst)],check=True,capture_output=True,timeout=30)
        _inspect(dst,w,t)
        t["file"] = _name(dst)
        assets[t["file"]] = dst
    for t in tracks:
        if t["side"] == 0:
            peer = next((x for x in tracks if x["side"] == 1 and x["track"] == t["track"]),None)
            if peer:
                key = t["track"]
                t["pcm"] = _refine(t,peer,raw[0,key],raw[1,key])
    if sum(f.stat().st_size for f in work.iterdir()) > MAX_WORK:
        raise ValueError("Playback workspace limit exceeded")
    sample = dict(tracks=tracks,stills=stills,notes=notes,concealed=concealed,seek=fast,
                  picture=None if tracks else _name(base))
    return sample,assets
