"""Translate completed scan evidence into review questions. Never rank keepers."""
from collections import defaultdict
from fractions import Fraction

from tapeshift_groups import eligible, review_scope


def export_checks(report, *, include_sources=True):
    """Informational provenance warnings never become A/B decisions."""
    clips = {c["path"]: c for c in report["clips"]}
    checks = []
    for row in report["provenance"]:
        if row.get("missing_expected_variants"):
            missing = ", ".join(row["missing_expected_variants"])
            checks.append((row["source"], "Unconfirmed exports", missing + ". Check other folders before exporting again."))
        name = row.get("derivative")
        if not name:
            continue
        sources = row.get("candidates", [])
        if row.get("status") in ("possible truncated derivative", "derivative longer than source"):
            delta = row.get("source_minus_output_seconds")
            reason = (f'{abs(delta):.2f} seconds {"shorter" if delta>0 else "longer"}.' if delta else
                      "The lengths differ.")
            checks.append((name, "Check the ending", reason + " Confirm any intentional trim.", *sources))
        if include_sources and len(sources) == 1 and clips[sources[0]]["issues"]:
            checks.append((name, "Check the original", "The possible original has warnings. Exports may share the damage.", sources[0]))
    return checks


def _picture(pair):
    """Count compared frames, never infer that a visual match proves identity."""
    if pair["type"] == "multiple matching regions":
        return "The recordings line up in places, then fall out of sync. Check each gap for footage you need."
    if "comparison_rate" in pair:
        return "These clips run at different frame rates. Only alternating frames were compared."
    ranges = pair.get("mismatch_frames", [])
    if ranges:
        start, end = ranges[0]
        n = sum(b-a for a,b in ranges)
        unit = "frame differs" if n == 1 else "frames differ"
        if len(ranges) == 1 and end == pair["frames"] and start:
            return f"The last {n:,} {unit} in the overlap. Compare the ending in both files."
        return f"{n:,} of {pair['frames']:,} compared frames differ. Check the first change, then the rest of the overlap."
    if pair["type"] == "partial overlap":
        return "Only part of these clips matches. Check the beginning and end of each one."
    if pair["type"] == "byte-identical":
        return "The files have identical bytes. Keep original recordings and their sidecars."
    return "A match covers some footage. Full picture and sound coverage is still uncertain."


def _sound(pair, clips):
    audio = pair.get("audio", {})
    if audio.get("status") == "PCM mismatch or incomplete":
        if any(t.get("whole_track_match") for t in audio.get("tracks", [])):
            return "The sound may be shifted against the picture. Check playback in sync."
        for i,t in enumerate(audio.get("tracks", [])):
            if t.get("mismatch_seconds_relative"):
                channels = t.get("differing_channels", [])
                where = " on " + ", ".join(f"channel {ch+1}" for ch in channels) if channels else ""
                track = f" on track {i+1}" if len(audio["tracks"])>1 else ""
                return f"Audio samples differ{track}{where}. Listen to A then B at the marked times. A small change may be hard to hear."
            if t.get("exact") is False and "comparison_rate" not in pair:
                tails = []
                for side in "ab":
                    clip = clips[pair[side]]
                    if i >= len(clip.get("audio", [])) or not clip.get("rate"):
                        continue
                    track = clip["audio"][i]
                    rate, sr = Fraction(clip["rate"]), track.get("rate")
                    if rate > 0 and sr and "samples" in track and side+"_start_sample" in t:
                        left = track["samples"] - t[side+"_start_sample"]
                        short = round(pair["frames"]*sr/rate) - left
                        if short > 1:
                            tails.append(f"{side.upper()} ends {1000*short/sr:.2f} ms early")
                if tails:
                    return "Audio in " + " and ".join(tails) + " relative to the aligned picture. Listen at the end of the overlap."
        return "Audio coverage is incomplete. Listen to the end of both recordings."
    if audio.get("status") not in ("exact PCM", "identical file bytes"):
        if all(clips[pair[side]].get("audio") == [] for side in "ab"):
            return "Neither file has a readable audio track. Check whether sound was expected."
        for side in "ab":
            if clips[pair[side]].get("audio") == []:
                return f"{side.upper()} has no readable audio track. Check whether sound was expected."
        return "The sound could not be fully compared. Listen to both recordings."
    return ""


def _issue(c):
    notes = " ".join(c["issues"]).lower()
    if "manifest" in notes:
        return "The transcode record could not be confirmed. Check this export against its original."
    if not c["frames"] or "incomplete" in notes:
        return "The scan could not fully read this clip. Check the drive and try again from a stable copy."
    if (c.get("dv") or {}).get("status") == "review":
        return "The tape recording has error markers. Inspect the picture and sound around the flagged frames."
    if "audio" in notes:
        return "The sound needs checking. Listen for dropouts and check the end against the picture."
    return "The decoder reported a problem. Check playback before relying on this file."


def _time_at(c, frame):
    rate = Fraction(c.get("rate") or 0)
    if rate <= 0:
        return f"Frame {frame:,}"
    m, ms = divmod(round(1000 * frame / rate), 60000)
    return f"Frame {frame:,} · {m//60:02}:{m%60:02}:{ms//1000:02}.{ms%1000:03}"


def _cue(pair, side, clip):
    for event in pair.get("recovery_review", []):
        affected = event["affected"] == side
        span = event.get("frames" if affected else "other_frames")
        if not span:
            span = event["affected_ranges" if affected else "inspect_ranges"][0]
        return _time_at(clip, span[0])
    if pair.get("type") == "multiple matching regions":
        intervals = pair.get("uncovered", {}).get(side)
        return _time_at(clip, intervals[0][0]) if intervals else ""
    ranges = pair.get("mismatch_frames") or pair.get("perceptual_mismatch_frames")
    if ranges:
        step = 1
        if pair.get("comparison_rate"):
            step = int(Fraction(clip["rate"]) / Fraction(pair["comparison_rate"]))
        return "First change · " + _time_at(clip, pair[side+"_start"] + ranges[0][0]*step)
    for t in pair.get("audio", {}).get("tracks", []):
        if t.get("mismatch_seconds_relative"):
            offset = t["mismatch_seconds_relative"][0][0]
            seconds = pair.get(side+"_seconds", [0])[0] + offset
            return f"First flagged audio block · {seconds:.2f} seconds"
    return ""


def questions(report):
    """One suggestion per actionable finding. Keep ordinary inventory in the appendix."""
    report = review_scope(report)
    clips = {c["path"]: c for c in report["clips"]}
    pairs = report["pairs"]
    tags = {r["path"]: r for r in report.get("finder", {}).get("rows", [])}
    flagged = {n for n,t in tags.items() if t["outcome"] == "warning" or
               (t["status"] == "red" and t["outcome"] != "agreement")}
    pair_index = {frozenset((p["a"],p["b"])): i for i,p in enumerate(pairs) if eligible(p,clips)}
    images = defaultdict(list)
    for i,s in enumerate(report.get("previews", [])):
        key = s["pair"] if s["pair"] is not None else s["views"][0]["path"]
        images[key].append(i)
    incomplete = bool(report["skipped"]) or report.get("media_changed", False) is not False
    cards, addressed, used_pairs = [], set(), set()
    duration_flags = {row["derivative"] for row in report["provenance"] if row.get("status") in
                      ("possible truncated derivative", "derivative longer than source")}

    def add(kind, label, title, reason, names, index=None, roles=None, suggestion=None):
        samples = images.get(index, []) if index is not None else images.get(names[0], [])
        if index is not None:
            used_pairs.add(index)
        addressed.update(names)
        risk = any(n in flagged for n in names)
        files = []
        for k,n in enumerate(names):
            c = clips[n]
            cue = ""
            if index is not None:
                p = pairs[index]
                cue = _cue(p, "a" if p["a"] == n else "b", c)
            if not cue and (c.get("dv") or {}).get("events"):
                cue = "Check near " + _time_at(c, c["dv"]["events"][0]["frame"])
            color = tags.get(n, {}).get("status")
            note = _issue(c) if c["issues"] else ""
            if note == reason:
                note = ""
            files.append(dict(path=n, role=roles[k] if roles else ("Clip " + "AB"[k] if len(names)==2 else "Recording"),
                              tag=color if color in ("red","yellow","conflict") else "", cue=cue,
                              note=note.strip()))
        # Presentation assets can be missing or added later. Keep the same
        # questions, order and decision IDs for the same comparison evidence.
        priority = (not risk, kind=="copy", kind!="damage")
        variant = clips[names[0]]["variant"]
        group = {"source": "Originals · protected", "interlaced": "Interlaced renders",
                 "deinterlaced": "Deinterlaced renders", "proxy": "Proxies"}.get(variant,"Other renders")
        keep = ("Keep this file" if len(names)==1 else
                "Keep both originals" if variant=="source" else "Keep both")
        cards.append(dict(kind=kind, group=group, label=label, title=title, reason=reason, files=files,
                          pair=index, samples=samples, priority=priority, warning=risk,
                          suggestion=suggestion or keep, alternative=keep if suggestion else "Flag for inspection"))

    covered = set()
    if not incomplete:
        for item in report["candidates"]:
            names = [item["candidate"],item["keeper"]]
            idx = pair_index.get(frozenset(names))
            a,b = (clips[n] for n in names)
            if idx is None or not pairs[idx]["verified"] or a["variant"] == "source":
                continue
            if flagged.intersection(names):
                add("compare", "Check Finder tags", "Keep both until you check the tags.",
                    "The scan found matching footage, but your tags suggest a different choice. Check which copy your edit uses.",
                    names, idx)
                continue
            if a["issues"] or b["issues"] or duration_flags.intersection(names):
                continue
            covered.add(names[0])
            exact = item["evidence"] == "byte-identical"
            title = "These files are identical." if exact else "Export B covers export A."
            reason = ("Every byte matches. Flag A for later review if B is the copy you use. Otherwise keep both."
                      if exact else "All checked frames and audio samples in A are in B. Check metadata and editing projects too.")
            add("copy", "Exact copy" if exact else "Covered export", title, reason, names, idx,
                ["A · Duplicate candidate" if exact else "A · Covered export", "B · Keep this copy"],
                "Flag A as a duplicate" if exact else "Flag A as covered")

    for i,p in enumerate(pairs):
        if i in used_pairs or not eligible(p,clips) or not p.get("recovery_review"):
            continue
        names = [p["a"],p["b"]]
        if all(clips[n]["variant"]=="source" for n in names):
            add("damage","Tape errors","Keep both original captures.",
                "One capture may preserve a section damaged in the other. Check both around the marked frames.",
                names,i)

    # Prefer a direct comparison with a short discrepancy over many incidental
    # pairings with the same damaged clip or derivative of another kind.
    choices = []
    for i,p in enumerate(pairs):
        a,b=p["a"],p["b"]
        if i in used_pairs or not eligible(p,clips) or a in covered or b in covered:
            continue
        if p["type"] == "byte-identical" or (p.get("verified") and p["type"] != "partial overlap"):
            if clips[a]["variant"] == "source":
                finding = ("Every byte matches." if p["type"] == "byte-identical" else
                           "The checked picture and sound match throughout the overlap.")
                add("compare","Matching captures","Both originals are protected.",
                    finding + " Keep the original captures and their sidecars together.",[a,b],i)
            elif duration_flags.intersection((a,b)):
                add("compare","Check the ending","Check these exports before relying on them.",
                    "The exports match within the overlap. See Export checks for a possible length problem.", [a,b],i)
            continue
        choices.append(((-p.get("exact_frames",0), -p["frames"]), i))
    for _,i in sorted(choices):
        p = pairs[i]
        names = [p["a"],p["b"]]
        if all(n in addressed for n in names) and not flagged.intersection(names):
            continue
        issue = next((clips[n] for n in names if clips[n]["issues"]),None)
        changed = p.get("mismatch_frames") or p.get("perceptual_mismatch_frames")
        sound = _sound(p,clips)
        reason = _picture(p) if changed or not sound or p["type"] == "multiple matching regions" else ""
        if changed and p.get("perceptual_mismatch_frames") == [] and p.get("same_video_format"):
            reason += " The pictures look similar in the scan. A pixel change alone doesn’t prove damage."
        if sound:
            if not reason and p.get("exact_frames") == p.get("frames") and p.get("frames"):
                reason = "The aligned pictures match."
            reason = (reason + " " + sound).strip()
        label = "Picture difference" if changed else "Check sound" if sound else "Shared footage"
        title = ("Check the gaps between matches." if p["type"] == "multiple matching regions" else
                 "Compare the marked frames." if changed else
                 "Check the audio tracks." if "no readable audio" in sound or "Neither file" in sound else
                 "Compare the sound in A and B." if sound else "Both clips may contain unique footage.")
        add("damage" if issue else "compare",label,title,reason,names,i)

    # Sound alone never establishes which pictures are covered. Leave silent
    # tracks and approximate audio hints in the detailed evidence.
    for link in report.get("audio_matches", []):
        names = [link["a"], link["b"]]
        if (frozenset(names) in pair_index or covered.intersection(names)
                or all(n in addressed for n in names)
                or clips[names[0]]["variant"] != clips[names[1]]["variant"]):
            continue
        if any(t["type"] == "same decoded PCM" and not t.get("silent", True) for t in link["tracks"]):
            add("compare", "Shared sound", "Keep both clips for now.",
                "An audio track matches, but the pictures haven’t been matched. Check both videos.", names)

    for name,c in clips.items():
        if name in addressed:
            continue
        if c["issues"]:
            add("damage","Playback check","Keep this recording.",_issue(c),[name])
        elif c["variant"] == "source" and c.get("events",{}).get("repeated_av_frames"):
            add("compare","Repeated footage","Check for a freeze.",
                "The same picture and embedded DV sound occur in successive frames. Listen for loops and check for intentional repetition.",[name])
        elif name in flagged:
            add("compare","Check Finder tag","Keep this recording.",
                "The tag and the scan don’t give a clear choice. Check the other copies before changing anything.",[name])

    return sorted(cards, key=lambda c:c["priority"])


def brief(report):
    """Short terminal handoff. Keep stdout available for the absolute output path."""
    if report["skipped"] or report.get("media_changed", False) is not False:
        return "Scan incomplete. Keep everything. Open the HTML report to check skipped files."
    if not report["clips"]:
        return "No recordings found. Check the selected folders."
    items = questions(report)
    from tapeshift_inspection import inspections
    flagged = [r for r in inspections(report) if r["priority"] != "Metadata"]
    count = len(export_checks(report,include_sources=False))
    checks = f" See Export checks for {count} warning{'s' if count != 1 else ''}." if count else ""
    if flagged:
        linked = sum(len(r["exports"]) for r in flagged)
        checks = (f" Open Originals to inspect for {len(flagged)} capture{'s' if len(flagged)!=1 else ''}"
                  f" and {linked} linked export{'s' if linked!=1 else ''}." + checks)
    if not items:
        return "Keep your recordings. No duplicate exports to confirm. A scan can miss matches." + checks
    return (f"{len(items)} suggestion{'s' if len(items) != 1 else ''}. Open the HTML report to record what to keep or "
            "flag for review. Choose Decide later if unsure. No files change." + checks)
