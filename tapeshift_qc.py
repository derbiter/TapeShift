"""Offline review. Preview selection is independent of the keeper decision."""
import base64
from collections import defaultdict
from fractions import Fraction
from heapq import nsmallest
import html
import hashlib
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
    # Repeated-message summaries omit the diagnostic being repeated. Request
    # each line so only the known DV concealment warning can be tolerated.
    cmd = ["ffmpeg", "-nostdin", "-v", "repeat+error", "-xerror", "-protocol_whitelist", "file,pipe",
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
        if pair.get("type") == "multiple matching regions":
            # A single best offset can point at the wrong scene after an edit.
            # Compare only gaps where both flanking runs imply the same offset.
            for rank, event in enumerate(pair.get("recovery_review", [])):
                if (event.get("mapping") != "flanking offset" or event.get("peer_markers")
                        or event.get("kind") != "video_sta"):
                    continue
                refs = [(pair[event["affected"]],event["affected_ranges"][0][0]),
                        (pair[event["inspect"]],event["inspect_ranges"][0][0])]
                yield (-1,False,rank,number), "Possible recovery · check both captures", number, refs
            continue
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
                if ("comparison_rate" in pair or pair.get("type") == "multiple matching regions"
                        or name not in (pair["a"], pair["b"])):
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


_SCRIPT = """
const filter = document.getElementById('search');
const warnings = document.getElementById('warnings');
function refresh(){
  const q=filter.value.toLowerCase().trim();
  for(const row of document.querySelectorAll('tbody tr,.entry')){
    row.hidden=(!row.textContent.toLowerCase().includes(q)) ||
      (warnings.checked && row.closest('#finder') && !row.classList.contains('warning'));
  }
}
filter.oninput=refresh;
warnings.onchange=refresh;
for (const table of document.querySelectorAll('table')){
  [...table.querySelectorAll('th')].forEach((th,i)=>{
    const button=document.createElement('button');
    button.textContent=th.textContent+' ↕';
    th.replaceChildren(button);
    let dir=1;
    button.onclick=()=>{
      const body=table.tBodies[0];
      [...body.rows].sort((a,b)=>dir*a.cells[i].innerText.localeCompare(
        b.cells[i].innerText,undefined,{numeric:true})).forEach(r=>body.appendChild(r));
      dir*=-1;
    };
  });
}
"""

_STYLE += """
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:.6rem}
.stats div{display:grid;background:#12363c;color:#cae4e0;padding:1rem;border-radius:10px}
.stats b{font-size:1.3rem;color:white;font-variant-numeric:tabular-nums}
input[type=search]{padding:.7rem;border:1px solid #87aea9;border-radius:6px;width:min(100%,360px)}
button{font:inherit;color:inherit;border:none;background:none;padding:0;cursor:pointer}
.warning{border-left:5px solid #c24e21;background:#fff6ed}
.strip{height:12px;border-radius:2px;position:relative;background:#d7e1e1;overflow:hidden}
.strip span{position:absolute;height:100%;background:#148175}
.strip .damage{background:#c74224;z-index:1}
.timeline{padding:.7rem 1rem;font:13px/1.6 ui-monospace,monospace}
.timeline em{float:right}label{display:inline-block;padding:.5rem}
"""


def _summary(report):
    s = report["summary"]
    counts = s["candidates"]
    items = [("Recordings",s["recordings"]),("Originals",s["originals"]),
             ("Derivatives",s["derivatives"]),("Known duration",_time(s["seconds"])),
             ("Media",f'{s["media_bytes"]/1e9:.2f} GB'),("Integrity review",s["issues"]),
             ("Byte candidates",counts.get("byte-identical",0)),
             ("Contained candidates",counts.get("contained overlap",0)),
             ("Partial pairs",s["pairs"].get("partial overlap",0)),
             ("Unresolved derivatives",s["unresolved_derivatives"]),
             ("Check truncation",s["possible_truncations"]),("Recovery pairs",s["recovery_pairs"]),
             ("Finder warnings",s["finder_warnings"] if "finder" in report else "Off"),
             ("Analysis reused",report["cache"]["hits"]),
             ("Elapsed",_time(report["elapsed_seconds"]))]
    cards = "".join(f"<div><b>{_escape(v)}</b>{k}</div>" for k,v in items)
    return (f'<div class="stats">{cards}</div>'+_detail("Coverage and candidate totals",s)+
            '<label>Search tables and evidence <input type="search" id="search"></label>'
            '<a href="#finder">Finder</a> · <a href="#integrity">Integrity</a> · '
            '<a href="#overlap">Overlaps</a>')


def _finder(section):
    parts = ['<div id="finder"><h2>Finder review</h2><p>'+_escape(section["note"])+'</p>',
             _detail("Tag and outcome totals",section["counts"]),
             '<label><input type="checkbox" id="warnings"> Show Finder warnings only</label>']
    for r in section["rows"]:
        cls = "entry warning" if r["outcome"]=="warning" else "entry"
        parts.append(_detail(f'{r["status"]} · {r["path"]} · {r["reason"]}',r,f'class="{cls}"'))
    return "".join(parts)+"</div>"


def _timeline(p,clips):
    rows = []
    if "comparison_rate" in p:
        return "<p>Alternate-frame sampling. Unchecked fields are omitted from timelines.</p>"
    for side in ("a","b"):
        c = clips[p[side]]
        n = c["frames"]
        if not n:
            continue
        rate = Fraction(c["rate"])
        tracks = []
        def bar(start,end,cls):
            if 0 <= start < end <= n:
                title = f"Frames [{start}, {end})"
                if rate:
                    title += f" · {_time(float(start/rate))} – {_time(float(end/rate))}"
                tracks.append(f'<span class="{cls}" title="{title}" '
                              f'style="left:{100*start/n:.7f}%;width:{100*(end-start)/n:.7f}%"></span>')
        for region in p.get("regions",[]):
            bar(*region[side],"match")
        dv = c.get("dv",{})
        if dv.get("frames_checked")==n and dv.get("status")!="incomplete":
            for kind,events in dv.get("ranges",{}).items():
                if kind!="timecode_break":
                    for start,end in events:
                        bar(start,end,"damage")
        rows.append(f'<div class="timeline"><em>{_time(c["duration"])}</em>{_escape(c["path"])}'
                    f'<div class="strip">{"".join(tracks)}</div></div>')
    return "".join(rows)


def report_html(report):
    """Render plain, escaped, self-contained HTML without touching media."""
    clips, pairs, candidates = report["clips"], report["pairs"], report["candidates"]
    signature = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width, initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
           f"img-src data:; style-src 'unsafe-inline'; script-src 'sha256-{signature}'\">"
           f'<title>TapeShift Verify</title><style>{_STYLE}</style></head><body>',
           '<header><h1>TapeShift Verify</h1>Read-only archive audit</header>',
           f'<code>{_escape(report.get("root", ""))}</code>',
           f'<p>{len(clips)} clips · {len(pairs)} overlap findings · {len(candidates)} review candidates · '
           f'{report["potential_logical_bytes"]/1e9:.2f} GB in candidate files</p>',
           '<section>Keep originals and IDX sidecars. Review differences and independently verify backups '
           'before any cleanup. A scan can miss overlaps. Logical bytes do not guarantee reclaimed space. '
           'TapeShift did not write to the media.</section>']
    if "summary" in report:
        out.append(_summary(report))
    if "finder" in report:
        out.append(_finder(report["finder"]))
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
               'Teal marks matching runs, gray unverified intervals, orange estimated DV issue positions. '
               'Approximate matches require review. Expand for zero-based ranges.</p>')
    lookup = {c["path"]:c for c in clips}
    for i, p in enumerate(pairs):
        evidence = ("Sampled at alternate frames" if "comparison_rate" in p else
                    f'{p["exact_frames"]}/{p["frames"]} exact frames')
        status = "Verified overlap" if p["verified"] else "Review required"
        label = f'{p["type"]} · {p["a"]} ↔ {p["b"]} | {evidence} | {p["audio"]["status"]} | {status}'
        out.append(f'<details id="pair-{i}" class="entry"><summary>{_escape(label)}</summary>'
                   +_timeline(p,lookup)+"<pre>"+_escape(json.dumps(p,indent=2,ensure_ascii=False))+"</pre></details>")
    if report.get("audio_matches"):
        out.append(_detail("Independent audio matches",report["audio_matches"]))
    out += ['<h2 id="integrity">Integrity inventory</h2>',
            _table(["File", "Variant", "Frames", "Duration", "Issues", "Notes"],
                   [(c["path"], c["variant"], c["frames"], _time(c["duration"]),
                     " / ".join(c["issues"]) or "No detected decode issues", " / ".join(c["notes"])) for c in clips])]
    for clip in clips:
        if "events" in clip:
            out.append(_detail("Audio and cadence · "+clip["path"],
                               dict(audio=clip["audio"],events=clip["events"],
                                    review=clip["review"],comparisons=clip["comparisons"]),
                               'class="entry"'))
        if clip.get("dv") and clip["dv"].get("status") != "not_applicable":
            out.append(_detail(f'DV analysis · {clip["path"]}', clip["dv"]))
    out.append('<h2 id="provenance">Provenance and IDX</h2>')
    for clip in clips:
        m = clip.get("manifest")
        if m:
            out.append(_detail(f'Manifest {m.get("status", "")} · {clip["path"]}', m))
    for row in report["provenance"]:
        name = row.get("derivative",row.get("source",""))
        out.append(_detail(f'{row["status"]} · {name}',row,'class="entry"'))
    out.append(_detail("IDX and auxiliary inventory", report["sidecars"]))
    if "sony" in report:
        out.append(_detail("Possible recording segments and shared indexes",report["sony"]))
    if "inventory_changes" in report:
        out.append(_detail("Changes from earlier inventory",report["inventory_changes"]))
        out.append(_detail("Prior file or PCM hashes · historical hints only",report["prior_content_links"]))
    if "summary" in report:
        out.append("<script>"+_SCRIPT+"</script>")
    out.append("</body></html>")
    return "".join(out)
