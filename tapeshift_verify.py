#!/usr/bin/env python3
"""Read-only archive audit. Reports only; never mutates media."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from time import monotonic
from functools import cached_property
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
import sqlite3
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from tapeshift_cache import Cache, fingerprint, workspace
from tapeshift_dv import analyze as analyze_dv
from tapeshift_manifest import verify_records
from tapeshift_qc import MAX_PREVIEWS, add_previews, report_html

VIDEO = {".avi", ".dv", ".mov", ".m4v", ".mp4"}
SOURCE = {".avi", ".dv"}
SUFFIX = re.compile(r"_(deinterlaced|interlaced|proxy)(?:_\d+)?$", re.I)
ID = re.compile(r"^(.*?\d{4}-\d{2}-\d{2}_\d{6})_([0-9a-f]{8})$", re.I)


def identity(path):
    stem = path.stem
    match = SUFFIX.search(stem)
    variant = ("source" if path.suffix.lower() in SOURCE else
               "proxy" if path.parent.name.lower() == "proxies" else
               match.group(1).lower() if match else "derivative")
    base = stem[:match.start()] if match else stem
    m = ID.match(base)
    return base, m.group(1) if m else base, m.group(2) if m else None, variant


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def run(cmd, **kw):
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, **kw)


def fraction(value):
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def video_rate(video):
    # FFprobe may give raw DV a stream clock (e.g. 60000/1) as avg_frame_rate.
    # Use the nominal SD DV rate only when it agrees with the video standard.
    if video.get("codec_name") == "dvvideo":
        nominal = {480: Fraction(30000, 1001), 576: Fraction(25)}.get(video.get("height"))
        if nominal and fraction(video.get("r_frame_rate")) == nominal:
            return nominal
    return fraction(video.get("avg_frame_rate"))


def signature(pixels):
    # 9x8 grayscale dHash plus mean luminance, one signature per decoded frame.
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (pixels[y*9+x] > pixels[y*9+x+1])
    return bits, sum(pixels) // 72


@dataclass
class Clip:
    path: Path
    size: int = 0
    sha: str = ""
    probe: dict = field(default_factory=dict)
    frames: list = field(default_factory=list)
    perceptual: list = field(default_factory=list)
    audio: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    rate: Fraction = Fraction(0)
    video: dict = field(default_factory=dict)
    first_pts: Fraction = Fraction(0)
    stat_snapshot: tuple = ()
    dv: dict = field(default_factory=dict)
    manifest: dict = field(default_factory=dict)
    cache_hit: bool = False
    cacheable: bool = False
    inferred_layout: bool = False

    @property
    def cache_key(self):
        return (self.sha, self.size, self.path.suffix.lower())

    def checkpoint(self):
        # PCM is ephemeral. Retain audio hashes and structural facts.
        return dict(frames=self.frames, perceptual=self.perceptual, dv=self.dv,
                    streams=self.probe["streams"], rate=str(self.rate), first_pts=str(self.first_pts),
                    audio=self.track_info(), issues=self.issues, notes=self.notes,
                    inferred_layout=self.inferred_layout)

    def restore(self, data, scratch, index):
        self.frames = data["frames"]
        self.perceptual = [tuple(sig) for sig in data["perceptual"]]
        self.dv, self.issues, self.notes = data["dv"], data["issues"], data["notes"]
        self.probe = {"streams": data["streams"]}
        self.video = next(s for s in data["streams"] if s.get("codec_type") == "video")
        self.rate, self.first_pts = Fraction(data["rate"]), Fraction(data["first_pts"])
        self.audio = [dict(track, pcm=scratch / f"{index}-{j}.pcm")
                      for j, track in enumerate(data["audio"])]
        self.inferred_layout = data["inferred_layout"]
        self.cache_hit = self.cacheable = True

    def track_info(self):
        return [{k:v for k,v in a.items() if k != "pcm"} for a in self.audio]

    @cached_property
    def exact_anchors(self):
        return anchors(self.frames)

    @cached_property
    def visual_anchors(self):
        return visual_anchors(self.perceptual)

    @property
    def variant(self):
        return identity(self.path)[3]

    @property
    def clean(self):
        return bool(self.sha and self.frames and self.rate and not self.issues)

    def summary(self, root):
        base, prefix, uid, variant = identity(self.path)
        return dict(path=str(self.path.relative_to(root)), bytes=self.size,
                    sha256=self.sha, capture_key=base, recording_prefix=prefix,
                    unique_id=uid, variant=variant, rate=str(self.rate),
                    frames=len(self.frames), duration=float(len(self.frames)/self.rate)
                    if self.rate else None, issues=self.issues, notes=self.notes,
                    streams=self.probe.get("streams", []),
                    audio=self.track_info(), dv=self.dv, manifest=self.manifest,
                    cache_hit=self.cache_hit)


def snapshot(path):
    st = path.stat()
    return st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev


def scan(path, scratch, index, cache=None):
    c = Clip(path)
    try:
        c.stat_snapshot = snapshot(path)
        c.size = c.stat_snapshot[0]
        c.sha = digest(path)
        if snapshot(path) != c.stat_snapshot:
            raise ValueError("File changed while hashing")
        record = cache.get("clip", c.cache_key) if cache else None
        if record:
            c.restore(record, scratch, index)
            return c
        p = run(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-show_streams", "-show_format",
                 "-of", "json", str(path)], capture_output=True, text=True)
        if p.returncode or p.stderr:
            c.issues.append("Probe: " + (p.stderr.strip() or str(p.returncode)))
        c.probe = json.loads(p.stdout or "{}")
        streams = c.probe.get("streams", [])
        videos = [s for s in streams if s.get("codec_type") == "video"]
        if not videos:
            c.issues.append("No video stream")
            return c
        if len(videos) != 1:
            c.issues.append("Multiple video streams; only first compared")
        c.video = videos[0]
        c.rate = video_rate(c.video)
        if not c.rate:
            c.issues.append("Unknown frame rate")
        gray = scratch / f"{index}.gray"
        audio = [(s,scratch/f"{index}-{j}.pcm") for j,s in enumerate(
            x for x in streams if x.get("codec_type")=="audio")]
        # FFmpeg decodes each stream once and fans out to three evidence types.
        video_args = ["-map","0:v:0","-an","-fps_mode","passthrough",
                      "-c:v","rawvideo","-threads","1"]
        cmd = ["ffmpeg","-nostdin","-hide_banner","-v","warning","-filter_threads","1",
               "-threads","2","-protocol_whitelist","file,pipe","-i",str(path)]
        cmd += video_args + ["-pix_fmt",c.video.get("pix_fmt","none"),
                            "-f","framehash","-hash","sha256","-"]
        cmd += video_args + ["-vf","scale=9:8:flags=area,format=gray","-f","rawvideo",str(gray)]
        for stream,pcm in audio:
            cmd += ["-map",f"0:{stream['index']}","-vn","-c:a","pcm_s32le","-f","s32le",str(pcm)]
        p = run(cmd,capture_output=True,text=True)
        warnings = p.stderr.strip().splitlines()
        # Layout guessing is common in DV. Block decoded-only matches when inferred.
        guessed = re.compile(r"^(?:\[[^]]+\] )?Guessed Channel Layout: [^\r\n]+$")
        c.inferred_layout = any(guessed.fullmatch(w) for w in warnings)
        if c.inferred_layout:
            c.notes.append("FFmpeg inferred an audio layout. Only byte-identical copies qualify.")
            warnings = [w for w in warnings if not guessed.fullmatch(w)]
        if c.probe.get("format", {}).get("format_name") == "dv":
            estimate = "Estimating duration from bitrate, this may be inaccurate"
            if any(w.endswith(estimate) for w in warnings):
                c.notes.append("Raw DV duration estimated by FFmpeg. Check decoded and DIF counts.")
                warnings = [w for w in warnings if not w.endswith(estimate)]
        if p.returncode or warnings:
            c.issues.append("Decode warnings/errors: " + ("\n".join(warnings) or str(p.returncode)))
        tb = Fraction(0)
        pts = []
        for ln in p.stdout.splitlines():
            if ln.startswith("#tb 0:"):
                tb = fraction(ln.split(":", 1)[1].strip())
            elif ln and not ln.startswith("#"):
                cols = [x.strip() for x in ln.split(",")]
                if len(cols) >= 6:
                    pts.append(int(cols[2])*tb)
                    c.frames.append(cols[5])
        if pts:
            c.first_pts = pts[0]
            if not tb or not c.rate or any(abs(b-a-1/c.rate) > tb/2
                                          for a,b in zip(pts,pts[1:])):
                c.issues.append("Irregular frame PTS/cadence")
        if not c.frames:
            c.issues.append("No decoded video frames")
        n = c.video.get("nb_frames")
        if str(n).isdigit() and int(n) != len(c.frames):
            c.issues.append(f"Declared {n} frames; decoded {len(c.frames)}")
        declared = fraction(c.video.get("duration"))
        if c.rate and declared and abs(declared - len(c.frames)/c.rate) > 2/c.rate:
            c.issues.append("Decoded duration differs from video stream duration")
        if gray.exists():
            with gray.open("rb") as f:
                for pixels in iter(lambda:f.read(72),b""):
                    if len(pixels)!=72:
                        c.issues.append("Incomplete perceptual fingerprint")
                        break
                    c.perceptual.append(signature(pixels))
            gray.unlink()
        if len(c.perceptual) != len(c.frames):
            c.issues.append("Fingerprint frame count mismatch")
        for j,(s,pcm) in enumerate(audio):
            sr = int(s.get("sample_rate") or 0)
            channels = int(s.get("channels") or 0)
            width = channels*4
            count = pcm.stat().st_size // width if pcm.exists() and width else 0
            start = s.get("start_time")
            if not count or not sr or not width:
                c.issues.append(f"Audio {j} empty or invalid")
            if sr and c.rate and abs(Fraction(count,sr)-len(c.frames)/c.rate) > 2/c.rate:
                c.issues.append(f"Audio {j} duration differs from video")
            c.audio.append(dict(pcm=pcm, stream=s["index"], samples=count, rate=sr, channels=channels,
                                layout=s.get("channel_layout"), start=start,
                                sha256=digest(pcm) if pcm.exists() else None))
        if not c.audio:
            c.notes.append("No audio streams; lack of audio cannot corroborate overlap.")
        if len(c.frames)>1:
            repeated = sum(a==b for a,b in zip(c.frames,c.frames[1:]))
            if repeated:
                c.notes.append(f"{repeated} adjacent identical decoded frames; may be natural or concealment.")
        complete = not c.issues
        c.dv = analyze_dv(path, c.video)
        c.notes.extend(c.dv["notes"])
        c.issues.extend(c.dv["issues"])
        if c.dv["status"] in ("checked", "review") and c.dv["frames_checked"] != len(c.frames):
            c.issues.append("Encoded DV and decoded frame counts differ")
        if snapshot(path) != c.stat_snapshot:
            c.issues.append("File changed during scan")
        elif complete and c.dv["status"] != "incomplete":
            c.cacheable = True
            if cache:
                cache.put("clip", c.cache_key, c.checkpoint())
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as e:
        c.issues.append(f"Scan incomplete: {e}")
    return c


def anchors(seq):
    # Unique three-frame sequences suppress repetitive or static false matches.
    keys = list(zip(seq, seq[1:], seq[2:]))
    counts = Counter(keys)
    return {k:i for i,k in enumerate(keys) if counts[k] == 1}


def visual_anchors(seq):
    # Use independent 16-bit dHash bands plus coarse luminance for robust
    # candidate discovery across codecs. Only unique triples vote.
    out = {}
    for shift in (0,16,32,48):
        keys=[((h >> shift)&65535,l//16) for h,l in seq]
        out.update({(shift,k):i for k,i in anchors(keys).items()})
    return out


def offsets(a,b):
    exact_votes = Counter()
    xa,ya=a.exact_anchors,b.exact_anchors
    exact_votes.update(ya[k]-i for k,i in xa.items() if k in ya)
    visual_votes=Counter()
    xa,ya=a.visual_anchors,b.visual_anchors
    visual_votes.update(ya[k]-i for k,i in xa.items() if k in ya)
    # Keep exact offsets independent of perceptual votes.
    candidates = [d for d,_ in exact_votes.most_common(12)] + [d for d,_ in visual_votes.most_common(12)]
    return list(dict.fromkeys(candidates + [0,len(b.frames)-len(a.frames)]))


def matching_runs(flags, minimum=1):
    out = []
    start = None
    for i,ok in enumerate(flags+[False]):
        if ok and start is None:
            start = i
        elif not ok and start is not None:
            if i-start >= minimum:
                out.append([start,i])
            start = None
    return out


def ensure_pcm(clip, track):
    """A new overlap on a reused clip can require audio at an arbitrary sample."""
    if not clip.cache_hit or track["pcm"].exists():
        return
    part = track["pcm"].with_suffix(".partial")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist",
           "file,pipe", "-i", str(clip.path), "-map", f"0:{track['stream']}",
           "-vn", "-c:a", "pcm_s32le", "-f", "s32le", str(part)]
    try:
        p = run(cmd, capture_output=True)
        if p.returncode or p.stderr or digest(part) != track["sha256"]:
            raise OSError("Re-decoded audio failed cached SHA-256 check")
        part.replace(track["pcm"])
    finally:
        part.unlink(missing_ok=True)


def audio_compare(a,b,ia,ib,n):
    """Compare all aligned PCM tracks; exact equality only, never resample."""
    if len(a.audio)!=len(b.audio) or not a.audio:
        return {"status":"unavailable or incompatible tracks", "tracks":[]}
    results = []
    for x,y in zip(a.audio,b.audio):
        sr=x["rate"]
        if not sr or not x["channels"] or (sr,x["channels"],x["layout"]) != (y["rate"],y["channels"],y["layout"]):
            return {"status":"incompatible tracks", "tracks":results}
        # Missing start time is common for DV AVI; assume zero for discovery only.
        ax = fraction(x["start"]) if x["start"] is not None else Fraction(0)
        by = fraction(y["start"]) if y["start"] is not None else Fraction(0)
        sa = round((a.first_pts+ia/a.rate-ax)*sr)
        sb = round((b.first_pts+ib/b.rate-by)*sr)
        count = round(Fraction(n)*sr/a.rate)
        # NTSC fractional audio sample boundaries can differ by one sample.
        ensure_pcm(a, x)
        ensure_pcm(b, y)
        if min(sa,sb)<0 or not x["pcm"].exists() or not y["pcm"].exists():
            return {"status":"audio timing/coverage unresolved", "tracks":results}
        count = min(count,x["samples"]-sa,y["samples"]-sb)
        if count <= 0:
            return {"status":"audio timing/coverage unresolved","tracks":results}
        width=x["channels"]*4
        mismatches=[]
        with x["pcm"].open("rb") as fa, y["pcm"].open("rb") as fb:
            fa.seek(sa*width); fb.seek(sb*width)
            for pos in range(0,count,sr):
                length=min(sr,count-pos)*width
                ba,bb=fa.read(length),fb.read(length)
                if len(ba)!=length or len(bb)!=length or ba!=bb:
                    mismatches.append([pos/sr,min(pos+sr,count)/sr])
        full_a = sa==0 and count==x["samples"]
        full_b = sb==0 and count==y["samples"]
        complete = count >= round(Fraction(n)*sr/a.rate)-1
        results.append(dict(samples=count, a_start_sample=sa,b_start_sample=sb,
                            mismatch_seconds_relative=mismatches, exact=not mismatches and complete,
                            full_a=full_a,full_b=full_b,
                            known_start=(x["start"] is not None and y["start"] is not None
                                         and a.video.get("start_time") is not None
                                         and b.video.get("start_time") is not None
                                         and fraction(a.video.get("start_time"))==0
                                         and fraction(b.video.get("start_time"))==0
                                         and ax==0 and by==0 and a.first_pts==0 and b.first_pts==0)))
    return {"status":"exact PCM" if all(t["exact"] for t in results) else "PCM mismatch or incomplete",
            "tracks":results}


def compare_double_rate(a,b):
    """Discovery only: compare alternate frames of a 2x-rate derivative."""
    if not a.rate or not b.rate or max(a.rate,b.rate)!=2*min(a.rate,b.rate):
        return None
    fast,slow=(a,b) if a.rate>b.rate else (b,a)
    best=None
    for phase in (0,1):
        # No exact frame evidence across different sampling cadences.
        sampled=Clip(fast.path, frames=[("sampled",i) for i in range(len(fast.frames[phase::2]))],
                     perceptual=fast.perceptual[phase::2],rate=slow.rate)
        p=compare(sampled,slow,compare_audio=False)
        if p and (best is None or p["perceptual_frames"]>best[0]):
            best=(p["perceptual_frames"],phase,p)
    if best is None:
        return None
    _,phase,p=best
    fi=phase+2*p["a_start"]; si=p["b_start"]; n=p["frames"]
    a_start,b_start=(fi,si) if fast is a else (si,fi)
    an=min(2*n,len(a.frames)-a_start) if fast is a else n
    bn=min(2*n,len(b.frames)-b_start) if fast is b else n
    # Compare decoded PCM for the common duration independently of video cadence.
    audio=audio_compare(a,b,a_start,b_start,an)
    return dict(type="2x-rate approximate overlap",a_start=a_start,b_start=b_start,
                frames=n,a_frames=an,b_frames=bn,exact_frames=0,
                perceptual_frames=p["perceptual_frames"],full_a=False,full_b=False,
                mismatch_frames=[],perceptual_mismatch_frames=p["perceptual_mismatch_frames"],
                audio=audio,verified=False,comparison_rate=str(slow.rate),
                note="Alternate-frame discovery only; not every field/frame compared.")


def compare(a,b,compare_audio=True):
    if a.sha and a.sha==b.sha:
        return {"type":"byte-identical", "a_start":0,"b_start":0,
                "frames":min(len(a.frames),len(b.frames)), "exact_frames":min(len(a.frames),len(b.frames)),
                "full_a":True,"full_b":True,"audio":{"status":"identical file bytes","tracks":[]},
                "verified":a.clean and b.clean, "mismatch_frames":[]}
    if not a.rate or not b.rate or not a.frames or not b.frames:
        return None
    if a.rate!=b.rate:
        return compare_double_rate(a,b) if compare_audio else None
    best=None
    for d in offsets(a,b):
        ia=max(0,-d); ib=max(0,d)
        n=min(len(a.frames)-ia,len(b.frames)-ib)
        if n<3:
            continue
        exact=[a.frames[ia+i]==b.frames[ib+i] for i in range(n)]
        similar=[]
        for i in range(n):
            x,y=ia+i,ib+i
            if exact[i]:
                similar.append(True)
            elif x<len(a.perceptual) and y<len(b.perceptual):
                h,l=a.perceptual[x]; k,m=b.perceptual[y]
                similar.append((h^k).bit_count()<=6 and abs(l-m)<=10)
            else:
                similar.append(False)
        # Require a contiguous anchor; retain the entire aligned candidate window
        # so internal corrupt/mismatching frames are visible.
        runs=matching_runs(similar,3)
        if not runs:
            continue
        hits=sum(similar)
        # Short clips with an isolated bad frame still deserve visual review.
        if hits < min(max(3, (4*n+4)//5), max(3, round(float(a.rate)))) or hits/n < .5:
            continue
        score=(sum(exact),hits,n)
        if best is None or score>best[0]:
            best=(score,ia,ib,n,exact,similar)
    if best is None:
        return None
    _,ia,ib,n,exact,similar=best
    full_a=ia==0 and n==len(a.frames)
    full_b=ib==0 and n==len(b.frames)
    audio=audio_compare(a,b,ia,ib,n) if compare_audio else {"status":"not compared","tracks":[]}
    format_keys=("codec_name","width","height","pix_fmt","field_order","color_range","color_space",
                 "color_transfer","color_primaries","sample_aspect_ratio")
    same_format=all(a.video.get(k)==b.video.get(k) for k in format_keys)
    extra_streams=any(s.get("codec_type") not in ("video","audio")
                      for c in (a,b) for s in c.probe.get("streams",[]))
    verified=(a.clean and b.clean and all(exact) and same_format and not extra_streams and
              not (a.inferred_layout or b.inferred_layout) and
              audio["status"]=="exact PCM" and all(t["known_start"] for t in audio["tracks"]))
    return dict(type="full overlap" if full_a and full_b else "contained overlap" if full_a or full_b else "partial overlap",
                a_start=ia,b_start=ib,frames=n,exact_frames=sum(exact),
                perceptual_frames=sum(similar),full_a=full_a,full_b=full_b,
                mismatch_frames=matching_runs([not x for x in exact]),
                perceptual_mismatch_frames=matching_runs([not x for x in similar]),
                audio=audio,verified=verified,same_video_format=same_format)


def inventory(root):
    paths=[]; skipped=[]
    def err(e):
        skipped.append(str(e))
    for directory, dirs, files in os.walk(root,followlinks=False,onerror=err):
        parent=Path(directory)
        for name in list(dirs):
            if (parent/name).is_symlink():
                dirs.remove(name); skipped.append(str(parent/name)+" (symlink directory)")
        for name in files:
            p=parent/name
            if p.suffix.lower() in VIDEO|{".idx"}:
                if p.is_symlink() or not p.is_file():
                    skipped.append(str(p)+" (not a regular non-symlink file)")
                else:
                    if name.startswith("._"):
                        try:
                            with p.open("rb") as f:
                                if f.read(4) == b"\x00\x05\x16\x07":  # AppleDouble metadata
                                    continue
                        except OSError as e:
                            skipped.append(str(e))
                            continue
                    paths.append(p)
    return sorted(paths),skipped


def provenance(clips,idx,root,pairs):
    sources=[c for c in clips if c.variant=="source"]
    derivative=[c for c in clips if c.variant!="source"]
    rows=[]
    for d in derivative:
        base,prefix,_,_=identity(d.path)
        # Search near derivative first, preserving unique IDs. A timestamp-only
        # match is a hint, never proof of parentage.
        all_matches=[s for s in sources if identity(s.path)[0]==base]
        near=[s for s in all_matches if s.path.parent in (d.path.parent,d.path.parent.parent)]
        candidates=near or all_matches
        hint=False
        if not candidates:
            candidates=[s for s in sources if identity(s.path)[1]==prefix]
            hint=True
        recorded = d.manifest.get("status") == "verified"
        if recorded:
            candidates = [s for s in sources if str(s.path.relative_to(root)) == d.manifest["source"]]
            hint = False
        row={"derivative":str(d.path.relative_to(root)),
             "candidates":[str(s.path.relative_to(root)) for s in candidates],
             "status":"source missing" if not candidates else "ambiguous/name hint"}
        if len(candidates)==1 and not hint:
            s=candidates[0]
            row["status"]="manifest verified" if recorded else "filename-associated (not proven)"
            if s.rate and d.rate:
                delta=float(len(s.frames)/s.rate-len(d.frames)/d.rate)
                row["source_minus_output_seconds"]=delta
                if delta>max(2/float(s.rate),2/float(d.rate)):
                    row["status"]="possible truncated derivative"
                    if recorded and d.manifest["record"]["settings"].get("max_duration"):
                        row["note"]="The transcode record includes an explicit duration limit."
                    elif abs(float(len(d.frames)/d.rate)-1185)<.2:
                        row["note"]="Near legacy TapeShift 19:45 cap"
                elif delta < -max(2/float(s.rate),2/float(d.rate)):
                    row["status"]="derivative longer than source"
            if not s.clean or not d.clean:
                row["note"]="Source or derivative has scan issues; investigate."
        if d.manifest.get("status") in ("invalid", "mismatch", "unresolved"):
            row["status"] = "manifest " + d.manifest["status"]
        row["content_evidence"] = [
            dict(source=next(n for n in (p["a"],p["b"]) if n!=row["derivative"]),
                 type=p["type"], exact_frames=p["exact_frames"], compared_frames=p["frames"],
                 audio=p["audio"]["status"], verified=p["verified"])
            for p in pairs if row["derivative"] in (p["a"],p["b"]) and
            any(n in row["candidates"] for n in (p["a"],p["b"]))]
        rows.append(row)
    for s in sources:
        base=identity(s.path)[0]
        related=[d for d in derivative if identity(d.path)[0]==base and
                 s.path.parent in (d.path.parent,d.path.parent.parent)]
        sidecars=[str(p.relative_to(root)) for p in idx if p.parent==s.path.parent and p.stem.casefold()==s.path.stem.casefold()]
        variants = {d.variant for d in related}
        if any(d.variant != "proxy" and d.manifest.get("status") == "verified" and
               d.manifest["record"]["settings"].get("deinterlace") in ("frame", "bob") for d in related):
            variants.add("deinterlaced")
        rows.append(dict(source=str(s.path.relative_to(root)),sidecars=sidecars,
                         derivatives=[str(d.path.relative_to(root)) for d in related],
                         status="source inventory" if related else "no associated derivative found",
                         missing_expected_variants=sorted({"interlaced","deinterlaced"} - variants)))
    return rows


def cached_comparison(a, b, cache):
    # The cached pair has no paths, provenance or keeper decisions.
    key = (a.cache_key, b.cache_key)
    reusable = a.cacheable and b.cacheable
    record = cache.get("pair", key) if reusable else None
    if record is not None:
        cache.stats["pair_hits"] += 1
        return record["evidence"]
    cache.stats["pair_misses"] += 1
    evidence = compare(a, b)
    if reusable:
        cache.put("pair", key, {"evidence": evidence})
    return evidence


def audit(root, scratch, jobs=1, cache=None, previews=0):
    cache = cache or Cache(None)
    paths,skipped=inventory(root)
    idx=[p for p in paths if p.suffix.lower()==".idx"]
    media=[p for p in paths if p.suffix.lower()!=".idx"]
    clips=[None]*len(media)
    start=monotonic()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {pool.submit(scan,p,scratch,i,cache):i for i,p in enumerate(media)}
        try:
            for completed,future in enumerate(as_completed(pending),1):
                i = pending[future]
                clips[i] = future.result()
                hit = clips[i].cache_hit
                cache.stats["hits" if hit else "misses"] += 1
                eta = (monotonic()-start)*(len(media)-completed)/completed
                print(f"{'Reused' if hit else 'Scanned'} {completed}/{len(media)}: "
                      f"{media[i].relative_to(root)} (ETA ~{eta:.0f}s)", file=sys.stderr,flush=True)
        finally:
            for future in pending:
                future.cancel()
    lookup = {str(c.path.relative_to(root)):c for c in clips}
    manifests = verify_records(root, clips)
    for record in manifests:
        lookup[record["derivative"]].manifest = record
    pairs=[]; recommendations={str(c.path.relative_to(root)):"Retain: no verified redundant coverage" for c in clips}
    print(f"Comparing {len(clips)} clips",file=sys.stderr,flush=True)
    for i,a in enumerate(clips):
        if not a.clean:
            recommendations[str(a.path.relative_to(root))]="Retain: integrity review required"
        for j in range(i+1,len(clips)):
            b=clips[j]
            try:
                evidence=cached_comparison(a,b,cache)
            except OSError as e:
                skipped.append(f"Comparison failed: {a.path} / {b.path}: {e}")
                continue
            if evidence is None:
                continue
            pa,pb=str(a.path.relative_to(root)),str(b.path.relative_to(root))
            evidence.update(a=pa,b=pb,rate=str(a.rate))
            if any(c.manifest.get("status") in ("invalid", "unresolved", "mismatch") for c in (a,b)):
                evidence.update(verified=False, reason="Provenance needs review")
            if a.rate and b.rate:
                n=evidence["frames"]
                evidence["a_seconds"]=[float(evidence["a_start"]/a.rate),float((evidence["a_start"]+evidence.get("a_frames",n))/a.rate)]
                evidence["b_seconds"]=[float(evidence["b_start"]/b.rate),float((evidence["b_start"]+evidence.get("b_frames",n))/b.rate)]
            pairs.append(evidence)
    sidecars = []
    for p in idx:
        try:
            sidecars.append(dict(path=str(p.relative_to(root)),bytes=p.stat().st_size,sha256=digest(p)))
        except OSError as e:
            sidecars.append(dict(path=str(p.relative_to(root)),error=str(e)))
            skipped.append(str(e))
    for c in clips:
        if c.manifest.get("status") in ("invalid", "unresolved", "mismatch"):
            c.issues.append("Manifest: " + c.manifest["detail"])
            recommendations[str(c.path.relative_to(root))] = "Retain: provenance review required"
    result = dict(schema=2, root=str(root), skipped=skipped, clips=[c.summary(root) for c in clips],
                  sidecars=sidecars, pairs=pairs, provenance=provenance(clips,idx,root,pairs),
                  recommendations=recommendations, media_changed=False, cache=cache.stats)
    if previews:
        preview_key = fingerprint(previews, [(name, c.cache_key, c.dv) for name,c in lookup.items()], pairs)
        saved = cache.get("previews", preview_key)
        if saved is None:
            add_previews(result, root, previews)
        else:
            result["previews"] = saved
            cache.stats["previews_reused"] = True
    if manifests and verify_records(root, clips) != manifests:
        skipped.append("Transcode records changed during the scan. Repeat verification on a stable copy.")
    for name,c in lookup.items():
        try:
            if c.stat_snapshot != snapshot(c.path):
                skipped.append(f"File changed since scan: {c.path}")
                recommendations[name] = "Retain: file changed since scan"
        except OSError as e:
            skipped.append(str(e))
    if previews and not skipped and saved is None and all(
            view.get("jpeg") for item in result["previews"] for view in item["views"]):
        cache.put("previews", preview_key, result["previews"])
    # Keepers cannot depend on another proposed removal. Choose a single
    # retained, clean, same-kind file; never propose dropping a source for MOV.
    order=sorted(range(len(clips)),key=lambda i:(-len(clips[i].frames),-clips[i].size,str(clips[i].path)))
    retained=set()
    candidates=[]
    relationships=defaultdict(list)
    for pair in pairs:
        if pair["verified"]:
            relationships[pair["a"]].append(pair)
            relationships[pair["b"]].append(pair)
    for i in order:
        c=clips[i]; name=str(c.path.relative_to(root)); keeper=None
        if c.clean and not skipped:
            for p in relationships[name]:
                is_a=name==p["a"]
                other=p["b"] if is_a else p["a"]
                side="a" if is_a else "b"
                if other not in retained or not p["full_"+side] or c.variant!=lookup[other].variant:
                    continue
                if p["type"]!="byte-identical" and not all(t["full_"+side] for t in p["audio"]["tracks"]):
                    continue
                keeper=other
                candidates.append(dict(candidate=name,keeper=keeper,bytes=c.size,
                                       evidence=p["type"],action="Manual review only; preserve metadata, sidecars, independent backup and project references"))
                recommendations[name]="Redundant coverage candidate; retain until reviewed"
                break
        if keeper is None:
            retained.add(name)
    result.update(candidates=candidates, potential_logical_bytes=sum(c["bytes"] for c in candidates))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="archive root (read only)")
    parser.add_argument("--output", required=True, type=Path, help="local audit folder outside archive")
    parser.add_argument("--jobs", type=int, default=min(2,os.cpu_count() or 1), help="parallel scans")
    parser.add_argument("--previews", type=int, default=6, help=f"HTML preview limit (0 to {MAX_PREVIEWS})")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true", help="reuse a previous audit or continue an interrupted scan")
    mode.add_argument("--no-cache", action="store_true", help="skip persistent checkpoints")
    args = parser.parse_args(argv)
    if args.jobs < 1 or not 0 <= args.previews <= MAX_PREVIEWS:
        parser.error(f"jobs must be positive and previews must be 0 to {MAX_PREVIEWS}")
    if not all(shutil.which(x) for x in ("ffmpeg", "ffprobe")):
        parser.error("ffmpeg and ffprobe required")
    try:
        root = args.root.resolve(strict=True)
        output = args.output.resolve()
        with workspace(root, output, args.resume, not args.no_cache) as cache:
            with tempfile.TemporaryDirectory(prefix="work-", dir=output) as work:
                result = audit(root, Path(work), args.jobs, cache, args.previews)
            dest = output
            if any((output / name).exists() or (output / name).is_symlink()
                   for name in ("report.json", "report.html")):
                dest = Path(tempfile.mkdtemp(prefix="run-", dir=output))
            page = report_html(result)
            result.pop("previews", None)
            with (dest / "report.json").open("x", encoding="utf-8") as f:
                json.dump(result, f, indent=2, ensure_ascii=False)
            with (dest / "report.html").open("x", encoding="utf-8") as f:
                f.write(page)
        print(dest / "report.html")
    except KeyboardInterrupt:
        print("Interrupted. " + ("Restart in a fresh directory." if args.no_cache else
              "Use --resume with the same root and output to reuse completed checks."), file=sys.stderr)
        return 130
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
