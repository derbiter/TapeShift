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
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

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
                    audio=[{k:v for k,v in a.items() if k != "pcm"} for a in self.audio])


def scan(path, scratch, index):
    c = Clip(path)
    try:
        before = path.stat()
        c.size = before.st_size
        c.stat_snapshot = (before.st_size,before.st_mtime_ns,before.st_ino,before.st_dev)
        c.sha = digest(path)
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
        c.rate = fraction(c.video.get("avg_frame_rate"))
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
        if p.returncode or p.stderr.strip():
            c.issues.append("Decode warnings/errors: " + (p.stderr.strip() or str(p.returncode)))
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
            c.audio.append(dict(pcm=pcm, samples=count, rate=sr, channels=channels,
                                layout=s.get("channel_layout"), start=start,
                                sha256=digest(pcm) if pcm.exists() else None))
        if not c.audio:
            c.notes.append("No audio streams; lack of audio cannot corroborate overlap.")
        if len(c.frames)>1:
            repeated = sum(a==b for a,b in zip(c.frames,c.frames[1:]))
            if repeated:
                c.notes.append(f"{repeated} adjacent identical decoded frames; may be natural or concealment.")
        after = path.stat()
        if (before.st_size,before.st_mtime_ns,before.st_ino) != (after.st_size,after.st_mtime_ns,after.st_ino):
            c.issues.append("File changed during scan")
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
        if hits < min(n,max(3,round(float(a.rate)))) or hits/n < .5:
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
        row={"derivative":str(d.path.relative_to(root)),
             "candidates":[str(s.path.relative_to(root)) for s in candidates],
             "status":"source missing" if not candidates else "ambiguous/name hint"}
        if len(candidates)==1 and not hint:
            s=candidates[0]
            row["status"]="filename-associated (not proven)"
            if s.rate and d.rate:
                delta=float(len(s.frames)/s.rate-len(d.frames)/d.rate)
                row["source_minus_output_seconds"]=delta
                if delta>max(2/float(s.rate),2/float(d.rate)):
                    row["status"]="possible truncated derivative"
                    if abs(float(len(d.frames)/d.rate)-1185)<.2:
                        row["note"]="Near legacy TapeShift 19:45 cap"
                elif delta < -max(2/float(s.rate),2/float(d.rate)):
                    row["status"]="derivative longer than source"
            if not s.clean or not d.clean:
                row["note"]="Source or derivative has scan issues; investigate."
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
        rows.append(dict(source=str(s.path.relative_to(root)),sidecars=sidecars,
                         derivatives=[str(d.path.relative_to(root)) for d in related],
                         status="source inventory" if related else "no associated derivative found",
                         missing_expected_variants=sorted({"interlaced","deinterlaced"} -
                             {d.variant for d in related})))
    return rows


def audit(root, scratch, jobs=1):
    paths,skipped=inventory(root)
    idx=[p for p in paths if p.suffix.lower()==".idx"]
    media=[p for p in paths if p.suffix.lower()!=".idx"]
    clips=[None]*len(media)
    start=monotonic()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending={pool.submit(scan,p,scratch,i):i for i,p in enumerate(media)}
        for completed,future in enumerate(as_completed(pending),1):
            i=pending[future]
            clips[i]=future.result()
            eta=(monotonic()-start)*(len(media)-completed)/completed
            print(f"Scanned {completed}/{len(media)}: {media[i].relative_to(root)} (ETA ~{eta:.0f}s)",
                  file=sys.stderr,flush=True)
    pairs=[]; recommendations={str(c.path.relative_to(root)):"Retain: no verified redundant coverage" for c in clips}
    print(f"Comparing {len(clips)} clips",file=sys.stderr,flush=True)
    for i,a in enumerate(clips):
        if not a.clean:
            recommendations[str(a.path.relative_to(root))]="Retain: integrity review required"
        for j in range(i+1,len(clips)):
            b=clips[j]
            try:
                evidence=compare(a,b)
            except OSError as e:
                skipped.append(f"Comparison failed: {a.path} / {b.path}: {e}")
                continue
            if evidence is None:
                continue
            pa,pb=str(a.path.relative_to(root)),str(b.path.relative_to(root))
            evidence.update(a=pa,b=pb,rate=str(a.rate))
            if a.rate and b.rate:
                n=evidence["frames"]
                evidence["a_seconds"]=[float(evidence["a_start"]/a.rate),float((evidence["a_start"]+evidence.get("a_frames",n))/a.rate)]
                evidence["b_seconds"]=[float(evidence["b_start"]/b.rate),float((evidence["b_start"]+evidence.get("b_frames",n))/b.rate)]
            pairs.append(evidence)
    for c in clips:
        try:
            st=c.path.stat()
            if c.stat_snapshot!=(st.st_size,st.st_mtime_ns,st.st_ino,st.st_dev):
                skipped.append(f"File changed since scan: {c.path}")
                recommendations[str(c.path.relative_to(root))]="Retain: file changed since scan"
        except OSError as e:
            skipped.append(str(e))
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
    lookup={str(c.path.relative_to(root)):c for c in clips}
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
    sidecars=[]
    for p in idx:
        try:
            sidecars.append(dict(path=str(p.relative_to(root)),bytes=p.stat().st_size,sha256=digest(p)))
        except OSError as e:
            sidecars.append(dict(path=str(p.relative_to(root)),error=str(e)))
    return dict(schema=1,root=str(root),skipped=skipped,clips=[c.summary(root) for c in clips],
                sidecars=sidecars,pairs=pairs,provenance=provenance(clips,idx,root,pairs),
                recommendations=recommendations,candidates=candidates,
                potential_logical_bytes=sum(c["bytes"] for c in candidates),
                media_changed=False)


def report_html(report):
    esc=lambda x:html.escape(str(x))
    def table(headers, rows):
        return "<table><thead><tr>"+"".join("<th>"+esc(h)+"</th>" for h in headers)+"</tr></thead><tbody>"+ "".join("<tr>"+"".join("<td>"+esc(v)+"</td>" for v in row)+"</tr>" for row in rows)+"</tbody></table>"
    def detail(obj):
        return "<pre>"+esc(json.dumps(obj,indent=2,ensure_ascii=False))+"</pre>"
    body="<h1>TapeShift Verify</h1><p>Read-only archival audit. No media changed. All candidates require human review and independently verified backup. Matching is conservative; no match does not prove uniqueness.</p>"
    body+="<p>Archive: "+esc(report.get("root",""))+"</p>"
    body+=f"<p>{len(report['clips'])} clips · {len(report['pairs'])} overlap findings · {len(report['candidates'])} redundant coverage candidates · {report['potential_logical_bytes']/1e9:.2f} GB logical candidate size (not verified reclaimed space)</p>"
    body+="<h2>Review recommendations</h2>"+ "<p>Keep AVI/DV sources and IDX sidecars. Review all differing frames and audio intervals; do not use this report alone to delete anything.</p>"+table(["File","Recommendation"],report["recommendations"].items())
    body+="<h2>Candidate keeper relationships</h2>"+table(["Candidate","Retained file","Evidence","GB"],[(p["candidate"],p["keeper"],p["evidence"],round(p["bytes"]/1e9,3)) for p in report["candidates"]])
    body+="<h2>Overlap evidence</h2><p>Frame positions are zero-based, ranges end-exclusive; mismatch ranges are relative to the overlap start. Approximate matches are never verified coverage.</p>"
    for p in report["pairs"]:
        body+="<details><summary>"+esc(f"{p['type']}: {p['a']} ↔ {p['b']} | {p['exact_frames']}/{p['frames']} exact frames | {p['audio']['status']} | "+("verified coverage" if p["verified"] else "review required"))+"</summary>"+detail(p)+"</details>"
    body+="<h2>Integrity inventory</h2>"+table(["File","Variant","Frames","Seconds","Issues","Notes"],[(c["path"],c["variant"],c["frames"],c["duration"],"; ".join(c["issues"]) or "No detected decode issues","; ".join(c["notes"])) for c in report["clips"]])
    body+="<h2>Provenance and IDX</h2>"+detail(report["provenance"])+detail(report["sidecars"])
    body+="<h2>Skipped paths</h2>"+detail(report["skipped"])
    return '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>TapeShift Verify</title><style>body{font:15px system-ui,sans-serif;max-width:1200px;margin:30px auto;padding:0 20px;color:#17212b;background:#f7f9fb}h1,h2{color:#163e50}table{width:100%;border-collapse:collapse;background:white}td,th{padding:9px;border:1px solid #dce3e8;text-align:left;overflow-wrap:anywhere}th{background:#e9f1f4}details{padding:12px;background:white;border:1px solid #dce3e8;margin:8px 0}summary{cursor:pointer;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef2f5;padding:12px}</style>'+body+"</html>"


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path,help="archive root (read only)")
    parser.add_argument("--output",required=True,type=Path,help="new report directory outside archive")
    parser.add_argument("--jobs",type=int,default=min(2,os.cpu_count() or 1),help="parallel decode jobs (default: up to 2)")
    args=parser.parse_args(argv)
    if args.jobs<1:
        parser.error("--jobs must be positive")
    root=args.root.resolve(strict=True)
    output=args.output.resolve()
    if not root.is_dir() or output==root or root in output.parents:
        parser.error("output must be a new directory outside the archive root")
    if output.exists():
        parser.error("output already exists; use a fresh directory")
    if not all(shutil.which(x) for x in ("ffmpeg","ffprobe")):
        parser.error("ffmpeg and ffprobe required")
    output.mkdir(parents=False,exist_ok=False)
    # Scratch stays outside archive and is automatically removed.
    with tempfile.TemporaryDirectory(prefix="work-",dir=output) as work:
        result=audit(root,Path(work),args.jobs)
    (output/"report.json").write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf-8")
    (output/"report.html").write_text(report_html(result),encoding="utf-8")
    print(output/"report.html")
    return 0


if __name__=="__main__":
    sys.exit(main())
