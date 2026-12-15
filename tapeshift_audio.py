"""Local exact sample landmarks around a suspected alignment. Evidence only."""


def sample_offsets(x, y, track):
    """Compare short nonconstant PCM strings, without downmixing or resampling."""
    rate = x["rate"]
    width = x["channels"]*4
    length = min(2048, rate//10)
    span = track["samples"]-length
    if span < 0 or not length:
        return []
    radius = min(rate, 96000)
    results = []
    with x["pcm"].open("rb") as left, y["pcm"].open("rb") as right:
        for pos in sorted({span*i//8 for i in range(9)}):
            a = track["a_start_sample"]+pos
            predicted = track["b_start_sample"]+pos
            left.seek(a*width)
            needle = left.read(length*width)
            if len(needle) != length*width:
                raise OSError("Short PCM landmark read")
            if needle == needle[:width]*length:
                continue
            start = max(0,predicted-radius)
            right.seek(start*width)
            window = right.read((predicted-start+radius+length)*width)
            found = window.find(needle)
            if found < 0 or found%width or window.find(needle,found+1)>=0:
                continue
            b = start+found//width
            results.append(dict(a_sample=a,b_sample=b,samples=length,
                                offset_samples=b-a,delta_from_video=b-predicted))
    return results


def annotate(a,b,evidence,ensure_pcm):
    for x,y,t in zip(a.audio,b.audio,evidence["audio"]["tracks"]):
        if not t["mismatch_seconds_relative"]:
            continue
        ensure_pcm(a,x)
        ensure_pcm(b,y)
        hits = sample_offsets(x,y,t)
        t["landmarks"] = hits
        t["variable_offset_suspected"] = len({h["offset_samples"] for h in hits}) > 1
