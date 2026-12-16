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

import tapeshift_pilot as scope
from tapeshift_paths import absolute_report
from tapeshift_groups import group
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
    events: dict = field(default_factory=dict)
    role: str = ""

    @property
    def cache_key(self):
        return (self.sha, self.size, self.path.suffix.lower())

    def checkpoint(self):
        # PCM is ephemeral. Retain audio hashes and structural facts.
        return dict(frames=self.frames, perceptual=self.perceptual, dv=self.dv,
                    streams=self.probe["streams"], rate=str(self.rate), first_pts=str(self.first_pts),
                    audio=self.track_info(), issues=self.issues, notes=self.notes,
                    events=self.events, inferred_layout=self.inferred_layout)

    def restore(self, data, scratch, index):
        self.frames = data["frames"]
        self.perceptual = [tuple(sig) for sig in data["perceptual"]]
        self.dv, self.issues, self.notes = data["dv"], data["issues"], data["notes"]
        self.probe = {"streams": data["streams"]}
        self.video = next(s for s in data["streams"] if s.get("codec_type") == "video")
        self.rate, self.first_pts = Fraction(data["rate"]), Fraction(data["first_pts"])
        self.audio = [dict(track, pcm=scratch / f"{index}-{j}.pcm")
                      for j, track in enumerate(data["audio"])]
        self.events = data["events"]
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

    @cached_property
    def phases(self):
        # Distinct sentinels disable exact comparisons across different rates.
        return [Clip(self.path, frames=[None]*len(self.frames[phase::2]),
                     perceptual=self.perceptual[phase::2], rate=self.rate/2)
                for phase in (0,1)]

    @property
    def variant(self):
        hint = identity(self.path)[3]
        if self.role == "source" or (not self.role and hint == "source"):
            return "source"
        if self.manifest.get("status") == "verified":
            settings = self.manifest["record"]["settings"]
            if settings.get("profile") == 0:
                return "proxy"
            if settings.get("deinterlace") in ("bob", "frame"):
                return "deinterlaced"
        if self.video.get("codec_tag_string") == "apco":
            return "proxy"
        if self.video.get("field_order") in ("tt", "bb", "tb", "bt"):
            return "interlaced"
        return hint if hint != "source" else "derivative"

    @property
    def clean(self):
        return bool(self.sha and self.frames and self.rate and not self.issues)

    def summary(self, root):
        base, prefix, uid, variant = identity(self.path)
        return dict(path=str(self.path.relative_to(root)), bytes=self.size,
                    sha256=self.sha, capture_key=base, recording_prefix=prefix,
                    unique_id=uid, variant=self.variant, rate=str(self.rate), events=self.events,
                    frames=len(self.frames), duration=float(len(self.frames)/self.rate)
                    if self.rate else None, issues=self.issues, notes=self.notes,
                    streams=self.probe.get("streams", []),
                    audio=[{k:v for k,v in t.items() if k != "windows"} for t in self.track_info()],
                    dv=self.dv, manifest=self.manifest,
                    cache_hit=self.cache_hit)


def snapshot(path):
    if path.is_symlink() or not path.is_file():
        raise OSError(f"Unsafe or inaccessible file: {path}")
    st = path.lstat()
    return st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev, st.st_ctime_ns


def pcm_evidence(path, sr, channels):
    """One pass over native-rate interleaved PCM. Silent blocks cannot seed matches."""
    full = hashlib.sha256()
    windows, silent = [], []
    step = max(1, sr // 4)
    block = step * channels * 4
    with path.open("rb") as f:
        for i, raw in enumerate(iter(lambda: f.read(block), b"")):
            if len(raw) % (channels * 4):
                raise ValueError("Incomplete PCM sample")
            full.update(raw)
            zero = not raw.strip(b"\0")
            silent.append(zero)
            if len(raw) == block:
                windows.append(None if zero else hashlib.sha256(raw).hexdigest()[:24])
    return dict(sha256=full.hexdigest(), window_samples=step, windows=windows,
                digital_silence_samples=[[a*step, min(b*step, path.stat().st_size//(4*channels))]
                                         for a,b in matching_runs(silent)])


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
            try:
                c.restore(record, scratch, index)
                if not c.frames or len(c.frames) != len(c.perceptual):
                    raise ValueError("Incomplete checkpoint")
                return c
            except (KeyError, TypeError, ValueError, StopIteration, ZeroDivisionError):
                cache.stats["errors"] += 1
                c = Clip(path, size=c.size, sha=c.sha, stat_snapshot=c.stat_snapshot)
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
            c.events["decoder_messages"] = len(warnings)
            c.issues.append("Decode warnings/errors: " + ("\n".join(warnings[:30]) or str(p.returncode)))
        tb = Fraction(0)
        pts = []
        for ln in p.stdout.splitlines():
            if ln.startswith("#tb 0:"):
                tb = fraction(ln.split(":", 1)[1].strip())
            elif ln and not ln.startswith("#"):
                cols = [x.strip() for x in ln.split(",")]
                if len(cols) >= 6:
                    pts.append(int(cols[2]))
                    c.frames.append(cols[5])
        if pts:
            c.first_pts = pts[0]*tb
            period = 1/(c.rate*tb) if c.rate and tb else Fraction(0)
            num, den = period.numerator, period.denominator
            gaps = [i for i in range(1, len(pts))
                    if 2*abs((pts[i]-pts[i-1])*den-num) > den]
            if not period or gaps:
                c.events["cadence_break_frames"] = gaps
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
            facts = pcm_evidence(pcm, sr, channels) if count and sr else dict(sha256=None)
            c.audio.append(dict(pcm=pcm, stream=s["index"], samples=count, rate=sr, channels=channels,
                                codec=s.get("codec_name"), layout=s.get("channel_layout"), start=start,
                                **facts))
        if not c.audio:
            c.notes.append("No audio streams; lack of audio cannot corroborate overlap.")
        repeated_flags = []
        if len(c.frames)>1:
            repeated_flags = [False] + [a==b for a,b in zip(c.frames,c.frames[1:])]
            repeated = sum(repeated_flags)
            c.events["repeated_frames"] = matching_runs(repeated_flags)
            if repeated:
                c.notes.append(f"{repeated} adjacent identical decoded frames; may be natural or concealment.")
        complete = not c.issues
        c.dv = analyze_dv(path, c.video, repeated_flags if c.rate and "cadence_break_frames" not in c.events else ())
        repeated_av = c.dv.pop("repeated_av_frames", [])
        if repeated_av:
            c.events["repeated_av_frames"] = repeated_av
            c.events["repeated_av_basis"] = "Decoded picture and embedded DV audio payload match the preceding frame"
            count = sum(stop-start for start,stop in repeated_av)
            c.notes.append(f"{count} repeated pictures with repeated embedded DV audio. "
                           "Check for freezes or periodic content. Separate AVI sound may differ.")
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
    # Pack three 16-bit bands and luminance bins into an integer. Repetitions
    # within this recording cannot vote for an offset.
    out = {}
    for shift in (0, 16, 32, 48):
        keys = [(((h >> shift) & 65535) << 4) | (l >> 4) for h,l in seq]
        for i in range(len(keys)-2):
            k = (shift << 60) | (keys[i] << 40) | (keys[i+1] << 20) | keys[i+2]
            out[k] = i if k not in out else -1
    return {k:v for k,v in out.items() if v >= 0}


def votes(x, y):
    # Sample the shorter index, looking up all positions on the other side.
    if len(x) > len(y):
        return Counter({-d:n for d,n in votes(y,x).items()})
    from itertools import islice
    step = max(1, len(x)//12000)
    return Counter(y[k]-i for k,i in islice(x.items(), 0, None, step) if k in y)


def offsets(a,b):
    exact = votes(a.exact_anchors, b.exact_anchors)
    visual = votes(a.visual_anchors, b.visual_anchors)
    candidates = [d for d,_ in exact.most_common(12)]
    candidates.extend(d for d,n in visual.most_common(12) if n >= 3)
    ends = [0, len(b.frames)-len(a.frames)]
    for d in dict.fromkeys(candidates + ends):
        ia, ib = max(0,-d), max(0,d)
        n = min(len(a.frames)-ia, len(b.frames)-ib)
        if n < 3:
            continue
        if n > 500 and d not in exact:
            # Skip accidental band collisions without walking the entire movie.
            checks = range(0,n,max(1,n//100))
            if sum(close(a,b,ia+i,ib+i) for i in checks) < 5 and visual[d] < 10:
                continue
        yield d


def close(a,b,i,j):
    if i >= len(a.perceptual) or j >= len(b.perceptual):
        return False
    h,l = a.perceptual[i]
    k,m = b.perceptual[j]
    return (h^k).bit_count() <= 6 and abs(l-m) <= 10


def gaps(total, intervals):
    end, out = 0, []
    for start, stop in sorted(intervals):
        if start > end:
            out.append([end, start])
        end = max(end, stop)
    if end < total:
        out.append([end,total])
    return out


def regions_for(a,b):
    """Non-overlapping runs, preferring exact evidence. Gaps remain unverified."""
    best, runs = None, []
    for d in offsets(a,b):
        ia, ib = max(0,-d), max(0,d)
        n = min(len(a.frames)-ia, len(b.frames)-ib)
        exact = [a.frames[ia+i] == b.frames[ib+i] for i in range(n)]
        similar = [ok or close(a,b,ia+i,ib+i) for i,ok in enumerate(exact)]
        hits = sum(similar)
        strong = False
        for flags, kind in ((exact,"decoded"), (similar,"visual")):
            for x,y in matching_runs(flags,3):
                seq = a.frames if kind == "decoded" else a.perceptual
                if kind == "visual" and (y-x < min(n,8) or all(exact[x:y])):
                    continue
                variety = 2 if kind == "visual" and y-x == n else 5
                if len(set(seq[ia+x:ia+y])) < min(y-x, 3 if kind=="decoded" else variety):
                    continue
                if kind == "visual" and len(set(b.perceptual[ib+x:ib+y])) < min(y-x,variety):
                    continue
                strong = True
                runs.append((kind, y-x, ia+x, ib+x))
        if not strong or hits < min(max(3,(4*n+4)//5),max(3,round(float(a.rate)))) or hits/n < .5:
            continue
        score = (sum(exact),hits,n)
        if best is None or score > best[0]:
            best = (score,ia,ib,n,exact,similar)
    # Bound secondary evidence for pathological noisy captures.
    regions = []
    for kind,n,ia,ib in sorted(runs, key=lambda r:(r[0],-r[1],r[2],r[3])):
        if len(regions) == 256:
            break
        if kind == "visual" and best and ib-ia != best[2]-best[1]:
            continue
        if any((ia < r["a"][1] and ia+n > r["a"][0]) or
               (ib < r["b"][1] and ib+n > r["b"][0]) for r in regions):
            continue
        if not best and (kind != "decoded" or n < 5):
            continue
        regions.append(dict(a=[ia,ia+n],b=[ib,ib+n],kind=kind))
    if best is None and regions:
        r = regions[0]
        ia, ib = r["a"][0], r["b"][0]
        n = r["a"][1]-ia
        best = ((n,n,n), ia,ib,n,[True]*n,[True]*n)
    return best, sorted(regions,key=lambda r:r["a"])


def audio_links(a,b):
    """Independent audio discovery. No approximate hit can qualify a keeper."""
    links = []
    for i,x in enumerate(a.audio):
        for j,y in enumerate(b.audio):
            if not x.get("sha256") or any(x[k]!=y[k] for k in ("channels","rate","layout")):
                continue
            if x["sha256"] == y["sha256"] and x["samples"] == y["samples"]:
                links.append(dict(a_track=i,b_track=j,type="same decoded PCM",samples=x["samples"],
                                  silent=not any(x.get("windows", []))))
                continue
            left, right = x.get("windows", []), y.get("windows", [])
            if not left or not right:
                continue
            xa, ya = anchors(left), anchors(right)
            offsets = Counter(ya[k]-pos for k,pos in xa.items() if None not in k and k in ya)
            for d,_ in offsets.most_common(3):
                ia,ib = max(0,-d),max(0,d)
                width = x["window_samples"]
                matches = [bool(u and u==v) for u,v in zip(left[ia:],right[ib:])]
                for start,end in matching_runs(matches,3)[:32]:
                    links.append(dict(a_track=i,b_track=j,type="PCM window hash hint",
                                      a_sample=(ia+start)*width,b_sample=(ib+start)*width,
                                      samples=(end-start)*width))
    return links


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
        same_pcm = bool(sa == sb and x.get("sha256") and x["sha256"] == y.get("sha256")
                        and x["samples"] == y["samples"])
        if not same_pcm:
            ensure_pcm(a, x)
            ensure_pcm(b, y)
        if min(sa,sb)<0 or (not same_pcm and (not x["pcm"].exists() or not y["pcm"].exists())):
            return {"status":"audio timing/coverage unresolved", "tracks":results}
        count = min(count,x["samples"]-sa,y["samples"]-sb)
        if count <= 0:
            return {"status":"audio timing/coverage unresolved","tracks":results}
        width=x["channels"]*4
        mismatches=[]
        differing_channels = set()
        if not same_pcm:
            with x["pcm"].open("rb") as fa, y["pcm"].open("rb") as fb:
                fa.seek(sa*width)
                fb.seek(sb*width)
                for pos in range(0,count,sr):
                    length=min(sr,count-pos)*width
                    ba,bb=fa.read(length),fb.read(length)
                    if len(ba)!=length or len(bb)!=length:
                        raise OSError("Short scratch PCM read")
                    if ba!=bb:
                        mismatches.append([pos/sr,min(pos+sr,count)/sr])
                        for ch in range(x["channels"]):
                            if any(ba[o::width]!=bb[o::width] for o in range(ch*4,ch*4+4)):
                                differing_channels.add(ch)
        full_a = sa==0 and count==x["samples"]
        full_b = sb==0 and count==y["samples"]
        complete = count >= round(Fraction(n)*sr/a.rate)-1
        results.append(dict(samples=count, a_start_sample=sa,b_start_sample=sb,
                            differing_channels=sorted(differing_channels),
                            offset_samples=sb-sa,
                            mismatch_seconds_relative=mismatches, exact=not mismatches and complete,
                            full_a=full_a,full_b=full_b,
                            known_start=(bool(x["layout"]) and bool(y["layout"])
                                         and all(str(z) in ("0","0.0","0.000000") for z in
                                                 (x["start"], y["start"], a.video.get("start_time"),
                                                  b.video.get("start_time")))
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
    for phase,sampled in enumerate(fast.phases):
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
                "regions":[dict(a=[0,len(a.frames)], b=[0,len(b.frames)], kind="bytes")],
                "frames":min(len(a.frames),len(b.frames)), "exact_frames":min(len(a.frames),len(b.frames)),
                "full_a":True,"full_b":True,"audio":{"status":"identical file bytes","tracks":[]},
                "verified":a.clean and b.clean, "mismatch_frames":[]}
    if not a.rate or not b.rate or not a.frames or not b.frames:
        return None
    if a.rate!=b.rate:
        return compare_double_rate(a,b) if compare_audio else None
    best, regions = regions_for(a,b)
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
    multi = len({r["b"][0]-r["a"][0] for r in regions}) > 1
    uncovered = {side:gaps(len(c.frames), (r[side] for r in regions)) for side,c in zip("ab",(a,b))}
    recovery = []
    for here,other,clip,peer in (("a","b",a,b),("b","a",b,a)):
        if not clip.dv.get("ranges") or clip.dv.get("frames_checked") != len(clip.frames):
            continue
        for kind, intervals in clip.dv["ranges"].items():
            if kind not in ("video_sta","audio_errors","dif_structure"):
                continue
            for start,end in intervals:
                mapped = start + (ib-ia if here=="a" else ia-ib)
                if not multi and 0 <= mapped and mapped+end-start <= len(peer.frames):
                    recovery.append(dict(affected=here,kind=kind,frames=[start,end],
                                         inspect=other,other_frames=[mapped,mapped+end-start],
                                         other_issues=bool(peer.issues)))
    return dict(type="multiple matching regions" if multi else
                "full overlap" if full_a and full_b else "contained overlap" if full_a or full_b else "partial overlap",
                regions=regions, uncovered=uncovered, recovery_review=recovery,
                a_start=ia,b_start=ib,frames=n,exact_frames=sum(exact),
                perceptual_frames=sum(similar),full_a=full_a,full_b=full_b,
                mismatch_frames=matching_runs([not x for x in exact]),
                perceptual_mismatch_frames=matching_runs([not x for x in similar]),
                audio=audio,verified=verified and not multi,same_video_format=same_format)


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
            if p.suffix.lower() in VIDEO|{".idx", ".dat"}:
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


def provenance(clips,idx,root,pairs,expected=()):
    sources=[c for c in clips if c.variant=="source"]
    derivative=[c for c in clips if c.variant!="source"]
    rows=[]
    by_name = {str(s.path.relative_to(root)):s for s in sources}
    for d in derivative:
        _,prefix,_,_=identity(d.path)
        name = str(d.path.relative_to(root))
        evidence = [p for p in pairs if name in (p["a"],p["b"])
                    and (p["a"] in by_name or p["b"] in by_name)]
        matched = {p["b"] if p["a"] == name else p["a"] for p in evidence}
        # A partial alternate capture may also match. Surface full-track
        # corroboration separately without hiding the other video overlaps.
        def pcm_key(c):
            if not c.audio or any(not t["sha256"] or not any(t.get("windows",[])) for t in c.audio):
                return None
            return tuple((t["sha256"],t["samples"],t["rate"],t["channels"],t["layout"])
                         for t in c.audio)
        track_key = pcm_key(d)
        corroborated = sorted(n for n in matched if track_key and pcm_key(by_name[n])==track_key)
        recorded = d.manifest.get("status") == "verified"
        if recorded:
            candidates = [by_name[n] for n in d.manifest["source_matches"] if n in by_name]
            reason = "manifest verified"
        elif corroborated:
            candidates = [by_name[n] for n in corroborated]
            reason = "video overlap and full PCM hash"
        elif matched:
            candidates = [by_name[n] for n in sorted(matched)]
            reason = "content overlap only"
        else:
            candidates = [s for s in sources if identity(s.path)[1].casefold() == prefix.casefold()]
            reason = "filename-associated (not proven)"
        row = dict(derivative=name, candidates=[str(s.path.relative_to(root)) for s in candidates],
                   status="unresolved in scan scope" if not candidates else
                   "ambiguous" if len(candidates)>1 else reason, basis=reason)
        row["other_overlaps"] = sorted(matched-set(row["candidates"]))
        if len(candidates)==1:
            s=candidates[0]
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
            for p in evidence if any(n in row["candidates"] for n in (p["a"],p["b"]))]
        rows.append(row)
    for s in sources:
        source_name = str(s.path.relative_to(root))
        related_names = {r["derivative"] for r in rows if r.get("candidates") == [source_name]
                         and r["basis"] in ("manifest verified", "video overlap and full PCM hash")}
        related = [d for d in derivative if str(d.path.relative_to(root)) in related_names]
        sidecars=[str(p.relative_to(root)) for p in idx if p.parent==s.path.parent and p.stem.casefold()==s.path.stem.casefold()]
        variants = {d.variant for d in related}
        rows.append(dict(source=str(s.path.relative_to(root)),sidecars=sidecars,
                         derivatives=[str(d.path.relative_to(root)) for d in related],
                         status="source inventory" if related else "no associated derivative found",
                         expected_variants=sorted(expected) or None,
                         missing_expected_variants=sorted(set(expected) - variants)))
    return rows


def audio_offsets(a, b, cache, evidence, version):
    from tapeshift_audio import annotate, needs_review
    if not any(needs_review(x,y,t) for x,y,t in zip(a.audio,b.audio,evidence["audio"]["tracks"])):
        return
    key = (version,a.cache_key,b.cache_key,evidence["a_start"],evidence["b_start"])
    reusable = a.cacheable and b.cacheable
    cached = cache.get("sample_offsets", key) if reusable else None
    if cached is not None:
        evidence["audio"] = cached
        return
    annotate(a,b,evidence,ensure_pcm)
    if reusable:
        cache.put("sample_offsets", key, evidence["audio"])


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


def inventory_all(roots, extensions=None):
    entries = [inventory(r) for r in roots]
    allowed = set(extensions or VIDEO) | {".idx", ".dat"}
    return (sorted({p for paths,_ in entries for p in paths if p.suffix.lower() in allowed}),
            [s for _,skips in entries for s in skips])


def scan_order(media, stamps):
    """Spread same-size inputs across the queue to improve cross-name cache reuse.

    Scheduling cannot establish identity. Every file is still SHA-256 checked.
    Report order and keeper selection remain independent of completion order.
    """
    seen = Counter()
    order = []
    for i, path in enumerate(media):
        size = stamps[path][0]
        order.append((seen[size],i))
        seen[size] += 1
    return [i for _,i in sorted(order)]


def audit(root, scratch, jobs=1, cache=None, previews=0, *, roots=None, roles=None,
          finder=False, expected=(), listing=None, extensions=None):
    roots = roots or [root]
    cache = cache or Cache(None)
    paths,skipped = listing or inventory_all(roots,extensions)
    idx=[p for p in paths if p.suffix.lower()==".idx"]
    media=[p for p in paths if p.suffix.lower() in VIDEO]
    auxiliary = sorted(set(paths)-set(media))
    stamps = {p:snapshot(p) for p in paths}
    clips=[None]*len(media)
    start=monotonic()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        order = scan_order(media, stamps) if cache.db and jobs > 1 else range(len(media))
        pending = {pool.submit(scan,media[i],scratch,i,cache):i for i in order}
        try:
            for completed,future in enumerate(as_completed(pending),1):
                i = pending[future]
                clips[i] = future.result()
                for parent in media[i].parents:
                    if parent in (roles or {}):
                        clips[i].role = roles[parent]
                        break
                hit = clips[i].cache_hit
                cache.stats["hits" if hit else "misses"] += 1
                eta = (monotonic()-start)*(len(media)-completed)/completed
                print(f"{'Reused' if hit else 'Scanned'} {completed}/{len(media)}: "
                      f"{media[i]} (ETA ~{eta:.0f}s)", file=sys.stderr,flush=True)
        finally:
            for future in pending:
                future.cancel()
    lookup = {str(c.path.relative_to(root)):c for c in clips}
    manifests = verify_records(root, clips)
    for record in manifests:
        lookup[record["derivative"]].manifest = record
    # Match only within a review group. Source/export links are kept
    # separately for provenance, never in the duplicate graph or previews.
    pairs, audio_matches, provenance_links = [], [], []
    groups = [group(dict(path=str(c.path), variant=c.variant, streams=c.probe.get("streams",[]))) for c in clips]
    recommendations={name:"Retain: no verified redundant coverage" for name in lookup}
    print(f"Comparing {len(clips)} clips",file=sys.stderr,flush=True)
    audio_version = digest(Path(__file__).with_name("tapeshift_audio.py"))
    compared = 0
    pair_total = len(clips)*(len(clips)-1)//2
    comparison_start = monotonic()
    for i,a in enumerate(clips):
        if not a.clean:
            recommendations[str(a.path.relative_to(root))]="Retain: integrity review required"
        for j in range(i+1,len(clips)):
            if compared and compared % 100 == 0:
                eta = (monotonic()-comparison_start)*(pair_total-compared)/compared
                print(f"Compared {compared}/{pair_total} pairs (ETA ~{eta:.0f}s)",
                      file=sys.stderr,flush=True)
            compared += 1
            b=clips[j]
            same = groups[i] == groups[j]
            if not same and (a.variant=="source") == (b.variant=="source"):
                continue
            links = audio_links(a,b) if same else []
            if links:
                audio_matches.append(dict(a=str(a.path.relative_to(root)),b=str(b.path.relative_to(root)),
                                          tracks=links))
            try:
                evidence=cached_comparison(a,b,cache)
                if evidence and same:
                    audio_offsets(a,b,cache,evidence,audio_version)
            except OSError as e:
                skipped.append(f"Comparison failed: {a.path} / {b.path}: {e}")
                continue
            if evidence is None:
                continue
            pa,pb=str(a.path.relative_to(root)),str(b.path.relative_to(root))
            evidence.update(a=pa,b=pb,rate=str(a.rate))
            if not same:
                evidence["verified"] = False
                provenance_links.append(evidence)
                continue
            if any(c.manifest.get("status") in ("invalid", "unresolved", "mismatch") for c in (a,b)):
                evidence.update(verified=False, reason="Provenance needs review")
            if a.rate and b.rate:
                n=evidence["frames"]
                evidence["a_seconds"]=[float(evidence["a_start"]/a.rate),float((evidence["a_start"]+evidence.get("a_frames",n))/a.rate)]
                evidence["b_seconds"]=[float(evidence["b_start"]/b.rate),float((evidence["b_start"]+evidence.get("b_frames",n))/b.rate)]
            pairs.append(evidence)
    sidecars = []
    for p in auxiliary:
        try:
            entry = dict(path=str(p.relative_to(root)),bytes=p.stat().st_size,sha256=digest(p))
            if p.suffix.lower() == ".idx":
                import tapeshift_review
                entry["index"] = tapeshift_review.index_hints(p)
            sidecars.append(entry)
        except OSError as e:
            sidecars.append(dict(path=str(p.relative_to(root)),error=str(e)))
            skipped.append(str(e))
    for c in clips:
        if c.manifest.get("status") in ("invalid", "unresolved", "mismatch"):
            c.issues.append("Manifest: " + c.manifest["detail"])
            recommendations[str(c.path.relative_to(root))] = "Retain: provenance review required"
    from tapeshift_version import VERSION
    result = dict(schema=3, tapeshift=VERSION, root=str(root), scope=dict(roots=list(map(str, roots))),
                  skipped=skipped, clips=[c.summary(root) for c in clips], audio_matches=audio_matches,
                  sidecars=sidecars, pairs=pairs,
                  recommendations=recommendations, media_changed=False, cache=cache.stats)
    import tapeshift_review
    tapeshift_review.explain(result)
    if previews:
        preview_key = fingerprint(digest(Path(__file__).with_name("tapeshift_qc.py")), previews,
                                  [(name, c.cache_key, c.dv, c.variant, c.issues) for name,c in lookup.items()], pairs)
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
    result["scope"]["media_extensions"] = sorted(extensions or VIDEO)
    if inventory_all(roots,extensions) != (paths, []) or any(snapshot(p) != stamps[p] for p in paths):
        skipped.append("Inventory changed or incomplete. Repeat on stable media.")
        result["media_changed"] = None
    if previews and not skipped and saved is None and all(
            view.get("jpeg") for item in result["previews"] for view in item["views"]):
        cache.put("previews", preview_key, result["previews"])
    result["sony"] = tapeshift_review.sony(result)
    result["provenance"] = provenance(clips,idx,root,provenance_links,expected)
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
        if c.variant == "source":
            if c.clean:
                recommendations[name] = "Keep original capture and sidecars, even if another capture matches."
            continue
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
                reason = ("Same file hash. Tie broken by stable path order, no health preference."
                          if p["type"]=="byte-identical" else
                          "All decoded frames and PCM covered by one clean same-variant recording. "
                          "Container metadata can still differ.")
                candidates.append(dict(candidate=name,keeper=keeper,bytes=c.size,reason=reason,
                                       evidence=p["type"],action="Manual review only; preserve metadata, sidecars, independent backup and project references"))
                recommendations[name]=f"Review only. Retain until reviewed against {keeper}. {reason}"
                recommendations[keeper]="Retain as comparison copy. " + reason
                break
        if keeper is None:
            retained.add(name)
    result.update(candidates=candidates, potential_logical_bytes=sum(c["bytes"] for c in candidates))
    # Human review is intentionally downstream of all media decisions. Never
    # put labels or tag outcomes into clip, pair or thumbnail checkpoints.
    if finder:
        import tapeshift_finder
        result["finder"] = tapeshift_finder.validate(result, root)
    result["summary"] = tapeshift_review.summary(result)
    result["elapsed_seconds"] = monotonic()-start
    return absolute_report(result)


def main(argv=None, pilot=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="*", type=Path, help="archive roots (read only)")
    parser.add_argument("--source", action="append", default=[], type=Path)
    parser.add_argument("--derivative", action="append", default=[], type=Path)
    parser.add_argument("--choose", action="store_true", help="select a scan folder on macOS")
    parser.add_argument("--media-extension", action="append", choices=sorted(VIDEO),
                        type=lambda x:"."+x.lower().lstrip("."), help="limit video types, repeatable")
    parser.add_argument("--expect", action="append", default=[],
                        choices=("interlaced","deinterlaced","proxy"))
    parser.add_argument("--finder-tags", action="store_true")
    parser.add_argument("--compare-report", type=Path, help="compare a trusted earlier report's inventory")
    parser.add_argument("--preflight", action="store_true", help="estimate coverage and storage only")
    parser.add_argument("--output", required=not pilot, type=Path, help="local audit folder outside archive")
    parser.add_argument("--jobs", type=int, default=min(2,os.cpu_count() or 1), help="parallel scans")
    parser.add_argument("--previews", type=int, metavar="N",
                        help=f"Optional count limit for playback and stills. Stills default to 6 or 24 with --av-previews, max {MAX_PREVIEWS}. Set 0 to disable both")
    import tapeshift_motion as av
    av.options(parser)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true", help="reuse a previous audit or continue an interrupted scan")
    mode.add_argument("--no-cache", action="store_true", help="skip persistent checkpoints")
    args = parser.parse_args(argv)
    av.validate(parser,args)
    if args.jobs < 1:
        parser.error("jobs must be positive")
    stills = args.previews if args.previews is not None else (24 if args.av_previews else 6)
    if not args.av_previews and stills > MAX_PREVIEWS:
        parser.error(f"stills must be 0 to {MAX_PREVIEWS}")
    if not all(shutil.which(x) for x in ("ffmpeg", "ffprobe")):
        parser.error("ffmpeg and ffprobe required")
    try:
        if args.choose:
            args.root.append(scope.folder())
        sources = scope.select_roots(args.source)
        derivatives = scope.select_roots(args.derivative)
        if any(a.samefile(b) for a in sources for b in derivatives):
            raise ValueError("Conflicting roles for the same directory")
        roles = {**dict.fromkeys(sources, "source"), **dict.fromkeys(derivatives, "derivative")}
        roots = scope.minimal(scope.select_roots(args.root + sources + derivatives))
        if not roots:
            raise ValueError("Specify scan roots or use --choose")
        root = Path(os.path.commonpath(roots))
        output = scope.outside(roots, args.output or scope.default_output())
        listing = inventory_all(roots,args.media_extension)
        budget = {}
        if pilot or args.preflight:
            budget = scope.preflight(roots, listing[0], output, VIDEO)
            if args.preflight:
                return 0
            if not args.output:
                output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with workspace(roots, output, args.resume, not args.no_cache) as cache:
            with tempfile.TemporaryDirectory(prefix="work-", dir=output) as work:
                result = audit(root, Path(work), args.jobs, cache, min(stills,MAX_PREVIEWS), roots=roots,
                               roles=roles, finder=args.finder_tags, expected=args.expect, listing=listing,
                               extensions=args.media_extension)
            result["scope"].update(budget)
            if args.compare_report:
                import tapeshift_review
                try:
                    prior = absolute_report(json.loads(args.compare_report.read_text(encoding="utf-8")))
                    if not prior.get("root"):
                        raise ValueError("Prior inventory has no scan root")
                    result["inventory_changes"] = tapeshift_review.changes(prior, result)
                    result["prior_content_links"] = tapeshift_review.links(prior, result)
                except (KeyError, TypeError, AttributeError) as exc:
                    raise ValueError("Invalid prior inventory report") from exc
            dest = output
            if any((output / name).exists() or (output / name).is_symlink()
                   for name in ("report.json", "report.html")):
                dest = Path(tempfile.mkdtemp(prefix="run-", dir=output))
            # Publish the completed evidence first so playback interruptions
            # can resume from JSON without repeating the archive scan.
            with (dest / "report.json").open("x", encoding="utf-8") as f:
                json.dump({k:v for k,v in result.items() if k != "previews"},f,indent=2,ensure_ascii=False)
            motion = {}
            if not result["skipped"] and result.get("media_changed") is False:
                motion = av.prepare(result,roots,dest,args,workspace=output)
            page = report_html(result,motion=motion,report_path=dest/"report.json")
            with (dest / "report.html").open("x", encoding="utf-8") as f:
                f.write(page)
        from tapeshift_guide import brief
        print(brief(result), file=sys.stderr)
        print(dest / "report.html")
        if result["skipped"]:
            return 1
    except KeyboardInterrupt:
        print("Interrupted. " + ("Restart in a fresh directory." if args.no_cache else
              "Use --resume with the same root and output to reuse completed checks."), file=sys.stderr)
        return 130
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
