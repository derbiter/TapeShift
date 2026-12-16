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
import shlex
import subprocess

from tapeshift_version import VERSION
from tapeshift_groups import eligible, review_scope
from tapeshift_inspection import comparison_hint, inspections, inspection_panel
from tapeshift_solo import is_solo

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
    vf = (f"select='{selector}',scale=w='min(1024,576*dar)':h='min(576,1024/dar)':"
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
    """Rank DV evidence, localized changes, context and alternate-rate estimates."""
    def endpoints(start, end):
        if end - start == 1:
            yield start, ""
        elif end > start:
            yield start, f" · first of {end-start} frames"
            yield end-1, f" · last of {end-start} frames"

    def changes(pair, comparable):
        # A visual difference is a subset of a pixel-hash difference. Keep
        # separate short hash-only runs, without showing the same change twice.
        visual = pair.get("perceptual_mismatch_frames", [])
        hashes = pair.get("mismatch_frames", [])
        if not comparable or not hashes:
            for start, end in visual:
                yield start, end, True, False
            return
        i = 0
        for start, end in hashes:
            if i == len(visual) or visual[i][0] >= end:
                yield start, end, False, True
            while i < len(visual) and visual[i][0] < end:
                x, y = visual[i]
                yield x, y, True, (start, end) == (x, y)
                i += 1

    def markers(dv):
        # The detailed event list can be capped before a later DV marker.
        if dv.get("ranges"):
            for kind in ("video_sta", "dif_structure"):
                for start, end in dv["ranges"].get(kind, []):
                    yield kind, start, end
        else:
            for e in dv.get("events", []):
                if e["kind"] in ("video_sta", "dif_structure"):
                    yield e["kind"], e["frame"], e["frame"]+1

    marked = {}
    for name, clip in clips.items():
        dv = clip.get("dv") or {}
        if dv.get("frames_checked") == clip["frames"] and dv.get("status") != "incomplete":
            runs = nsmallest(limit, markers(dv), key=lambda r: (r[0] != "video_sta", r[2]-r[1]))
            if runs:
                marked[name] = runs
    peers = defaultdict(list)
    bracketed = set()
    for number, pair in enumerate(report["pairs"]):
        if not eligible(pair,clips):
            continue
        a, b = (clips[pair[s]] for s in "ab")
        if pair.get("type") == "multiple matching regions":
            # An edit invalidates a global offset. Only use the local mapping
            # from matching runs on both sides of an equal-length gap.
            for rank, event in enumerate(pair.get("recovery_review", [])):
                if (event.get("mapping") != "flanking offset" or event.get("peer_markers")
                        or event.get("kind") != "video_sta"):
                    continue
                name, peer = pair[event["affected"]], pair[event["inspect"]]
                for (start, end), (target, stop) in zip(event["affected_ranges"], event["inspect_ranges"]):
                    if end-start != stop-target:
                        continue
                    for frame, label in endpoints(start, end):
                        refs = [(name, frame), (peer, target+frame-start)]
                        bracketed.add(refs[0])
                        reason = "Possible recovery · DV video_sta · estimated from flanking runs"
                        yield (int(event.get("other_issues", False)), rank), reason + label, number, refs
            continue

        same_rate = "comparison_rate" not in pair
        if same_rate and marked:
            # Keep a list per flagged clip instead of rescanning all pairs
            # for every marker. A derivative cannot stand in for a DV capture.
            for here, other in (("a", "b"), ("b", "a")):
                clip, peer = clips[pair[here]], clips[pair[other]]
                if (pair[here] in marked and not peer["issues"]
                        and peer.get("dv", {}).get("status") not in ("incomplete", "review", "unsupported")
                        and Fraction(clip["rate"]) == Fraction(peer["rate"])):
                    peers[pair[here]].append((number, here, other))

        comparable = same_rate and pair.get("same_video_format", True)
        # Compression and deinterlacing alone can change every pixel hash.
        runs = nsmallest(limit, changes(pair, comparable), key=lambda r: (r[1]-r[0], not r[2]))
        if not runs:
            continue
        rate = Fraction(pair.get("comparison_rate") or a["rate"])
        steps = [int(Fraction(clip["rate"]) / rate) for clip in (a, b)]

        def views(frame):
            return [(pair[s], pair[s+"_start"] + frame * step) for s, step in zip("ab", steps)]

        # Find short runs anywhere in a recording, even after a long leading gap.
        # Give each comparable pair a turn before sampling another run.
        for rank, (start, end, visual, context) in enumerate(runs):
            reason = "Visual difference" if visual else "Pixel hash difference"
            reason += " · alternate-frame estimate" if "comparison_rate" in pair else " · estimated alignment"
            tier = 5 if not comparable else 2 if end-start <= 2 else 3
            for i, (frame, label) in enumerate(endpoints(start, end)):
                yield (tier, rank, i, end-start, not visual, number), reason + label, number, views(frame)
            if context and end-start == 2 and pair.get("exact_frames"):
                for frame, side in ((start-1, "before"), (end, "after")):
                    if 0 <= frame < pair["frames"]:
                        label = f"Context · matching pixel hashes {side} the two-frame difference"
                        yield (4, rank, number), label, number, views(frame)

    for name, runs in marked.items():
        for rank, (kind, start, end) in enumerate(runs):
            # Raw DV and decoded frame counters can diverge even with equal totals.
            for frame, label in endpoints(start, end):
                reason = f"DV {kind} · expected frame{label}"
                refs, number = [(name, frame)], None
                best = None
                for i, here, other in peers[name]:
                    pair = report["pairs"][i]
                    offset = frame - pair[here + "_start"]
                    if 0 <= offset < pair["frames"]:
                        score = (pair.get("same_video_format", True), pair.get("exact_frames", 0), pair["frames"])
                        if best is None or score > best:
                            best, number = score, i
                            refs[1:] = [(pair[other], pair[other + "_start"] + offset)]
                if number is not None:
                    reason += " · estimated counterpart"
                elif refs[0] in bracketed:
                    continue
                yield (int(number is None), rank, kind != "video_sta"), reason, number, refs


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


def _preview(preview, files=None):
    views = preview["views"]
    if files:
        order = [f["path"] for f in files]
        views = sorted(views, key=lambda v: order.index(v["path"]) if v["path"] in order else 2)
    reason = preview["reason"]
    if "video_sta" in reason or "dif_structure" in reason:
        reason = "Possible tape damage · expected frame"
    elif "Context" in reason:
        reason = "Matching frame nearby"
    elif "Pixel hash" in reason:
        reason = "Pixels differ · check the full recording"
    elif "Visual difference" in reason:
        reason = "Possible picture change · alignment is estimated"
    parts = ['<div class="sample"><div class="views">']
    for i,v in enumerate(views):
        path = _escape(v["path"])
        frame = int(v["frame"])
        image = (f'<img alt="{path} · frame {frame}" loading="lazy" data-review-path="{path}" '
                 f'data-review-frame="{frame}" src="data:image/jpeg;base64,{_escape(v["jpeg"])}">'
                 if v.get("jpeg") else '<div class="missing">Preview unavailable</div>')
        caption = f'<b>Frame {frame}</b> · {_time(v["seconds"])}'
        if not files:
            caption += '<br>' + path
        parts.append(f'<figure><div class="screen">{image}</div><figcaption>'
                     f'<strong>{"AB"[i]}</strong> {caption}</figcaption></figure>')
    parts.append(f'</div><div class="sample-note">{_escape(reason)}</div></div>')
    return "".join(parts)


def _stills(samples, files=None):
    text = []
    text.append('<div class="compare">')
    text.extend(_preview(sample,files) for sample in samples)
    text.append('<div class="tools interactive">')
    if len(samples)>1:
        text.append('<button class="back-frame" aria-label="Previous sample">‹</button>'
                    f'<span class="frame-count">1 / {len(samples)}</span>'
                    '<button class="next-frame" aria-label="Next sample">›</button>')
    text.append('<button class="highlight" aria-pressed="false">Highlight changes</button>'
                '<button class="enlarge" aria-pressed="false">Enlarge</button></div>'
                '<small class="explain" role="status"></small></div>')
    return "".join(text)


def _path(file, clip):
    tag = file["tag"]
    indicator = f'<span class="tag {tag}">Finder · {tag}</span>' if tag else ""
    when = f'<small>{_escape(file["cue"])}</small>' if file["cue"] else ""
    note = f'<small class="issue">{_escape(file["note"])}</small>' if file["note"] else ""
    length = " · " + _time(clip["duration"]) if clip.get("duration") else ""
    return (f'<div class="file"><div><b>{_escape(file["role"])}</b>{length}{indicator}'
            '<button type="button" class="copy interactive">Copy path</button></div>'
            f'<code class="location">{_escape(file["path"])}</code>{when}{note}</div>')


def _listening(entry, sample):
    folder, name = entry["folder"], sample["solo"]
    if not (re.fullmatch(r"(?:tapeshift-av|av-[a-zA-Z0-9_-]+)",folder) and
            re.fullmatch(r"[0-9a-f]{64}\.wav",name)):
        return '<p class="notice">Audio preview unavailable. Check the original.</p>'
    rate = sample["rate"]
    local = sample["cue"]/rate
    clock = _time((sample["starts"][0]+sample["cue"])/rate)
    info = " ".join(sample["notes"])
    return (f'<div class="listen"><b>Listen at {clock}</b> · {local:.2f} s into this excerpt'
            f'<audio controls preload="none" src="./{folder}/{name}"></audio>'
            '<small>First audio track. '
            f'{_escape(info)}</small></div>')


def _playback(entry):
    """Only local opaque references cross the boundary into the browser."""
    parts = []
    if entry.get("notice"):
        parts.append(f'<p class="notice">{_escape(entry["notice"])}</p>')
    if entry.get("samples") and "solo" in entry["samples"][0]:
        return "".join(parts + [_listening(entry,s) for s in entry["samples"]])
    for sample in entry.get("samples", []):
        data = _escape(json.dumps(dict(sample,folder=entry["folder"]),allow_nan=False,separators=(",",":")))
        parts.append(f'<template class="excerpt" data-info="{data}"></template>')
    if entry.get("samples"):
        parts.append('<div class="player-slot"></div>')
    return "".join(parts)


def _identical(report,clips):
    pairs = [p for p in report["pairs"] if p["type"] == "byte-identical" and eligible(p,clips)]
    if not pairs:
        return ""
    rows = []
    for p in pairs:
        a,b = (clips[p[k]] for k in "ab")
        digest = a.get("sha256")
        evidence = digest if digest and digest == b.get("sha256") else "Digest unavailable"
        rows.append((a["path"],b["path"],evidence))
    return (f'<details class="help"><summary>Byte-identical pairs · {len(rows)}</summary>'
            '<p>These file comparisons need no playback. Keep original captures, metadata and backups.</p>'
            + _table(["A · Full path","B · Full path","SHA-256"],rows) + '</details>')


def _coverage(items, pairs, motion):
    if not items:
        return ""
    entries = []
    paired = audio = omitted = shown = size = 0
    for i,item in enumerate(items):
        entry = motion.get(i,{})
        samples = entry.get("samples",[])
        missed = entry.get("omitted",0)
        omitted += missed
        size += entry.get("bytes",0)
        shown += len(samples)
        if samples:
            if "solo" in samples[0]:
                audio += 1
            else:
                paired += 1
        if samples and not missed and not entry.get("notice"):
            continue
        ident = item["pair"] is not None and pairs[item["pair"]]["type"]=="byte-identical"
        reason = (entry.get("notice") or ("Every byte matches. Playback is unnecessary." if ident else
                  "Only one recording was available." if len(item["files"])==1 else
                  "No synchronized playback saved."))
        n = f'{missed} omitted · ' if missed else ""
        entries.append(f'<li><button class="go-item interactive" data-item="{i}">Item {i+1}</button>'
                       f'<noscript>Item {i+1}</noscript><span>{n}{_escape(reason)}</span></li>')
    counts = [f'{shown} excerpt{"s" if shown!=1 else ""}']
    if paired:
        counts.append(f'{paired} paired')
    if audio:
        counts.append(f'{audio} audio only')
    if size:
        counts.append(f'{size/(1<<20):.1f} MiB')
    if omitted:
        counts.append(f'{omitted} omitted')
    notes = ('<p>Items without playback or with a limited selection</p><ul>'+"".join(entries)+'</ul>'
             if entries else '<p>All items have playback.</p>')
    return (f'<details id="availability"><summary>Playback · {" · ".join(counts)}</summary>'
            '<p>Excerpts are samples of the flagged intervals. Only known omissions are counted.</p>'
            + notes + '</details>')


def _question(item, index, previews, motion=None, pair=None, clips=None, report_path=None, findings=None):
    samples = item["samples"]
    number = item["pair"]
    flags = ' · Check Finder tag' if item['warning'] and 'Finder' not in item['label'] else ''
    link = (f'<a href="#pair-{int(number)}">See evidence</a>' if number is not None
            else '<a href="#audio">See audio matches</a>' if item["label"] == "Shared sound"
            else '<a href="#integrity">See file checks</a>')
    identity = [item["suggestion"], item["alternative"], item["group"], item["files"], number, item["kind"], item["reason"]]
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    playback = motion and motion.get("samples")
    title, reason = item["title"], item["reason"]
    solo = is_solo(item,clips)
    if solo and findings:
        row = findings.get(item["files"][0]["path"])
        if row:
            title,reason = row["title"]+".", (row["summary"]+" "+row["action"]).strip()
    elif pair and pair.get("recovery_review") and findings:
        title, reason, first = comparison_hint(item,findings,playback or ()) or (title,reason,None)
        if first:
            # Change only the presentation, never the scan, cache or saved decision key.
            playback = [playback[first], *playback[:first], *playback[first+1:]]
            motion = dict(motion,samples=playback)
    text = [f'<article class="question kind-{item["kind"]}" id="item-{index}" data-key="{key}" '
            f'data-alternative="{_escape(item["alternative"])}">',
            f'<header><strong class="category">{_escape(item["group"]+" · "+item["label"]+flags)}</strong>{link}</header>',
            f'<h2>{_escape(title)}</h2><p class="why">{_escape(reason)}</p>']
    if motion:
        text.append(_playback(motion))
    if not playback and not (motion and motion.get("notice")):
        if len(item["files"]) == 1:
            tip = "No listening excerpt saved. Check the first audio track." if solo else "Single recording. Inspect the original."
        elif pair and pair["type"] == "byte-identical":
            tip = "Every byte matches. Playback is unnecessary."
        elif not pair:
            tip = "The pictures could not be aligned. Compare the recordings separately."
        else:
            tip = "Stills only. No playback was saved." if samples else "No paired preview saved. Compare the files below."
        text.append(f'<p class="notice">{tip}</p>')
    retry = solo or (pair and pair["type"]!="byte-identical" and "comparison_rate" not in pair)
    if report_path and retry and (not playback or motion.get("omitted")):
        command = f"./tapeshift.sh review {shlex.quote(str(report_path.absolute()))} --av-previews --choose --item {index+1} --open"
        target = "this recording" if solo else "both clips"
        text.append('<details class="retry"><summary>Try creating playback on your Mac</summary>'
                    '<p>Connect the archive. From your TapeShift folder, run this command and choose '
                    f'the folder containing {target}. Only this item is requested. Uncertain timing or unreadable '
                    'files can still prevent playback.</p><code>'+_escape(command)+'</code></details>')
    if samples:
        if playback:
            exact = any(m.get("stills") for m in playback)
            opened = " open" if item["label"] == "Picture difference" and not exact else ""
            text.append(f'<details{opened}><summary>Inspect stills and highlight changes</summary>')
        text.append(_stills([previews[i] for i in samples],item["files"]))
        if playback:
            text.append('</details>')
    files = item["files"]
    if playback and pair and pair.get("recovery_review"):
        from tapeshift_guide import _time_at
        sample = playback[0]
        files = [dict(f, cue="Opening cue · "+_time_at(clips[f["path"]],start+sample["cue"]))
                 for start,f in zip(sample["starts"],files)]
    if playback and playback[0].get("kind") == "Sound block":
        sample = playback[0]
        marker = next((t["pcm"] for t in sample["tracks"] if t.get("pcm")), None)
        if marker:
            # A player cue is more precise than the scanner's one-second blocks.
            # Keep this display detail out of the stable decision identity.
            files = [dict(f, cue=f'First audio change in preview · {start/sample["rate"]+marker["first"]:.3f} s')
                     for start,f in zip(sample["starts"],files)]
    text.append('<div class="paths">' + "".join(_path(f,clips[f["path"]]) for f in files) + '</div>')
    if pair:
        if pair["type"] == "byte-identical":
            text.append('<p>SHA-256 · <code>'+_escape(clips[pair["a"]].get("sha256","Unavailable"))+'</code></p>')
        else:
            text.append('<details class="ranges"><summary>Full recordings and detected intervals</summary>'
                        '<p>Teal shows aligned runs, orange marks differences or warnings, gray is uncertain '
                        'and the blue outline shows sampled coverage. See evidence for exact ranges.</p>'
                        + _timeline(pair,clips,(motion or {}).get("samples",[]),item["files"]) + link + '</details>')
    text.append(f'<div class="decision"><strong>Suggestion</strong> <span class="suggestion">'
                f'{_escape(item["suggestion"])}</span></div></article>')
    return "".join(text)


def _exports(report):
    from tapeshift_guide import export_checks
    checks = export_checks(report,include_sources=False)
    if not checks:
        return ""
    rows = []
    for path,title,reason,*sources in checks:
        names = f'<code class="location">{_escape(path)}</code>'
        for source in sources:
            names += f'Possible original <code class="location">{_escape(source)}</code>'
        rows.append(f'<li><b>{_escape(title)}</b> · {_escape(reason)}{names}</li>')
    count = "1 warning" if len(rows)==1 else f"{len(rows)} warnings"
    return (f'<details class="help exports"><summary>Export checks · {count}</summary>'
            '<p>These links help you check how an export was made. Both the source and the export belong in the archive.</p>'
            '<ul>' + "".join(rows) + '</ul><a href="#provenance">See provenance</a></details>')


def _guide(report, items, saved, motion=None, report_path=None):
    total = len(items)
    copies = sum(it["kind"]=="copy" for it in items)
    keep = total - copies
    count = len(report["clips"])
    stat = f'{count} recording{"s" if count != 1 else ""}'
    if saved:
        stat += " · Saved scan"
    if report.get("demo") or report.get("sample"):
        stat += " · Synthetic example"
    title = "Review your recordings" if total else "Keep your recordings"
    out = ['<header class="brand" id="review"><div><span class="tape" aria-hidden="true"></span>TapeShift</div>',
           f'<span>{stat}</span><a href="#technical">Full report</a></header>']
    if report["skipped"] or report.get("media_changed",False) is not False:
        out.append('<section class="notice"><b>Scan incomplete. Keep everything.</b> '
                   '<a href="#skips">Check skipped files</a> and scan again before cleanup.</section>')
    if saved:
        note = ("Saved scan · Playback was generated from selected, hash-checked recordings. Reopening does not rescan."
                if motion and any(e["samples"] for e in motion.values())
                else "Showing saved evidence. Files have not been checked again.")
        out.append(f'<p class="saved">{note}</p>')
    if any(c["variant"] == "source" for c in report["clips"]):
        out.append('<p class="saved">Keep all original captures and their sidecar files, even when copies match.</p>')
    clips = {c["path"]:c for c in report["clips"]}
    copies_panel = _identical(report,clips)
    rows = inspections(report)
    findings = {r["path"]:r for r in rows}
    out.append(inspection_panel(rows,items))
    out.append(_exports(report))
    motion = motion or {}
    out.append(_coverage(items,report["pairs"],motion))
    playable = any(e.get("samples") and "solo" not in e["samples"][0] for e in motion.values())
    if not total:
        out.append(copies_panel)
        message = ("No supported recordings were found. Check the folders you selected." if not count else
                   "No duplicate exports to confirm. Keep all files. The scan may have missed matches.")
        return "".join(out) + f'<h1>{title if count else "Check the selected folders"}</h1><p>{message}</p>'
    previews = report.get("previews", [])
    counts = []
    if keep:
        counts.append(f'{keep} to check')
    if copies:
        counts.append(f'{copies} possible duplicate{"s" if copies != 1 else ""}')
    out.extend([f'<h1>{title}</h1><div class="work"><span>{" · ".join(counts)}</span>'
                '<strong id="progress" aria-live="polite"></strong></div>',
                f'<progress class="interactive" id="bar" value="0" max="{total}"></progress>',
                '<noscript>Read the suggestions below. Enable JavaScript to record decisions offline.</noscript>',
                '<div id="deck">'])
    if playable:
        out.append(_PLAYER)
    for i,it in enumerate(items):
        pair = report["pairs"][it["pair"]] if it["pair"] is not None else None
        out.append(_question(it,i,previews,motion.get(i),pair,clips,report_path,findings))
    out.append('</div><section id="finish" hidden tabindex="-1"><h2>Review complete</h2>'
               '<p id="results"></p><p id="followup"></p><button id="again">Review choices</button>'
               '<details><summary>View decisions and full paths</summary><ol id="checklist"></ol></details></section>')
    out.append('<div class="interactive" id="controls"><div class="votes"><strong id="advice"></strong>'
               '<button id="primary"></button><button id="secondary"></button>'
               '<button id="later">Decide later</button></div>'
               '<p id="hint">Your choice saves a note and advances to the next item. No files or Finder tags change.</p>'
               '<div class="pager"><button id="prev">‹ Back</button>'
               '<label for="jump" class="sr-only">Go to a review item</label>'
               '<select id="jump"></select><button id="next">Next ›</button>'
               '<button id="undo" disabled>Undo</button><button id="choices">Review choices</button></div>'
               '<div class="savebar"><button id="save">Save review</button>'
               '<button id="load">Load review</button>'
               '<input type="file" hidden id="file" accept=".json,application/json">'
               '<span id="status" role="status">Save a copy to continue later.</span></div></div>'
               '<p class="safety">Keep originals and sidecars. Check full-resolution footage and sound before cleanup.</p>')
    out.append(copies_panel)
    if playable:
        out.append('<details class="help"><summary>How playback works</summary>'
                   '<p>Each compressed movie keeps both pictures on one clock. Use the arrow keys to step, '
                   'Space to play, or drag the timeline. The first play includes the lead-in. '
                   'Frames start at zero. Times use the scan rate and may differ from camera timecode.</p>'
                   '<p>Orange marks the selected evidence within this excerpt. Other ranges may be omitted. '
                   'An audio block can differ by just one sample. The upper waveform is A and the lower is B, '
                   'both at the same scale. Stereo lanes show left then right. Blank sections lack samples. '
                   'Compression, deinterlacing, scaling and DV concealment can hide or introduce differences. '
                   'Confirm with each original channel and full-size picture before making decisions.</p></details>')
    return "".join(out)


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


_PLAYER = Path(__file__).with_name("player.html").read_text(encoding="utf-8")
_SCRIPT = "\n".join(Path(__file__).with_name(name).read_text(encoding="utf-8")
                    for name in ("player.js", "review-difference.js", "review.js"))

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


_STYLE += "".join(Path(__file__).with_name(name).read_text(encoding="utf-8")
                  for name in ("review.css", "review-difference.css", "review-inspection.css"))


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
            + ('<a href="#finder">Finder</a> · ' if "finder" in report else "")
            + '<a href="#integrity">Integrity</a> · '
            '<a href="#overlap">Overlaps</a>')


def _finder(section):
    parts = ['<div id="finder"><h2>Finder review</h2><p>'+_escape(section["note"])+'</p>',
             _detail("Tag and outcome totals",section["counts"]),
             '<label><input type="checkbox" id="warnings"> Show Finder warnings only</label>']
    for r in section["rows"]:
        cls = "entry warning" if r["outcome"]=="warning" else "entry"
        parts.append(_detail(f'{r["status"]} · {r["path"]} · {r["reason"]}',r,f'class="{cls}"'))
    return "".join(parts)+"</div>"


def _timeline(p,clips,samples=(),files=()):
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
        if p["type"] != "multiple matching regions":
            base = p.get(side+"_start",0)
            for start,end in p.get("mismatch_frames",[]) or p.get("perceptual_mismatch_frames",[]):
                bar(base+start,base+end,"damage")
            for t in p.get("audio",{}).get("tracks",[]):
                for x,y in t.get("mismatch_seconds_relative",[]):
                    bar(base+int(x*rate),min(n,base+round(y*rate)),"damage")
        else:
            for region in p.get("regions",[]):
                for t in p.get("audio",{}).get("tracks",[]):
                    if region[side][0] == p.get(side+"_start") and region["kind"] == "decoded":
                        for x,y in t.get("mismatch_seconds_relative",[]):
                            start,stop = region[side]
                            bar(start+int(x*rate),min(stop,start+round(y*rate)),"damage")
        dv = c.get("dv",{})
        if dv.get("frames_checked")==n and dv.get("status")!="incomplete":
            for kind,events in dv.get("ranges",{}).items():
                if kind!="timecode_break":
                    for start,end in events:
                        bar(start,end,"damage")
        if files:
            index = next(i for i,f in enumerate(files) if f["path"] == p[side])
            for sample in samples:
                start = sample["starts"][index]
                bar(start,start+sample["frames"],"sampled")
            for gap in p.get("uncovered",{}).get(side,[]):
                if gap[1] == n and gap[0] > 0:
                    rows.append(f'<small>{"AB"[index]} · Uncovered tail from frame {gap[0]:,}. '
                                f'Recording ends here at {_time(c["duration"])}.</small>')
        rows.append(f'<div class="timeline"><em>{_time(c["duration"])}</em>{_escape(c["path"])}'
                    f'<div class="strip">{"".join(tracks)}</div></div>')
    return "".join(rows)


def report_html(report, saved=False, motion=None, report_path=None):
    """Render escaped local HTML. Only prepared playback assets live beside the page."""
    from tapeshift_guide import questions
    from tapeshift_paths import absolute_report
    payload = {k:v for k,v in report.items() if k != "previews"}
    digest = hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    report = review_scope(absolute_report(report))
    clips, pairs, candidates = report["clips"], report["pairs"], report["candidates"]
    lookup = {c["path"]:c for c in clips}
    pair_count = sum(eligible(p,lookup) for p in pairs)
    items = questions(report) if "summary" in report else []
    signature = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width, initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
           "img-src data: file:; media-src file:; base-uri 'none'; form-action 'none'; "
           f"style-src 'unsafe-inline'; script-src 'sha256-{signature}'\">"
           f'<meta name="generator" content="TapeShift {VERSION}">'
           f'<meta name="tapeshift-report" content="{digest}">'
           f'<title>TapeShift · Recording review</title><style>{_STYLE}</style></head><body>',
           _guide(report,items,saved,motion,report_path) if "summary" in report else "",
           '<details id="technical"><summary>Full report and technical evidence</summary>',
           '<a class="return" href="#review">Back to review</a>' if "summary" in report else "",
           f'<code>{_escape(report.get("root", ""))}</code>',
           f'<p>{len(clips)} clips · {pair_count} same-type overlap findings · {len(candidates)} review candidates · '
           f'{report["potential_logical_bytes"]/1e9:.2f} GB in candidate files</p>',
           '<section>Keep originals and IDX sidecars. Review differences and independently verify backups '
           'before any cleanup. A scan can miss overlaps. Logical bytes do not guarantee reclaimed space. '
           'TapeShift did not write to the media.</section>']
    if "summary" in report:
        out.append(_summary(report))
    if "finder" in report:
        out.append(_finder(report["finder"]))
    if report["skipped"] or report.get("media_changed", False) is not False:
        out.append('<section id="skips">Incomplete coverage. Check skipped paths.</section>' + _detail("Skipped paths", report["skipped"]))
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
    used = {i for item in items for i in item["samples"]}
    other = [p for i,p in enumerate(report.get("previews",[])) if i not in used]
    if other:
        out.append('<h2>Frame review</h2><p>Selected differences only. Frame numbers start at zero. '
                   'Times are estimated from each file’s frame rate. Re-encoding can change pixels. '
                   'DV previews may show decoder concealment. Inspect originals at full resolution before judging damage.</p>')
        out.extend(_stills([p]) for p in other)
    out.append('<h2 id="recommendations">Review recommendations</h2>')
    if candidates:
        out.append(_table(["Candidate", "Retained file", "Evidence", "GB"],
                          [(p["candidate"], p["keeper"], p["evidence"], round(p["bytes"]/1e9, 3))
                           for p in candidates]))
    out.append(_table(["File", "Recommendation"], report["recommendations"].items()))
    out.append('<h2 id="overlap">Same-type overlap evidence</h2><p>Mismatch ranges start at the overlap origin '
               'and exclude the end frame. For 2× comparisons, each step advances two frames on the faster side. '
               'Teal marks matching runs, gray unverified intervals, orange estimated DV issue positions. '
               'Approximate matches require review. Expand for zero-based ranges.</p>')
    for i, p in enumerate(pairs):
        if not eligible(p,lookup):
            continue
        evidence = ("Sampled at alternate frames" if "comparison_rate" in p else
                    f'{p["exact_frames"]}/{p["frames"]} exact frames')
        status = "Verified overlap" if p["verified"] else "Review required"
        label = f'{p["type"]} · {p["a"]} ↔ {p["b"]} | {evidence} | {p["audio"]["status"]} | {status}'
        out.append(f'<details id="pair-{i}" class="entry"><summary>{_escape(label)}</summary>'
                   +_timeline(p,lookup)+"<pre>"+_escape(json.dumps(p,indent=2,ensure_ascii=False))+"</pre></details>")
    if report.get("audio_matches"):
        out.append(_detail("Independent audio matches",report["audio_matches"],'id="audio"'))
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
    out.append('<h2 id="provenance">Provenance and IDX</h2><p>Source-to-export links verify origin and length. They never count as duplicates.</p>')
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
    out.append("</details>")
    if "summary" in report:
        out.append("<script>"+_SCRIPT+"</script>")
    out.append("</body></html>")
    return "".join(out)
