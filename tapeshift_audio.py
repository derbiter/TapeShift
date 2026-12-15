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


def needs_review(x, y, track):
    # At fractional video rates the recorder can supply a few additional
    # samples. Do not round them away, even if the whole video span matches.
    if track["mismatch_seconds_relative"]:
        return True
    if x["sha256"] == y["sha256"]:
        return False
    tail = min(t["samples"]-track[k+"_start_sample"] for t,k in ((x,"a"),(y,"b")))
    return 0 < tail-track["samples"] <= x["rate"]//10


def check_interval(x, y, track, delta):
    """Verify an alternative sample alignment without changing the original test."""
    sa = track["a_start_sample"]+max(0,-delta)
    sb = track["b_start_sample"]+max(0,delta)
    length = min(x["samples"]-sa, y["samples"]-sb, track["samples"]+x["rate"]//10)
    if length <= 0:
        return None
    width = x["channels"]*4
    with x["pcm"].open("rb") as a, y["pcm"].open("rb") as b:
        a.seek(sa*width)
        b.seek(sb*width)
        for start in range(0,length,65536):
            size = min(65536,length-start)*width
            left,right = a.read(size),b.read(size)
            if len(left)!=size or len(right)!=size:
                raise OSError("Short PCM verification read")
            if left != right:
                return None
    return dict(a_samples=[sa,sa+length], b_samples=[sb,sb+length], delta_from_video=delta,
                full_a=sa==0 and length==x["samples"], full_b=sb==0 and length==y["samples"])


def annotate(a,b,evidence,ensure_pcm):
    for x,y,t in zip(a.audio,b.audio,evidence["audio"]["tracks"]):
        if not needs_review(x,y,t):
            continue
        # A bob phase can shift the video-derived sample window even when
        # the entire PCM track agrees. Reuse the full hash without claiming
        # that the original sample window matched or upgrading verification.
        if (x.get("sha256") and x["sha256"]==y.get("sha256")
                and x["samples"]==y["samples"]):
            t["whole_track_match"] = dict(samples=x["samples"],basis="decoded PCM SHA-256",
                                          delta_from_video=t["a_start_sample"]-t["b_start_sample"])
            continue
        ensure_pcm(a,x)
        ensure_pcm(b,y)
        delta = 0
        if t["mismatch_seconds_relative"]:
            hits = sample_offsets(x,y,t)
            t["landmarks"] = hits
            offsets = {h["delta_from_video"] for h in hits}
            t["variable_offset_suspected"] = len(offsets)>1
            if len(hits)<2 or len(offsets)!=1 or 0 in offsets:
                continue
            delta = offsets.pop()
        t["additional_exact_interval"] = check_interval(x,y,t,delta)
