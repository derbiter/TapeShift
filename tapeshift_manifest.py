"""Versioned local records for TapeShift transcodes, one per completed MOV."""
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

SCHEMA = "tapeshift.transcode/1"
MAX_BYTES = 65536


def sidecar(dst):
    return dst.with_name(dst.name + ".tapeshift.json")


@lru_cache(maxsize=1)
def ffmpeg_version():
    p = subprocess.run(["ffmpeg", "-version"], check=True, capture_output=True,
                       stdin=subprocess.DEVNULL, text=True, timeout=15)
    return p.stdout.partition("\n")[0].strip()


def media(path, file, video, meta, sha):
    # Record only selected stream facts, without FFprobe's absolute input path or tags.
    return dict(path=path, bytes=file.stat().st_size, sha256=sha,
                frames=int(video["nb_frames"]) if str(video.get("nb_frames")).isdigit() else None,
                frame_rate=video.get("avg_frame_rate"),
                duration=video.get("duration") or meta.get("format", {}).get("duration"),
                codec=video.get("codec_name"), pixel_format=video.get("pix_fmt"),
                width=video.get("width"), height=video.get("height"),
                audio_streams=sum(s["codec_type"] == "audio" for s in meta["streams"]))


def make_record(source, derivative, settings, frame_check, duration_check):
    return dict(schema=SCHEMA, created_utc=datetime.now(timezone.utc).isoformat(),
                ffmpeg=ffmpeg_version(), source=source, derivative=derivative, settings=settings,
                checks=dict(output_frames_positive="passed", audio_stream_count="passed",
                            frame_count="passed" if frame_check else "skipped",
                            duration="passed" if duration_check else "skipped"))


def stage(dst, record):
    with tempfile.NamedTemporaryFile("w", dir=dst.parent, prefix=".tapeshift-",
                                     suffix=".json.tmp", delete=False, encoding="utf-8") as f:
        json.dump(record, f, indent=2, allow_nan=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    return Path(f.name)


def read(dst):
    """Read only a neighboring ordinary file. Never open a path supplied by JSON."""
    path = sidecar(dst)
    if dst.parent.is_symlink():
        raise ValueError("symlinked output directory")
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
        raise ValueError(f"unsafe or oversized manifest: {path.name}")
    with path.open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("manifest too large")
    try:
        data = json.loads(raw)
        if data["schema"] != SCHEMA:
            raise ValueError("unsupported manifest version")
        src, out = data["source"], data["derivative"]
        suffix = Path(src["path"]).suffix
        if (src["path"] != dst.stem + suffix or suffix.lower() not in (".dv", ".avi") or
                out["path"] != f"{dst.parent.name}/{dst.name}"):
            raise ValueError("recorded paths do not match output layout")
        for file in (src, out):
            if (type(file["bytes"]) is not int or file["bytes"] <= 0 or
                    not re.fullmatch(r"[a-f0-9]{64}", file["sha256"])):
                raise ValueError("invalid media size or hash")
        if (not isinstance(data["ffmpeg"], str) or not isinstance(data["created_utc"], str)
                or not isinstance(data["settings"], dict) or not isinstance(data["checks"], dict)):
            raise ValueError("invalid transcode metadata")
        # Reject non-finite numbers and structures too deep to safely embed in reports.
        json.dumps(data, allow_nan=False)
        return data
    except (TypeError, KeyError, RecursionError, ValueError) as exc:
        raise ValueError(f"invalid manifest {path.name}: {exc}") from exc


def target_stamp(dst, src):
    """Only replace an earlier TapeShift record for this exact association."""
    record = read(dst)
    if record is None:
        return None
    if record["source"]["path"] != src.name:
        raise ValueError(f"manifest belongs to a different source: {sidecar(dst)}")
    st = sidecar(dst).lstat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def verify_records(root, clips):
    """Cross-check records against already scanned files, including on cache hits."""
    scanned = {c.path: c for c in clips}
    result = []
    for dst, clip in scanned.items():
        if dst.suffix.lower() != ".mov":
            continue
        row = {"derivative": str(dst.relative_to(root))}
        result.append(row)
        try:
            data = read(dst)
        except (OSError, ValueError) as exc:
            row.update(status="invalid", detail=str(exc))
            continue
        if data is None:
            row.update(status="missing", detail="No TapeShift transcode record found.")
            continue
        row["record"] = data
        src = dst.parent.parent / data["source"]["path"]
        original = scanned.get(src)
        if original:
            row["source"] = str(src.relative_to(root))
        missing, changed = [], []
        for role, media_clip in (("source", original), ("derivative", clip)):
            entry = data[role]
            if not media_clip or not media_clip.sha:
                missing.append(role)
            elif (entry["sha256"], entry["bytes"]) != (media_clip.sha, media_clip.size):
                changed.append(role)
        if changed:
            row.update(status="mismatch", detail="Recorded bytes differ for " + ", ".join(changed))
        elif missing:
            row.update(status="unresolved", detail="Missing scan hash for " + ", ".join(missing))
        else:
            row.update(status="verified", detail="Both file sizes and SHA-256 digests match the record.")
    return result
