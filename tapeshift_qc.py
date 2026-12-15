"""Offline review. Preview selection is independent of the keeper decision."""
import base64
from collections import defaultdict
from fractions import Fraction
from heapq import nsmallest
import html
import json
from pathlib import Path
import re
import subprocess

MAX_PREVIEWS = 48


def _frames(root, name, indices):
    """Select by decoded ordinal, once per clip, without keyframe seek rounding."""
    path = root / name
    if (".." in Path(name).parts or root not in path.parents or
            path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError("Source path changed or inaccessible")
    positions = sorted(indices)
    selector = "+".join(f"eq(n,{i})" for i in positions)
    # Use display aspect ratio for non-square DV pixels and bound the output dimensions.
    vf = (f"select='{selector}',scale=w='min(432,288*dar)':h='min(288,432/dar)':"
          "flags=lanczos,setsar=1")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
           "-threads", "2", "-filter_threads", "1", "-i", str(path), "-map", "0:v:0",
           "-vf", vf, "-fps_mode", "passthrough", "-frames:v", str(len(positions)),
           "-c:v", "mjpeg", "-threads", "1", "-q:v", "3", "-f", "image2pipe", "-"]
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    # Require one complete JPEG for every requested frame or withhold the batch.
    images = proc.stdout.split(b"\xff\xd9")
    # A concealed DV frame can still be the picture a player will display.
    # Keep the strict decoder exit/count tests and reject all other errors.
    fatal = any(not re.fullmatch(rb"\[dvvideo @ [^]]+\] Concealing bitstream errors", line)
                for line in proc.stderr.splitlines())
    if (proc.returncode or fatal or images.pop() or len(images) != len(positions)
            or any(not image.startswith(b"\xff\xd8") for image in images)):
        raise ValueError("Could not decode all selected frames")
    return {i: base64.b64encode(im + b"\xff\xd9").decode("ascii")
            for i, im in zip(positions, images)}


def _candidates(report, clips, limit):
    # Give each pair a turn before sampling a second discrepancy in the same pair.
    for number, pair in enumerate(report["pairs"]):
        ranges = pair.get("perceptual_mismatch_frames") or pair.get("mismatch_frames", [])
        if not ranges:
            continue
        reason = "Visual difference" if pair.get("perceptual_mismatch_frames") else "Pixel hash difference"
        rate = Fraction(pair.get("comparison_rate") or clips[pair["a"]]["rate"])
        steps = [int(Fraction(clips[pair[side]]["rate"]) / rate) for side in "ab"]
        for rank, (start, end) in enumerate(ranges[:limit]):
            refs = [(pair[s], pair[s+"_start"] + start * step) for s, step in zip("ab", steps)]
            priority = (rank, not pair.get("perceptual_mismatch_frames"), end - start, number)
            yield priority, reason, number, refs
    for clip in clips.values():
        dv = clip.get("dv") or {}
        if dv.get("frames_checked") != clip["frames"] or dv.get("status") == "incomplete":
            continue
        for rank, event in enumerate(dv.get("events", [])[:limit]):
            # Raw DV and decoded frame counters can diverge even with equal totals.
            reason = f"DV {event['kind']} · expected frame"
            name, frame = clip["path"], event["frame"]
            refs, number = [(name, frame)], None
            for i, pair in enumerate(report["pairs"]):
                if "comparison_rate" in pair or name not in (pair["a"], pair["b"]):
                    continue
                here, other = ("a", "b") if pair["a"] == name else ("b", "a")
                offset = frame - pair[here + "_start"]
                if 0 <= offset < pair["frames"] and not clips[pair[other]]["issues"]:
                    refs.append((pair[other], pair[other + "_start"] + offset))
                    number = i
                    break
            yield (rank, False, 0, len(report["pairs"])), reason, number, refs


def _selections(report, clips, limit):
    choices = _candidates(report, clips, limit)
    seen = set()
    for _, reason, number, refs in nsmallest(limit * 3, choices, key=lambda x: x[0]):
        key = tuple(sorted(refs))
        if key in seen:
            continue
        seen.add(key)
        yield dict(reason=reason, pair=number, views=[
            dict(path=name, frame=i, seconds=float(i / Fraction(clips[name]["rate"]))
                 if Fraction(clips[name]["rate"]) else None) for name, i in refs])
        if len(seen) == limit:
            break


def add_previews(report, root, limit):
    """Attach a bounded set of local images to the in-memory HTML view."""
    if not 0 <= limit <= MAX_PREVIEWS:
        raise ValueError(f"Preview count must be between 0 and {MAX_PREVIEWS}")
    if not limit:
        return
    clips = {clip["path"]: clip for clip in report["clips"]}
    report["previews"] = list(_selections(report, clips, limit))
    requests = defaultdict(dict)
    for preview in report["previews"]:
        for view in preview["views"]:
            name, i = view["path"], view["frame"]
            if 0 <= i < clips[name]["frames"]:
                requests[name].setdefault(i, []).append(view)
    for name, batch in requests.items():
        try:
            images = _frames(Path(root).resolve(strict=True), name, batch)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            continue  # Missing previews are explicitly labeled. Preserve comparison evidence.
        for i, views in batch.items():
            for view in views:
                view["jpeg"] = images[i]


def _time(seconds):
    if seconds is None:
        return "Time unavailable"
    minutes, ms = divmod(round(seconds * 1000), 60_000)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{ms // 1000:02}.{ms % 1000:03}"


def _escape(value):
    return html.escape(str(value))


def _detail(label, obj, anchor=""):
    data = _escape(json.dumps(obj, ensure_ascii=False, indent=2))
    return f'<details {anchor}><summary>{_escape(label)}</summary><pre>{data}</pre></details>'


def _table(headers, rows):
    heads = "".join(f"<th>{_escape(h)}</th>" for h in headers)
    data = "".join("<tr>" + "".join(f"<td>{_escape(x)}</td>" for x in row)
                   + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{heads}</tr></thead><tbody>{data}</tbody></table></div>'


def _preview(preview):
    pair = preview["pair"]
    link = f'<a href="#pair-{int(pair)}">Overlap evidence ↓</a>' if pair is not None else ""
    parts = [f'<article><header><strong>{_escape(preview["reason"])}</strong>{link}</header><div class="views">']
    for v in preview["views"]:
        label = f'{v["path"]} · frame {v["frame"]}'
        image = (f'<img alt="{_escape(label)}" loading="lazy" src="data:image/jpeg;base64,{_escape(v["jpeg"])}">'
                 if v.get("jpeg") else '<div class="missing">Preview unavailable</div>')
        parts.append(f'<figure>{image}<figcaption>{_escape(v["path"])}<br>'
                     f'<b>Frame {_escape(v["frame"])}</b> · {_time(v["seconds"])}</figcaption></figure>')
    return "".join(parts) + "</div></article>"


_STYLE = """
*{box-sizing:border-box}body{font:15px/1.5 system-ui,sans-serif;margin:auto;max-width:1060px;
padding:2rem 4% 4rem;color:#152f36;background:#f4f7f6;overflow-wrap:anywhere}
h1,h2{letter-spacing:-.03em;line-height:1.2}h1{margin:0}h2{margin:2rem 0 .8rem;font-size:1.28rem}
section,article,.scroll,details{border:1px solid #cad9d7;border-radius:9px;background:white;
margin:.7rem 0}section,article,summary{padding:.9rem 1rem}
section{border-left:4px solid #d07a15}header,nav,.views{display:flex;gap:.9rem;justify-content:space-between}
header,nav{flex-wrap:wrap;align-items:center}nav{justify-content:start;margin-top:1.2rem}
figure{margin:.8rem 0 0;min-width:0;flex:1}img,.missing{display:grid;place-items:center;aspect-ratio:3/2;
width:100%;object-fit:contain;border-radius:5px;color:white;background:#112125}
figcaption,code,pre{font:13px/1.6 ui-monospace,monospace}figcaption{margin-top:.4rem}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;text-align:left;font-size:14px}
th,td{padding:.65rem .8rem;vertical-align:top}tr+tr{border-top:1px solid #e1e8e7}
th{background:#e2ece9;white-space:nowrap}summary{cursor:pointer}pre{white-space:pre-wrap;
padding:1rem;background:#edf2f1;margin:0}a{color:#09675c;text-underline-offset:.16em}
details:target{outline:2px solid #14786f}
@media(max-width:530px){.views{display:block}body{padding-top:1rem}.scroll{font-size:13px}}
"""


def report_html(report):
    """Render plain, escaped, self-contained HTML without touching media."""
    clips, pairs, candidates = report["clips"], report["pairs"], report["candidates"]
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width, initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
           'img-src data:; style-src \'unsafe-inline\'">'
           f'<title>TapeShift Verify</title><style>{_STYLE}</style></head><body>',
           '<header><h1>TapeShift Verify</h1>Read-only archive audit</header>',
           f'<code>{_escape(report.get("root", ""))}</code>',
           f'<p>{len(clips)} clips · {len(pairs)} overlap findings · {len(candidates)} review candidates · '
           f'{report["potential_logical_bytes"]/1e9:.2f} GB in candidate files</p>',
           '<section>Keep originals and IDX sidecars. Review differences and independently verify backups '
           'before any cleanup. A scan can miss overlaps. Candidate sizes are logical file sizes. No media changed.</section>']
    if report["skipped"]:
        out.append('<section>Incomplete coverage. Check skipped paths.</section>' + _detail("Skipped paths", report["skipped"]))
    for key in ("scope", "cache"):
        if key in report:
            label = key.title()
            if key == "cache" and report[key].get("persistent"):
                stats = report[key]
                label = (f'Cache · {stats["hits"]} reused scans · {stats["pair_hits"]} reused comparisons'
                         f' · {stats["errors"]} cache errors')
            out.append(_detail(label, report[key]))
    out.append('<nav><a href="#recommendations">Recommendations</a><a href="#overlap">Overlaps</a>'
               '<a href="#integrity">Integrity</a><a href="#provenance">Provenance</a></nav>')
    if report.get("previews"):
        out.append('<h2>Frame review</h2><p>Selected differences only. Frame numbers start at zero. '
                   'Times are estimated from each file’s frame rate. Re-encoding can change pixels. '
                   'DV previews may show decoder concealment. Inspect originals at full resolution before judging damage.</p>')
        out.extend(_preview(p) for p in report["previews"])
    out.append('<h2 id="recommendations">Review recommendations</h2>')
    if candidates:
        out.append(_table(["Candidate", "Retained file", "Evidence", "GB"],
                          [(p["candidate"], p["keeper"], p["evidence"], round(p["bytes"]/1e9, 3))
                           for p in candidates]))
    out.append(_table(["File", "Recommendation"], report["recommendations"].items()))
    out.append('<h2 id="overlap">Overlap evidence</h2><p>Mismatch ranges start at the overlap origin '
               'and exclude the end frame. For 2× comparisons, each step advances two frames on the faster side. '
               'Approximate matches require review.</p>')
    for i, p in enumerate(pairs):
        evidence = ("Sampled at alternate frames" if "comparison_rate" in p else
                    f'{p["exact_frames"]}/{p["frames"]} exact frames')
        status = "Verified overlap" if p["verified"] else "Review required"
        label = f'{p["type"]} · {p["a"]} ↔ {p["b"]} | {evidence} | {p["audio"]["status"]} | {status}'
        out.append(_detail(label, p, f'id="pair-{i}"'))
    out += ['<h2 id="integrity">Integrity inventory</h2>',
            _table(["File", "Variant", "Frames", "Duration", "Issues", "Notes"],
                   [(c["path"], c["variant"], c["frames"], _time(c["duration"]),
                     " / ".join(c["issues"]) or "No detected decode issues", " / ".join(c["notes"])) for c in clips])]
    for clip in clips:
        if clip.get("dv") and clip["dv"].get("status") != "not_applicable":
            out.append(_detail(f'DV analysis · {clip["path"]}', clip["dv"]))
    out.append('<h2 id="provenance">Provenance and IDX</h2>')
    for clip in clips:
        m = clip.get("manifest")
        if m:
            out.append(_detail(f'Manifest {m.get("status", "")} · {clip["path"]}', m))
    out.extend([_detail("Source associations", report["provenance"]),
                _detail("IDX inventory", report["sidecars"]), "</body></html>"])
    return "".join(out)
