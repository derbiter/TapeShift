"""Optional Finder review. Never used during matching, scoring or cache lookup."""
from collections import Counter
import ctypes
import errno
import os
import plistlib
import sys

TAGS = "com.apple.metadata:_kMDItemUserTags"
LEGACY = "com.apple.FinderInfo"


def attribute(path, key):
    if sys.platform != "darwin":
        raise OSError(errno.ENOTSUP, "Finder attributes unavailable")
    # Darwin's six-argument getxattr. XATTR_NOFOLLOW = 1. CPython's os
    # xattr API is Linux-only on some distributions.
    read = ctypes.CDLL(None, use_errno=True).getxattr
    read.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                     ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    read.restype = ctypes.c_ssize_t
    buf = ctypes.create_string_buffer(65536)
    n = read(os.fsencode(path), key.encode(), buf, len(buf), 0, 1)
    if n < 0:
        code = ctypes.get_errno()
        if code == errno.ENOATTR:
            return None
        raise OSError(code, os.strerror(code))
    return buf.raw[:n]


def parse(tags, legacy):
    values = []
    if tags is not None:
        items = plistlib.loads(tags)
        if not isinstance(items, list) or any(not isinstance(x, str) for x in items):
            raise ValueError("Invalid Finder tag list")
        for item in items:
            name, sep, color = item.rpartition("\n")
            if sep and color not in tuple("01234567"):
                raise ValueError("Invalid color identifier")
            values.append(dict(name=name if sep else item, color=int(color) if sep else None))
    if legacy is not None:
        if len(legacy) != 32:
            raise ValueError("Invalid FinderInfo")
        color = (legacy[9] >> 1) & 7
        if color:
            values.append(dict(name="FinderInfo", color=color))
    colors = {v["color"] for v in values}
    status = ("conflict" if {5,6} <= colors else "red" if 6 in colors else
              "yellow" if 5 in colors else "other" if values else "untagged")
    return dict(status=status, tags=values)


def read(path):
    try:
        return parse(attribute(path, TAGS), attribute(path, LEGACY))
    except OSError as exc:
        return dict(status="inaccessible", read_error=str(exc))
    except (ValueError, TypeError, OverflowError, IndexError, RecursionError, plistlib.InvalidFileException):
        return dict(status="malformed")


def validate(report, root):
    return assess(report, {c["path"]:read(root/c["path"]) for c in report["clips"]})


def assess(report, tags):
    """Review current or saved colors without opening any files."""
    from tapeshift_groups import comparable
    rows, counts = [], Counter()
    candidates = {r["candidate"]:r["keeper"] for r in report["candidates"]}
    kept = set(candidates.values())
    media = {c["path"]:c for c in report["clips"]}
    for name, tag in tags.items():
        color = tag["status"]
        issues = media[name]["issues"]
        outcome = "unresolved"
        reason = color
        peers = []
        if color in ("red", "yellow"):
            for i, pair in enumerate(report["pairs"]):
                if name not in (pair["a"], pair["b"]) or not pair["frames"]:
                    continue
                other = pair["b"] if name == pair["a"] else pair["a"]
                if comparable(media[other],media[name]):
                    peers.append(dict(path=other, pair=i, color=tags[other]["status"],
                                      issues=media[other]["issues"]))
        if color == "red":
            if name in candidates:
                outcome, reason = "agreement", "Independent review candidate"
            elif not issues and any(p["color"] == "yellow" and p["issues"] for p in peers):
                outcome, reason = "warning", "May be healthier than yellow counterpart"
            elif peers or name in kept:
                outcome, reason = "warning", "Retain. Potentially unique or unverified material"
            else:
                reason = "Retain. No verified coverage, potentially unique"
        elif color == "yellow":
            if issues:
                outcome, reason = "warning", "Integrity or provenance review required"
            elif name in candidates:
                outcome, reason = "warning", "Another retained copy covers this recording"
            elif name in kept:
                outcome, reason = "agreement", "Independently retained counterpart"
            else:
                reason = "No verified preference"
        elif color == "conflict":
            outcome = "warning"
        counts[color] += 1
        counts[outcome] += 1
        rows.append(dict(path=name, **tag, outcome=outcome, reason=reason,
                         keeper=candidates.get(name), peers=peers))
    rows.sort(key=lambda r:(r["outcome"] != "warning", r["status"] != "red", r["path"]))
    return dict(counts=counts, rows=rows, note="Warnings are possible disagreements. Tags are human hypotheses.")
