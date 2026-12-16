"""Derive human review context after content analysis. Never select a keeper here."""
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import re

SONY = re.compile(r"(\d{2})_(\d{4})_(\d{4}-\d\d-\d\d_\d{6})$")


def sony_name(path):
    m = SONY.fullmatch(path.stem)
    if not m:
        return None
    camera, clip, stamp = m.groups()
    try:
        when = datetime.strptime(stamp, "%Y-%m-%d_%H%M%S")
    except ValueError:
        when = None
    return dict(camera=camera,clip=clip,clock=when.isoformat() if when else None)


def index_hints(path):
    """Empirical INDXV200 patterns. Do not interpret unknown offsets as identifiers."""
    with path.open("rb") as stream:
        data = stream.read(65537)
    if (len(data) > 65536 or not data.startswith(b"INDXV200") or
            len(data) < 32 or len(data)%16 or not data[12:16].isdigit()
            or int(data[12:16]) != len(data)//16 - 1):
        return dict(format="unknown")
    rows = []
    for pos in range(16,len(data),16):
        block = data[pos:pos+16]
        stamp = None
        if block.startswith(b"DT"):
            try:
                stamp = datetime(2000+block[2],*block[3:8]).isoformat()
            except ValueError:
                pass
        rows.append(dict(clock_hint=stamp, integer_hint=int.from_bytes(block[-4:],"big")))
    return dict(format="INDXV200 (experimental)", entries=rows)


def sony(report):
    records = []
    indexes = [s for s in report["sidecars"] if "index" in s]
    for c in report["clips"]:
        path = Path(c["path"])
        if c["variant"]!="source" or path.suffix.lower() not in (".avi",".dv"):
            continue
        name = sony_name(path)
        hints = []
        for sidecar in indexes:
            idx_path = Path(sidecar["path"])
            same = path.stem.casefold() == idx_path.stem.casefold()
            for i, entry in enumerate(sidecar["index"].get("entries",[])):
                frames = c["frames"] > 0 and c["frames"] == entry["integer_hint"]
                date = bool(name and name["clock"] and name["clock"] == entry["clock_hint"])
                if frames or date:
                    hints.append(dict(index=sidecar["path"],ordinal=i,frame_count_agrees=frames,
                                      clock_agrees=date,same_stem=same))
        if name or hints:
            records.append(dict(path=c["path"],name=name,near_split_limit=4_000_000_000<=c["bytes"]<2**32,
                                same_stem_indexes=[s["path"] for s in indexes if
                                    Path(s["path"]).stem.casefold()==path.stem.casefold()],
                                entry_hints=hints))
    return dict(recordings=records,
                caution="Clock, clip number, file size and observed IDX patterns are hints only. "
                "A shared index or recording split is possible. Keep every segment, IDX and DAT.")


def links(prior, report):
    """Compare saved hashes only. Prior evidence cannot affect a live recommendation."""
    from tapeshift_groups import comparable

    def keys(c):
        if c.get("sha256"):
            yield "file", c["bytes"], c["sha256"]
        tracks = c.get("audio", [])
        if tracks and all(t.get("sha256") and t["samples"] for t in tracks):
            yield "PCM", tuple((t["rate"], t["channels"], t["layout"],
                                t["samples"], t["sha256"]) for t in tracks)

    index = defaultdict(list)
    for c in prior["clips"]:
        for key in keys(c):
            index[key].append(c)
    result = []
    for c in report["clips"]:
        for key in keys(c):
            for old in index[key]:
                name = old["path"]
                if old.get("variant") and c.get("variant"):
                    if not comparable(old,c):
                        continue
                elif key[0] != "file" or Path(name).suffix.lower()!=Path(c["path"]).suffix.lower():
                    # A minimal legacy inventory cannot establish render roles.
                    continue
                if prior["root"] != report["root"] or name != c["path"]:
                    result.append(dict(previous=name,current=c["path"],hash_type=key[0]))
    return result


def changes(prior, report):
    """Compare inventories only within a known scope. Never open paths from JSON."""
    same_scope = (sorted(prior.get("scope",{}).get("roots",[prior.get("root")])) ==
                  sorted(report["scope"]["roots"]))
    same_scope = same_scope and (prior.get("scope",{}).get("media_extensions") ==
                                 report["scope"].get("media_extensions"))
    now = {c["path"]:c["sha256"] for c in report["clips"]+report["sidecars"] if c.get("sha256")}
    complete = not report["skipped"] and len(now)==len(report["clips"])+len(report["sidecars"])
    rows = []
    for old in prior["clips"]+prior["sidecars"]:
        digest,path = old.get("sha256"),old["path"]
        if digest and now.get(path)==digest and prior["root"]==report["root"]:
            continue
        matches = [n for n,h in now.items() if h==digest]
        if matches:
            status = "same content at another path"
        elif not same_scope:
            status = "outside or absent from selected scope"
        elif not complete or not digest:
            status = "unresolved"
        elif path in now:
            status = "content changed at previous path"
        else:
            status = "missing at previous path in same scan scope"
        rows.append(dict(previous=path,status=status,matches=matches))
    return rows


def summary(report):
    clips = report["clips"]
    types = Counter(c["variant"] for c in clips)
    pairs = report["pairs"]
    missing = sum(len(r.get("missing_expected_variants",[])) for r in report["provenance"])
    return dict(recordings=len(clips), originals=types["source"], derivatives=len(clips)-types["source"],
                variants=types, media_bytes=sum(c["bytes"] for c in clips),
                sidecar_bytes=sum(c.get("bytes",0) for c in report["sidecars"]),
                seconds=sum(c["duration"] or 0 for c in clips),
                unresolved_duration=sum(c["duration"] is None for c in clips),
                decoded=sum(bool(c["frames"]) for c in clips), skipped=len(report["skipped"]),
                issues=sum(bool(c["issues"]) for c in clips),
                pairs=Counter(p["type"] for p in pairs),
                candidates=Counter(c["evidence"] for c in report["candidates"]),
                potential_logical_bytes=report["potential_logical_bytes"],
                unresolved_derivatives=sum(r["status"] in ("ambiguous","unresolved in scan scope",
                                             "filename-associated (not proven)","manifest unresolved")
                                           for r in report["provenance"]),
                possible_truncations=sum(r["status"]=="possible truncated derivative"
                                         for r in report["provenance"]),
                expected_variants_absent=missing if any(r.get("expected_variants") for r in report["provenance"]) else None,
                finder_warnings=report.get("finder",{}).get("counts",{}).get("warning",0),
                recordings_without_verified_coverage=len(clips)-len(report["candidates"]),
                recovery_pairs=sum(bool(p.get("recovery_review")) for p in pairs))


def recovery(pair, clips):
    """Use flanking exact runs for local mapping across a multi-offset pair.

    Different offsets bound a review window but cannot locate individual
    counterpart frames. Never extrapolate across an edit or a capture reset.
    """
    if pair["type"] != "multiple matching regions":
        return
    for side, peer in (("a","b"),("b","a")):
        here, other = clips[pair[side]], clips[pair[peer]]
        if any(c["variant"]!="source" or c["dv"].get("frames_checked")!=c["frames"]
               or c["dv"]["status"] not in ("checked","review") for c in (here,other)):
            continue
        regions = sorted((r for r in pair["regions"] if r["kind"]=="decoded"),
                         key=lambda r:r[side][0])
        for left,right in zip(regions,regions[1:]):
            start,end = left[side][1],right[side][0]
            target,stop = left[peer][1],right[peer][0]
            if start>=end or target>=stop:
                continue
            for kind,ranges in here["dv"]["ranges"].items():
                if kind not in ("video_sta","dif_structure","audio_errors"):
                    continue
                affected = [[max(a,start),min(b,end)] for a,b in ranges if a<end and start<b]
                if not affected:
                    continue
                common = end-start == stop-target
                if common:
                    inspect = [[a-start+target,b-start+target] for a,b in affected]
                else:
                    inspect = [[target,stop]]
                findings = {key:intervals for key,intervals in other["dv"]["ranges"].items()
                            if any(a<y and x<b for a,b in intervals for x,y in inspect)}
                pair["recovery_review"].append(dict(
                    affected=side, kind=kind, affected_ranges=affected, inspect=peer,
                    inspect_ranges=inspect, mapping="flanking offset" if common else "unequal gaps",
                    peer_markers=sorted(findings), other_issues=bool(other["issues"])))


def explain(report):
    lookup = {c["path"]:c for c in report["clips"]}
    comparisons = defaultdict(list)
    for i,p in enumerate(report["pairs"]):
        sides = [lookup[p[key]] for key in ("a","b")]
        for c in sides:
            comparisons[c["path"]].append(i)
        recovery(p,lookup)
        if p.get("recovery_review"):
            p["recovery_limit"] = ("Review aligned ranges only. A derivative cannot replace an original. "
                                   "Mismatched counters or missing frames can shift these estimates.")
        if not p["verified"] or p["type"] == "byte-identical":
            continue
        # Matching decoded signals cannot establish that DV metadata or
        # sample precision outside the comparison representation is preserved.
        integer_pcm = {"pcm_s16le","pcm_s16be","pcm_s24le","pcm_s24be","pcm_s32le","pcm_s32be"}
        if any(c["dv"].get("status") != "not_applicable" or
               any(t["codec"] not in integer_pcm for t in c["audio"]) for c in sides):
            p.update(verified=False,reason="Embedded DV information or audio precision unverified")
    for c in report["clips"]:
        c["comparisons"] = comparisons[c["path"]]
        c["review"] = ("Integrity review required" if c["issues"] else
                       "Preserve original" if c["variant"]=="source" else
                       "Preserve separate variant")
        if not c["comparisons"]:
            c["review"] += ". No match established, uniqueness unknown"
