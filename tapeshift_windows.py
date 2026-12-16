"""Plan short, zero-based playback ranges from completed comparison evidence."""
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, floor

from tapeshift_groups import comparable


@dataclass(frozen=True)
class Window:
    starts: tuple[int, ...]  # One per recording, in display order.
    frames: int
    rate: Fraction
    marks: tuple[tuple[int, int], ...]  # Half-open, relative to this excerpt.
    cue: int
    label: str
    kind: str
    total: int
    event: int


def _merge(ranges, length):
    result = []
    for start, stop in sorted(ranges):
        if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= length:
            raise ValueError("Invalid comparison interval")
        if result and start <= result[-1][1]:
            result[-1] = result[-1][0], max(stop, result[-1][1])
        else:
            result.append((start, stop))
    return result


def _sample(origin, length, rate, ranges, kind, event, context):
    """Merge only excerpts within this continuous alignment. Intervals are half open."""
    spans = _merge(ranges, length)
    if not spans:
        return
    margin = round(rate * context)
    total = sum(end-start for start,end in spans)
    selections = []
    for start,end in spans:
        if end-start <= 6*rate:
            points = [("Change",start,end)]
        else:
            points = [(label,t,t) for label,t in
                      (("Start",start),("Middle",(start+end)//2),("End",end))]
        for label,a,b in points:
            lo,hi = max(0,a-margin),min(length,b+margin)
            # At an edge borrow context from the available side.
            if hi-lo < 2*margin:
                lo = max(0,min(lo,length-2*margin))
                hi = min(length,lo+2*margin)
            if selections and lo < selections[-1][1] and hi-selections[-1][0] <= (6+2*context)*rate:
                selections[-1][1] = max(hi,selections[-1][1])
            else:
                selections.append([lo,hi,label,a])
    if len(selections) > 6:
        selections = [selections[round(i*(len(selections)-1)/5)] for i in range(6)]
    for lo,hi,label,center in selections:
        marks = tuple((max(x,lo)-lo,min(y,hi)-lo) for x,y in spans if x<hi and y>lo)
        yield Window(tuple(x+lo for x in origin),hi-lo,rate,marks,
                     min(center-lo,hi-lo-1),label,kind,total,event)


def _local_gaps(pair):
    """An offset is defensible inside a gap only if exact runs bracket both ends."""
    regions = sorted((r for r in pair["regions"] if r["kind"] == "decoded"), key=lambda r:r["a"])
    for left,right in zip(regions, regions[1:]):
        a, b = left["a"][1], left["b"][1]
        size = right["a"][0]-a
        if size <= 0 or size != right["b"][0]-b:
            continue
        if any(r["a"][1]-r["a"][0] != r["b"][1]-r["b"][0] for r in (left,right)):
            continue
        yield (left["a"][0], left["b"][0]), right["a"][1]-left["a"][0], a, a+size


def unavailable(item, report, clips):
    """Apply the same pairing and timing rules to new and reopened excerpts."""
    if len(item["files"]) != 2:
        return "Only one recording is under review."
    if item["pair"] is None:
        return "The pictures could not be aligned. Compare the recordings separately."
    pair = report["pairs"][item["pair"]]
    names = [f["path"] for f in item["files"]]
    if len(set(names)) != 2 or set(names) != {pair["a"],pair["b"]}:
        raise ValueError("Comparison paths disagree")
    a, b = (clips[pair[s]] for s in "ab")
    if not comparable(a,b):
        return "These recordings belong to different review groups."
    if pair["type"] == "byte-identical":
        return "Every byte matches. Playback is unnecessary."
    if any(c.get("events",{}).get("cadence_break_frames") for c in (a,b)):
        return "Frame timing jumps in this section. Check the recordings separately."
    if not pair.get("frames") or any(not c.get("rate") or not 1 <= Fraction(c["rate"]) <= 120 for c in (a,b)):
        return "No supported frame timing was recorded for this overlap."
    if Fraction(a["rate"]) != Fraction(b["rate"]) or "comparison_rate" in pair:
        return "These frame rates differ. A synchronized excerpt could hide frames."
    return ""


def plan(item, report, clips, context=2):
    """Return independent groups of playable windows. Never change a recommendation."""
    if unavailable(item, report, clips):
        return []
    pair = report["pairs"][item["pair"]]
    names = [f["path"] for f in item["files"]]
    a,b = (clips[pair[s]] for s in "ab")
    rate = Fraction(a["rate"])
    order = (0,1) if names[0] == pair["a"] else (1,0)
    starts = (pair["a_start"],pair["b_start"])
    length = pair["frames"]
    groups = []

    def add(origin, size, spans, kind):
        if (type(size) is not int or size <= 0 or
                any(type(x) is not int or x < 0 or x+size > c["frames"] for x,c in zip(origin,(a,b)))):
            raise ValueError("Comparison outside recording")
        windows = list(_sample(tuple(origin[i] for i in order),size,rate,spans,kind,len(groups),context))
        if windows and not any(windows[0].starts == g[0].starts and
                               windows[0].kind == g[0].kind for g in groups):
            groups.append(windows)

    multi = pair["type"] == "multiple matching regions"
    gaps = list(_local_gaps(pair)) if multi else []
    # Give correlated repeats a turn ahead of generic video markers. Never
    # project an offset across unequal gaps or an unsupported alignment.
    if a["variant"] == b["variant"] == "source":
        for side,clip in enumerate((a,b)):
            runs = clip.get("events",{}).get("repeated_av_frames",[])
            if not runs or (clip.get("dv") or {}).get("frames_checked") != clip["frames"]:
                continue
            kind = "DV repetition in " + "AB"[order.index(side)]
            if multi:
                for origin,size,lo,hi in gaps:
                    spans = [(x-origin[side],y-origin[side]) for x,y in runs
                             if lo <= x-origin[side]+origin[0] < y-origin[side]+origin[0] <= hi]
                    if spans:
                        add(origin,size,spans,kind)
                        break
            elif any(r["kind"]=="decoded" and r["b"][0]-r["a"][0] == starts[1]-starts[0]
                     for r in pair.get("regions", [])):
                spans = [(x-starts[side],y-starts[side]) for x,y in runs
                         if starts[side] <= x < y <= starts[side]+length]
                if spans:
                    add(starts,length,spans,kind)
    # Start with a possible complementary capture. A marker on both sides
    # makes a poor first example, but remains available in the evidence.
    events = sorted(pair.get("recovery_review", []),
                    key=lambda e:(bool(e.get("peer_markers")),e["kind"] != "video_sta"))
    for e in events:
        side = int(e["affected"] == "b")
        kind = "DV audio marker" if e["kind"] == "audio_errors" else "DV picture marker"
        if multi:
            if e.get("mapping") != "flanking offset":
                continue
            for origin,size,lo,hi in gaps:
                spans = [(x-origin[side],y-origin[side]) for x,y in e["affected_ranges"]
                         if lo <= x-origin[side]+origin[0] < y-origin[side]+origin[0] <= hi]
                if spans:
                    add(origin,size,spans,kind)
        else:
            x,y = e["frames"]
            add(starts,length,[(x-starts[side],y-starts[side])],kind)
        if len(groups) >= 3:
            break

    if not groups:
        changes = pair.get("mismatch_frames") or pair.get("perceptual_mismatch_frames") or []
        if not multi:
            add(starts,length,changes,"Picture")
        else:
            for origin,size,lo,hi in gaps:
                spans = [(x+starts[0]-origin[0],y+starts[0]-origin[0]) for x,y in changes
                         if lo <= x+starts[0] < y+starts[0] <= hi and
                         starts[1]-starts[0] == origin[1]-origin[0]]
                if spans:
                    add(origin,size,spans,"Picture")
                    break

    # Scan mismatches localize a block, not an individual bad sample.
    # Use every recorded track. A comparison block is not a precise dropout.
    tracks = pair.get("audio", {}).get("tracks", [])
    if tracks and not events:
        blocks = [(floor(Fraction(str(x))*rate),min(length,ceil(Fraction(str(y))*rate)))
                  for t in tracks for x,y in t.get("mismatch_seconds_relative", []) if x < length/rate]
        if multi:
            # A multi-offset scan compares PCM at one offset. Do not carry
            # that offset beyond the run which actually supports it.
            for r in pair["regions"]:
                if (r["a"][0],r["b"][0]) == starts and r["kind"] == "decoded":
                    size = min(length,r["a"][1]-starts[0],r["b"][1]-starts[1])
                    add(starts,size,[(x,min(y,size)) for x,y in blocks if x < size],"Sound block")
                    break
        else:
            add(starts,length,blocks,"Sound block")
    if not groups and not multi:
        # The common PCM samples can all agree even when one track stops
        # before the picture. Follow the scan's one-sample rounding allowance.
        tails = []
        for index,t in enumerate(tracks):
            if not t.get("samples") or t.get("exact", True):
                continue
            audio = [c.get("audio", []) for c in (a,b)]
            if not all(index < len(streams) for streams in audio):
                continue
            sr = audio[0][index].get("rate")
            if (sr and sr == audio[1][index].get("rate")
                    and t["samples"] < round(length*sr/rate)-1):
                tails.append((floor(t["samples"]*rate/sr),length))
        if tails:
            add(starts,length,tails,"Sound tail")
    if not groups and not multi and pair.get("exact_frames") == length:
        # No detected picture difference to illustrate. Show only verified
        # overlap boundaries, never padded/repeated frames beyond an endpoint.
        width = min(length,2*round(context*rate))
        order_starts = tuple(starts[i] for i in order)
        result = [Window(order_starts,width,rate,(),0,"Overlap start","Shared footage",0,0)]
        if length > width:
            origin = tuple(start+length-width for start in order_starts)
            result.append(Window(origin,width,rate,(),width-1,"Overlap end","Shared footage",0,0))
        return result
    return [w for group in groups for w in group][:6]
