"""Shared boundaries for live scans and historical review pages."""
from pathlib import PurePath


def group(clip):
    """Separate capture families, render purposes, containers and encoding profiles."""
    variant = clip["variant"]
    ext = PurePath(clip["path"]).suffix.lower()
    if variant == "source":
        return variant, "dv" if ext in (".avi", ".dv") else ext
    video = next((s for s in clip.get("streams", []) if s.get("codec_type") == "video"), {})
    return variant, ext, video.get("codec_name"), video.get("profile")


def comparable(a, b):
    return group(a) == group(b)


def eligible(pair, clips):
    return comparable(clips[pair["a"]], clips[pair["b"]])


def preview_allowed(preview, pairs, clips):
    """Reject legacy cross-role images and previews bound to another pair."""
    i = preview["pair"]
    names = [v["path"] for v in preview["views"]]
    if i is None:
        return len(names) == 1 and names[0] in clips
    return (isinstance(i, int) and 0 <= i < len(pairs) and len(names) == 2
            and set(names) == {pairs[i]["a"], pairs[i]["b"]} and eligible(pairs[i], clips))


def review_scope(report):
    """Filter historical evidence for display. Never renumber pairs or mutate the saved scan."""
    from tapeshift_review import summary
    from tapeshift_finder import assess

    clips = {c["path"]:c for c in report["clips"]}
    pairs = report["pairs"]
    valid = {i for i,p in enumerate(pairs) if eligible(p, clips)}
    keep = [c for c in report["candidates"] if clips[c["candidate"]]["variant"] != "source"
            and comparable(clips[c["candidate"]], clips[c["keeper"]])]
    view = dict(report, previews=[p for p in report.get("previews", []) if preview_allowed(p,pairs,clips)],
                audio_matches=[p for p in report.get("audio_matches", []) if eligible(p,clips)])
    if "prior_content_links" in report:
        # Old link rows retain paths but no profile information about the earlier file.
        view["prior_content_links"] = [
            r for r in report["prior_content_links"] if not r.get("previous") or
            PurePath(r["previous"]).suffix.lower() == PurePath(r["current"]).suffix.lower()]
    if len(valid) == len(pairs) and len(keep) == len(report["candidates"]):
        return view
    # Preserve old report IDs for links and playback. Hide cross-type results
    # from counts and roles, including outdated Finder outcomes and savings.
    view.update(candidates=keep, potential_logical_bytes=sum(c["bytes"] for c in keep))
    view["clips"] = [dict(c,comparisons=[i for i in c["comparisons"] if i in valid])
                     if "comparisons" in c else c for c in clips.values()]
    affected = {n for c in report["candidates"] if c not in keep for n in (c["candidate"], c["keeper"])}
    view["recommendations"] = {
        name: ("Keep original capture" if clips[name]["variant"]=="source" else
               "Keep until reviewed" if name in affected else note)
        for name,note in report["recommendations"].items()}
    if "finder" in report:
        tags = {r["path"]:{k:r[k] for k in ("status","tags","read_error") if k in r}
                for r in report["finder"]["rows"]}
        if tags.keys() == clips.keys():
            view["finder"] = assess(view,tags)
    if "summary" in report:
        view["summary"] = summary(dict(view,pairs=[pairs[i] for i in sorted(valid)]))
    return view
