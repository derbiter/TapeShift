"""Convert saved verification paths without looking up files or touching scan evidence."""
from functools import cache
from pathlib import PurePosixPath, PureWindowsPath


def absolute_report(report):
    """Return a schema 4 view. Only copy containers whose path fields change."""
    base = report.get("root")
    if not base or report.get("schema") == 4:
        return report
    # A saved scan can be viewed on a different OS or with its drive disconnected.
    root = PurePosixPath(base)
    if not root.is_absolute():
        root = PureWindowsPath(base)
    if not root.is_absolute():
        raise ValueError("A saved report needs an absolute scan root")

    @cache
    def absolute(name):
        return str(root / name) if name is not None else None

    def paths(row, *fields, lists=()):
        result = row.copy()
        for key in fields:
            if key in row:
                result[key] = absolute(row[key])
        for key in lists:
            if key in row:
                result[key] = [absolute(p) for p in row[key]]
        return result

    def clip(row):
        out = paths(row, "path")
        if not row.get("manifest"):
            return out
        m = out["manifest"] = paths(row["manifest"], "source", "derivative", lists=("source_matches",))
        if "record" in m:
            # Portable names describe the original transcode. Only scanned paths
            # can identify copies after relocation. Leave the sidecar untouched.
            record = m["record"] = m["record"].copy()
            matches = m.get("source_matches", [m.get("source")] if m.get("status") == "verified" else [])
            source = matches[0] if len(matches) == 1 else None
            record["source"] = dict(record["source"], path=source)
            if source is None:
                record["source"]["path_note"] = "No unique source match in this scan."
            record["derivative"] = dict(record["derivative"], path=out["path"])
        if m.get("status") == "invalid":
            # The manifest reader mentions only the sidecar basename in some errors.
            sidecar = out["path"] + ".tapeshift.json"
            name = type(root)(sidecar).name
            detail = m.get("detail", "")
            if name in detail and sidecar not in detail:
                m["detail"] = detail.replace(name, sidecar, 1)
                out["issues"] = [s.replace(detail, m["detail"], 1) for s in row.get("issues", [])]
        return out

    def historical(row):
        item = paths(row, "current", lists=("matches",))
        old = row.get("previous")
        # Schema 3 did not store the prior scan's root in comparison rows.
        if old and not (PurePosixPath(old).is_absolute() or PureWindowsPath(old).is_absolute()):
            item.update(previous=None, previous_note="The earlier scan did not save an absolute path.")
        return item

    result = dict(report, schema=4)
    if "scope" in report:
        result["scope"] = paths(report["scope"], lists=("roots", "unknown_duration"))
    if "clips" in report:
        result["clips"] = [clip(c) for c in report["clips"]]
    for key, fields in (("pairs", ("a", "b")), ("audio_matches", ("a", "b")),
                        ("sidecars", ("path",)), ("candidates", ("candidate", "keeper"))):
        if key in report:
            result[key] = [paths(row, *fields) for row in report[key]]
    if "recommendations" in report:
        keepers = {c["candidate"]: c["keeper"] for c in report.get("candidates", [])}
        result["recommendations"] = recs = {}
        for name, text in report["recommendations"].items():
            keeper = keepers.get(name)
            if keeper:
                text = text.replace(keeper, absolute(keeper), 1)
            recs[absolute(name)] = text
    if "provenance" in report:
        result["provenance"] = []
        for row in report["provenance"]:
            item = paths(row, "source", "derivative",
                         lists=("candidates", "other_overlaps", "sidecars", "derivatives"))
            if "content_evidence" in row:
                item["content_evidence"] = [paths(e, "source") for e in row["content_evidence"]]
            result["provenance"].append(item)
    if "sony" in report:
        result["sony"] = dict(report["sony"], recordings=[
            dict(paths(r, "path", lists=("same_stem_indexes",)),
                 entry_hints=[paths(h, "index") for h in r["entry_hints"]])
            for r in report["sony"]["recordings"]])
    if "finder" in report:
        result["finder"] = dict(report["finder"], rows=[
            dict(paths(r, "path", "keeper"), peers=[paths(p, "path") for p in r["peers"]])
            for r in report["finder"]["rows"]])
    if "previews" in report:
        result["previews"] = [dict(p, views=[paths(v, "path") for v in p["views"]])
                              for p in report["previews"]]
    for key in ("inventory_changes", "prior_content_links"):
        if key in report:
            result[key] = [historical(r) for r in report[key]]
    return result
