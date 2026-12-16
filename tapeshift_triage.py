"""Read-only review priorities from saved evidence. Never choose a replacement capture."""
from bisect import bisect_left
from collections import defaultdict
from fractions import Fraction
from math import ceil

from tapeshift_groups import comparable

FLAGS = {"video_sta", "audio_errors", "dif_structure"}
LABELS = {
    "video_sta": "DV picture markers",
    "audio_errors": "Invalid DV audio blocks",
    "dif_structure": "Broken DV block layout",
    "ambiguous_aaux": "Unclear DV audio format",
    "timecode_break": "Tape timecode change",
    "cadence_break_frames": "Playback timing change",
    "audio_tail": "Early audio ending",
    "repeated_frames": "Repeated picture",
    "repeated_av_frames": "Repeated picture and embedded DV sound",
}


def _rate(clip):
    try:
        value = Fraction(clip.get("rate") or 0)
        return max(0,value)
    except (ValueError, ZeroDivisionError, TypeError):
        return 0


def _clock(frame, rate):
    if rate <= 0:
        return ""
    minutes, ms = divmod(round(frame * 1000 / rate), 60000)
    return f"{minutes//60:02}:{minutes%60:02}:{ms//1000:02}.{ms%1000:03}"


def _span(start, end, rate):
    # Human frame numbers are inclusive. The end clock is the boundary after the last frame.
    first, stop = _clock(start, rate), _clock(end, rate)
    label = f"Frame {start:,}" if end == start+1 else f"Frames {start:,}–{end-1:,}"
    if first:
        label += f" · {first}" + (f"–{stop}" if end > start+1 else "")
    return label


def _event(kind, start, end, rate, detail):
    return dict(kind=kind, label=LABELS[kind], count=end-start, start=start, end=end,
                start_time=_clock(start,rate), end_time=_clock(end,rate),
                span=_span(start,end,rate), detail=detail.strip())


def _merge(spans):
    """Union of half-open ranges. A frame can have several distinct errors."""
    out = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


def _count(spans):
    return sum(b-a for a,b in spans)


def _overlap(spans, start, end):
    # Merged intervals are sorted and disjoint, even in long damaged captures.
    i = bisect_left(spans, end, key=lambda span: span[0])
    return i > 0 and spans[i-1][1] > start


def _ranges(clip):
    dv, events = clip.get("dv") or {}, clip.get("events") or {}
    # The compact ranges survive the cap on individual DV event detail.
    ranges = {kind: list(spans) for kind,spans in dv.get("ranges",{}).items() if kind in LABELS}
    for event in dv.get("events",[]):
        kind = event.get("kind")
        if kind in FLAGS | {"timecode_break","ambiguous_aaux"} and kind not in dv.get("ranges",{}):
            ranges.setdefault(kind,[]).append([event["frame"],event["frame"]+1])
    for kind in ("repeated_frames","repeated_av_frames"):
        ranges[kind] = events.get(kind,[])
    ranges["cadence_break_frames"] = [(i,i+1) for i in events.get("cadence_break_frames",[])]
    return {k:_merge(v) for k,v in ranges.items() if v}


def _events(clip, ranges, rate):
    dv, events = clip.get("dv") or {}, clip.get("events") or {}
    details = defaultdict(list)
    for e in dv.get("events",[]):
        details[e.get("kind")].append(e)
    confirmed = {tuple(span) for span in ranges.get("repeated_av_frames",[])}
    for kind,spans in ranges.items():
        for start,end in spans:
            if kind == "repeated_frames" and (start,end) in confirmed:
                continue
            detail = ""
            hits = [e for e in details[kind] if start <= e["frame"] < end]
            if kind == "audio_errors" and len(hits) == end-start:
                if all("blocks" in e for e in hits):
                    blocks = sum(e["blocks"] for e in hits)
                    detail = f"{blocks:,} invalid embedded audio block{'s' if blocks!=1 else ''}."
                if all("invalid_samples_by_channel" in e for e in hits):
                    counts = [sum(channel) for channel in zip(*(e["invalid_samples_by_channel"] for e in hits))]
                    detail += " " + ", ".join(f"Channel {i+1} · {n:,} invalid values"
                                                for i,n in enumerate(counts) if n)
            elif kind == "video_sta" and len(hits) == end-start and all("sta" in e for e in hits):
                n = sum(sum(e["sta"].values()) for e in hits)
                detail = f"{n:,} flagged video block{'s' if n != 1 else ''}."
            elif kind == "repeated_frames":
                detail = "Matches the preceding decoded picture. Static footage can also repeat."
            elif kind == "repeated_av_frames":
                detail = events.get("repeated_av_basis","Adjacent pictures and embedded DV audio repeat.")
            elif kind == "timecode_break":
                detail = "A recording boundary or clock reset can cause this."
            yield _event(kind,start,end,rate,detail)


def _audio_tails(clip, rate):
    """Estimate early audio ends only from known stream clocks. Never infer a lost packet."""
    video = next((s for s in clip.get("streams",[]) if s.get("codec_type")=="video"), {})
    for i,track in enumerate(clip.get("audio",[]),1):
        try:
            sr, count = track["rate"], track["samples"]
            if not (sr > 0 and count > 0 and rate > 0):
                continue
            origin = Fraction(track["start"])-Fraction(video["start_time"])
        except (TypeError, KeyError, ValueError, ZeroDivisionError):
            continue
        end = clip["frames"]
        short = round((end/rate-origin)*sr)-count
        if short <= 1 or short >= end*sr/rate:
            continue
        # Allow one sample of rounding around fractional-rate frame boundaries.
        start = end-ceil((short-1)*rate/sr)
        detail = f"Track {i} appears to end {1000*short/sr:.2f} ms before the picture."
        yield _event("audio_tail",start,end,rate,detail)


def _description(clip, ranges, rate):
    dv = clip.get("dv") or {}
    length = clip.get("frames",0)
    flagged = _merge(span for k in FLAGS for span in ranges.get(k,[]))
    n = _count(flagged)
    combined = ranges.get("repeated_av_frames",[])
    repeated = combined or ranges.get("repeated_frames",[])
    if not (clip.get("issues") or n or combined or ranges.get("cadence_break_frames") or
            ranges.get("timecode_break") or ranges.get("ambiguous_aaux") or
            dv.get("status") in ("unsupported","incomplete","review")):
        return None
    aligned = dv.get("frames_checked") == length and length > 0
    notes = []
    if n:
        total = dv.get("frames_checked",0)
        if total and n <= total:
            share = "under 0.1%" if 1000*n < total else f"{100*n/total:.1f}%"
            notes.append(f"{n:,} of {total:,} DV frames flagged ({share}).")
        else:
            notes.append(f"{n:,} DV frame positions flagged.")
    repeated_here = 0
    if repeated:
        count = _count(repeated)
        if aligned:
            repeated_here = count + n - _count(_merge(repeated+flagged))
        duration = f" ({float(count/rate):.2f} s total)" if rate > 0 else ""
        what = "Picture and embedded DV sound" if combined else "Decoded pictures"
        notes.append(f"{what} repeat at {count:,} frame position{'s' if count!=1 else ''}{duration}.")
    channels = dv.get("invalid_samples_by_channel")
    if channels:
        for i,num in enumerate(channels,1):
            if num:
                notes.append(f"Channel {i} has {num:,} invalid embedded audio value{'s' if num!=1 else ''}.")
    priority = "Check"
    action = "Keep the original and check the recording at full resolution."
    if dv.get("status") in ("incomplete","unsupported") or (n and not aligned):
        title = "DV check incomplete" if not n or aligned else "Frame positions are uncertain"
        action = "Check the recording separately. Do not rely on exact frame alignment."
    elif n == 1 and flagged[0][0] == length-1:
        priority, title = "Localized", "Check the final frame"
        action = "Watch and listen through the ending. Keep the next segment if available."
    elif combined or repeated_here:
        priority = "High" if n else "Check"
        title = "Check repeated picture and embedded sound" if combined else "Check repeated pictures at DV markers"
        action = "Watch for pauses and listen for loops. Repetition alone does not establish damage."
    elif n:
        sound = "audio_errors" in ranges
        picture = "video_sta" in ranges or "dif_structure" in ranges
        if (picture and sound) or (rate and n >= rate):
            priority = "High"
        else:
            priority = "Localized" if picture else "Audio"
        if sound and picture:
            title = "Check picture and sound"
            action = "Watch for jumps and listen for clicks at the marked times."
        elif sound:
            title = "Listen for a possible audio glitch"
            action = "Listen to each channel separately. Embedded DV markers may not affect a separate AVI audio track."
        else:
            title = "Inspect marked picture frames"
            action = "Step through the marked frames. A decoder can hide visible errors."
    elif "ambiguous_aaux" in ranges:
        title = "Embedded sound could not be verified"
        action = "Compare the available audio tracks before relying on this recording."
    elif "cadence_break_frames" in ranges:
        title = "Check playback timing"
        action = "Look for skipped or uneven pictures near the timing changes."
    elif clip.get("issues") or dv.get("status") == "review":
        title = "Check the file warnings"
        notes.append("The scan reported a problem without locating a specific damaged frame.")
    else:
        priority, title = "Metadata", "Tape timecode changed"
        action = "Check recording boundaries. A timecode change alone does not indicate damage."
    reliable = (aligned and rate and dv.get("status") in ("checked","review")
                and "cadence_break_frames" not in ranges)
    if reliable:
        # Lead with a useful cue instead of asking viewers to search a long event list.
        focus = [r for r in repeated if _overlap(flagged,*r)] or combined or flagged
        if focus:
            start,_ = max(focus,key=lambda r:r[1]-r[0])
            notes.append(f"Look near {_clock(start,rate)} (frame {start:,}).")
    events = list(_events(clip,ranges,rate))
    if reliable and flagged and flagged[-1][1]==length:
        for tail in _audio_tails(clip,rate):
            events.append(tail)
            notes.append(tail["detail"])
    return dict(path=clip["path"], priority=priority, title=title, summary=" ".join(notes),
                action=action, flagged_frames=n, repeated_at_flags=repeated_here,
                events=sorted(events,key=lambda e:(e["start"],e["kind"])), recovery=[])


def _mapped(pair, side, peer, here, there):
    """Constrain frame advice to a decoded alignment or an equal, bracketed gap."""
    offset = there[0]-here[0]
    if there[1]-here[1] != offset:
        return False
    runs = sorted((r for r in pair.get("regions",[]) if r["kind"]=="decoded"),
                  key=lambda r:r[side][0])
    if pair["type"] == "multiple matching regions":
        return any(left[side][1] <= here[0] < here[1] <= right[side][0] and
                   left[peer][1]-left[side][1] == right[peer][0]-right[side][0] == offset
                   for left,right in zip(runs,runs[1:]))
    start = pair.get(side+"_start",0)
    return (start <= here[0] < here[1] <= start+pair.get("frames",0) and
            pair.get(peer+"_start",0)-start == offset and
            any(r[peer][0]-r[side][0] == offset for r in runs))


def _judgment(pair, event, clips, ranges, rates):
    side, peer, kind = event["affected"], event["inspect"], event["kind"]
    path, target = pair[side], pair[peer]
    uncertain = "Uncertain"
    if event.get("mapping") == "unequal gaps":
        return uncertain, "The gaps differ in length. Inspect both windows independently."
    if not rates[path] or rates[path] != rates[target] or "comparison_rate" in pair:
        return uncertain, "The frame rates do not establish a one-to-one mapping."
    for name in (path,target):
        clip = clips[name]
        dv = clip.get("dv") or {}
        if (dv.get("status") not in ("checked","review") or dv.get("frames_checked") != clip["frames"]
                or "cadence_break_frames" in ranges[name]):
            return uncertain, "DV coverage or playback timing is uncertain."
    here = event.get("affected_ranges") or [event.get("frames")]
    there = event.get("inspect_ranges") or [event.get("other_frames")]
    if len(here) != len(there) or not all(
            0 <= a[0] < a[1] <= clips[path]["frames"] and 0 <= b[0] < b[1] <= clips[target]["frames"]
            and _overlap(ranges[path].get(kind,[]), *a) and _mapped(pair,side,peer,a,b)
            for a,b in zip(here,there)):
        return uncertain, "No reliable decoded alignment was established at this position."
    peer_markers = {k for k,spans in ranges[target].items() if any(_overlap(spans,*span) for span in there)}
    if kind in peer_markers:
        return "Both flagged", "The same type of DV marker occurs in both ranges. Keep both originals."
    peer_counts = clips[target]["dv"].get("counts",{})
    if any(peer_counts.get(k,0) > _count(ranges[target].get(k,[])) for k in FLAGS):
        return uncertain, "The scan did not locate all of the other recording’s DV markers."
    if kind == "audio_errors" and peer_counts.get("no_aaux_source"):
        return uncertain, "The other recording lacks complete embedded audio checks."
    if peer_markers or event.get("peer_markers"):
        return uncertain, "Other warnings or repeats occur in the comparison window."
    if kind == "audio_errors" and pair.get("audio",{}).get("status") == "exact PCM" and not event.get("mapping"):
        return uncertain, "Decoded sound already matches in the aligned section."
    if kind == "video_sta" and all(any(r["kind"] == "decoded" and r[side][0] <= a and b <= r[side][1]
                                       for r in pair["regions"]) for a,b in here):
        return uncertain, "The decoded pictures already match here."
    return "Possible alternative", "No local marker found in the other capture. Compare both before relying on it."


def triage(report):
    """Sort original capture findings for inspection without mutating the scan or reading media."""
    clips = {c["path"]:c for c in report["clips"] if c.get("variant")=="source"}
    ranges = {name:_ranges(c) for name,c in clips.items()}
    rates = {name:_rate(c) for name,c in clips.items()}
    rows = {}
    for name,c in clips.items():
        row = _description(c,ranges[name],rates[name])
        if row:
            rows[name] = row
            tails = [(e["start"],e["end"]) for e in row["events"] if e["kind"]=="audio_tail"]
            if tails:
                ranges[name]["audio_tail"] = _merge(tails)
    for index,pair in enumerate(report.get("pairs",[])):
        a,b = pair["a"],pair["b"]
        if a == b or a not in clips or b not in clips or not comparable(clips[a],clips[b]):
            continue
        if pair["type"] == "byte-identical":
            for name,target in ((a,b),(b,a)):
                if name in rows:
                    rows[name]["recovery"].append(dict(pair=index,path=target,label="Same file bytes",
                        kind="bytes",affected="Entire file",counterpart="Entire file",status="Identical copy",
                        reason="These copies preserve the same data. Keep both originals and sidecars."))
            continue
        for e in pair.get("recovery_review",[]):
            if (e.get("affected"),e.get("inspect")) not in (("a","b"),("b","a")) or e.get("kind") not in FLAGS:
                continue
            name,target = pair[e["affected"]],pair[e["inspect"]]
            if name not in rows:
                continue
            here = e.get("affected_ranges") or [e["frames"]]
            there = e.get("inspect_ranges") or [e["other_frames"]]
            if report.get("media_changed",False) is not False:
                status,reason = "Uncertain", "Archive stability was not confirmed. Check both recordings again."
            else:
                status,reason = _judgment(pair,e,clips,ranges,rates)
            rows[name]["recovery"].append(dict(pair=index,path=target,kind=e["kind"],label=LABELS[e["kind"]],
                intervals=list(zip(here,there)),
                affected=", ".join(_span(x,y,rates[name]) for x,y in here),
                counterpart=", ".join(_span(x,y,rates[target]) for x,y in there),
                status=status,reason=reason))
    order = ["High","Localized","Audio","Check","Metadata"]
    for row in rows.values():
        row["recovery"].sort(key=lambda r:r["status"] != "Possible alternative")
    return sorted(rows.values(),key=lambda r:(order.index(r["priority"]),
                  "repeated_av_frames" not in ranges[r["path"]],-r["repeated_at_flags"],
                  -r["flagged_frames"],r["path"]))
