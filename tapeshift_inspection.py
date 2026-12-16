"""Offline source inspection. Summarize recorded evidence without authorizing cleanup."""
from collections import defaultdict
from fractions import Fraction
from html import escape
import re

from tapeshift_triage import triage


def _complete_audio(clip):
    tracks = clip.get("audio") or []
    if not tracks or not all(t.get("sha256") and t.get("samples") and t.get("channels") and t.get("rate")
                             for t in tracks):
        return None
    return [(t["sha256"],t["samples"],t["channels"],t["rate"]) for t in tracks]


def export_evidence(source, output, link):
    """Keep decoded extent, full PCM and the export's own warnings independent."""
    video = "Length unconfirmed"
    if source.get("frames") and output.get("frames"):
        sr, dr = (Fraction(c.get("rate") or 0) for c in (source,output))
        if sr > 0 and dr > 0:
            if output["frames"]*sr != source["frames"]*dr:
                video = "Length differs"
            elif sr == dr:
                video = "Frame count matches"
            else:
                video = "Duration matches at a different frame rate"
    src, dst = _complete_audio(source), _complete_audio(output)
    audio = "Audio unconfirmed"
    if src and dst:
        audio = "Full decoded audio matches" if src == dst else "Decoded audio differs"
    own = output.get("issues") or []
    basis = link.get("basis") or link.get("status")
    confidence = {"manifest verified": "Manifest verified",
                  "video overlap and full PCM hash": "Picture overlap and full audio match",
                  "content overlap only": "Possible link from shared footage"}.get(basis, "Unconfirmed link")
    return dict(path=output["path"], variant=output["variant"], sha256=output.get("sha256"),
                link=confidence, video=video, audio=audio, issues=own)


def inspections(report):
    """Associate a render only when a single capture is indicated, with its basis visible."""
    rows = triage(report)
    clips = {c["path"]:c for c in report["clips"]}
    by_name = {r["path"]:r for r in rows}
    for row in rows:
        row["exports"] = []
    for link in report["provenance"]:
        candidates = link.get("candidates", [])
        dest = clips.get(link.get("derivative"))
        if len(candidates) != 1 or not dest or dest.get("variant") == "source":
            continue
        name = candidates[0]
        if name in by_name:
            by_name[name]["exports"].append(export_evidence(clips[name],dest,link))
    return rows


def _number(n, word):
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def _hash_count(exports):
    hashes = [e["sha256"] for e in exports]
    if hashes and all(h and re.fullmatch("[0-9a-f]{64}",h) for h in hashes):
        return f" · {len(set(hashes)):,} distinct by SHA-256"
    return ""


def _renders(rows):
    if not rows:
        return ""
    out = [f'<details><summary>{_number(len(rows),"associated export")}{_hash_count(rows)}</summary>',
           '<p>Matching length and audio cannot rule out a picture problem. Re-exporting the same '
           'capture may reproduce its defects.</p><ul>']
    for e in rows:
        notes = " · ".join([e["link"], e["video"], e["audio"]])
        issues = ("Export warning · " + " / ".join(e["issues"]) if e["issues"]
                  else "No separate scan warning on this export")
        out.append(f'<li><code class="location">{escape(e["path"])}</code>'
                   f'{escape(notes)}<br><b>{escape(issues)}</b></li>')
    return "".join(out) + "</ul></details>"


def _events(events):
    if not events:
        return ""
    out = [f'<details><summary>{_number(len(events),"event range")}</summary>',
           '<p>Frames start at zero. Times use the scan rate. The end time is just past the final marked frame.</p>']
    for e in events:
        out.append(f'<div class="dv-event" data-kind="{escape(e["kind"])}" data-start="{e["start"]}" '
                   f'data-end="{e["end"]}" data-in="{escape(e["start_time"])}" data-out="{escape(e["end_time"])}">'
                   f'<b>{escape(e["label"])}</b><span>{escape(e["span"])}</span>'
                   f'<small>{escape(e["detail"])}</small></div>')
    return "".join(out) + "</details>"


def _jump(index, text):
    return (f'<button type="button" class="go-item interactive" data-item="{index}">'
            f'{escape(text)} · Item {index+1} →</button>')


def _counterparts(matches, index):
    if not matches:
        return '<p>No alternative section was established by this scan.</p>'
    grouped = defaultdict(list)
    for match in matches:
        grouped[match["pair"]].append(match)
    out = []
    for pair,events in grouped.items():
        item = f"Item {index[pair]+1} · " if pair in index else ""
        out.append(f'<details><summary>{item}{_number(len(events),"section")} to compare</summary>'
                   f'<code class="location">{escape(events[0]["path"])}</code>')
        if pair in index:
            out.append(_jump(index[pair],"Review pair"))
        out.append('<p>Check these intervals in each original. A sample may show only part of the evidence.</p>')
        for e in events:
            out.append(f'<div class="dv-event"><b>{escape(e["status"])} · {escape(e["label"])}</b>'
                       f'<span>This file · {escape(e["affected"])}</span>'
                       f'<span>Other file · {escape(e["counterpart"])}</span>'
                       f'<small>{escape(e["reason"])}</small></div>')
        out.append('</details>')
    return "".join(out)


def _at_marker(sample, side, event):
    """Require the cue to match both positions, even when A/B were swapped."""
    if sample["kind"] not in ("DV picture marker","DV audio marker","DV repetition in A","DV repetition in B"):
        return False
    a,b = (sample["starts"][i]+sample["cue"] for i in (side,1-side))
    return any(x <= a < y and u <= b < v and a-x == b-u
               for (x,y),(u,v) in event.get("intervals",[]))


def comparison_hint(item, findings, playback=()):
    """Pair the instructions with a relevant opening excerpt in presentation order."""
    matches = [(side, e) for side,f in enumerate(item["files"])
               for e in findings.get(f["path"],{}).get("recovery",[]) if e["pair"] == item["pair"]]
    options = [(side,e) for side,e in matches if e["status"] == "Possible alternative"]
    if options:
        choice,side,e = next(((i,side,e) for i,sample in enumerate(playback)
                              for side,e in options if _at_marker(sample,side,e)),(None,*options[0]))
        a,b = "AB" if side == 0 else "BA"
        tip = ("Check these times in the originals. The preview is cued elsewhere."
               if playback and choice is None else "An unmarked section can still contain errors.")
        return (f"Check {b} for a clearer section of {a}.",
                f'{a} · {e["affected"]}. Compare {b} · {e["counterpart"]}. Keep both. {tip}',choice)
    if matches and all(e["status"]=="Both flagged" for _,e in matches):
        return ("Both captures have warnings here.",
                "Keep both and look for another capture of the marked section.",None)
    if matches:
        return "Check each original separately.", matches[0][1]["reason"] + " Keep both originals.",None


def inspection_panel(rows, items):
    if not rows:
        return ""
    index = {q["pair"]:i for i,q in enumerate(items) if q["pair"] is not None}
    by_path = defaultdict(list)
    for i,q in enumerate(items):
        for f in q["files"]:
            by_path[f["path"]].append(i)
    issues = [r for r in rows if r["priority"]!="Metadata"]
    exports = [e for r in issues for e in r["exports"]]
    heading = ("Originals to inspect · "+str(len(issues))) if issues else "Original recording metadata"
    count = _number(len(exports),"linked export")+_hash_count(exports) if exports else ""
    first = next((index[e["pair"]] for r in issues for e in r["recovery"]
                  if e["status"]=="Possible alternative" and e["pair"] in index),None)
    prompt = ""
    if first is not None:
        prompt = _jump(first,"Compare originals first")
    elif issues and by_path[issues[0]["path"]]:
        prompt = _jump(by_path[issues[0]["path"]][0],"Inspect first")
    out = ['<div class="inspect-wrap"><details id="originals">',
           f'<summary><strong>{heading}</strong> <span>{count}</span></summary>',
           '<p>Keep the originals and their sidecars. Priority tells you where to look first. '
           'Each recording may preserve a different section.</p>']
    if exports:
        warning_count = sum(bool(e["issues"]) for e in exports)
        note = (f'{_number(warning_count,"export")} with separate scan warnings.' if warning_count else
                'No linked export has a separate scan warning.')
        out.append(f'<p>{note} An export can still contain a defect from its original.</p>')
    if any(r["events"] for r in rows):
        out.append('<button type="button" class="interactive" id="events-csv">Download events CSV</button>'
                   '<small>Private file with full paths. One row per reported range.</small>')
    for row in rows:
        name,priority = row["path"],row["priority"]
        out.append(f'<details class="source-check" data-priority="{escape(priority)}">'
                   f'<summary><b>{escape(priority)}</b> {escape(row["title"])}'
                   f'<code class="location">{escape(name)}</code></summary>'
                   f'<p>{escape(row["summary"])} {escape(row["action"])}</p>')
        if by_path[name]:
            out.append('<div class="source-jumps">')
            for i in by_path[name]:
                label = "Inspect recording" if len(items[i]["files"])==1 else "Review pair"
                out.append(_jump(i,label))
            out.append('</div>')
        if priority!="Metadata":
            out.append(_counterparts(row["recovery"],index))
        out.extend([_events(row["events"]),_renders(row["exports"]),'</details>'])
    return "".join(out) + '</details>' + prompt + '</div>'
