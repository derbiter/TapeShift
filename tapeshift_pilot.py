"""Explicit, read-only scan scope and private storage preflight."""
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def select_roots(values):
    roots = []
    for raw in values:
        path = raw.expanduser().absolute()
        system_links = {Path("/var"), Path("/tmp")} if sys.platform == "darwin" else set()
        if any(p.is_symlink() and p not in system_links for p in (path, *path.parents)):
            raise ValueError(f"Choose a direct directory, not a symlink: {path}")
        path = path.resolve(strict=True)
        if not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
            raise ValueError(f"Unreadable archive directory: {path}")
        if not any(path.samefile(p) for p in roots):
            roots.append(path)
    return sorted(roots)


def minimal(roots):
    return [r for r in roots if not any(p in r.parents for p in roots)]


def outside(roots, output):
    path = output.expanduser().absolute()
    if path.is_symlink():
        raise ValueError("Audit directory cannot be a symlink")
    path = path.resolve()
    for parent in (path, *path.parents):
        if parent.exists() and any(parent.samefile(r) for r in roots):
            raise ValueError("Keep audit files outside every archive root")
    if any(path in r.parents for r in roots):
        raise ValueError("Keep archives outside audit workspaces")
    return path


def probe_budget(media):
    seconds = pcm = 0
    unknown = []
    for path in media:
        try:
            data = subprocess.run([
                "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-show_entries", "format=duration:stream=codec_type,duration,sample_rate,channels",
                "-of", "json", str(path)], timeout=30, capture_output=True, check=True)
            info = json.loads(data.stdout)
            duration = float(info["format"]["duration"])
            if not 0 < duration < float("inf"):
                raise ValueError("Unknown duration")
            tracks = [s for s in info["streams"] if s["codec_type"] == "audio"]
            pcm += sum(int(s["sample_rate"]) * int(s["channels"]) * 4 *
                       max(duration, float(s.get("duration", duration))) for s in tracks)
            seconds += duration
        except (ValueError, KeyError, TypeError, subprocess.SubprocessError):
            unknown.append(str(path))
            pcm += max(1 << 30, path.stat().st_size)
    return seconds, int(pcm), unknown


def preflight(roots, paths, output, extensions):
    media = [p for p in paths if p.suffix.lower() in extensions]
    if not media:
        raise ValueError("No supported recordings in selected directories")
    seconds, pcm, unknown = probe_budget(media)
    free = shutil.disk_usage(next(p for p in (output, *output.parents) if p.exists())).free
    required = int(1.25*pcm + seconds*32000) + (2 << 30)
    info = dict(roots=list(map(str, roots)), files=Counter(p.suffix.lower() for p in paths),
                bytes=sum(p.stat().st_size for p in paths), estimated_seconds=seconds,
                unknown_duration=unknown, estimated_pcm_bytes=pcm, required_free_bytes=required,
                available_bytes=free)
    print(json.dumps(info), file=sys.stderr, flush=True)
    if free < required:
        raise ValueError("Insufficient workspace space for estimated PCM, fingerprints and reserve")
    return info


def folder():
    if sys.platform != "darwin":
        raise ValueError("Folder picker requires macOS")
    return Path(subprocess.check_output(["osascript", "-e",
                'POSIX path of (choose folder with prompt "Choose a read-only scan root")'],
                text=True).rstrip("\n"))


def default_output():
    home = Path.home()
    base = (home/"Library/Application Support" if sys.platform == "darwin"
            else Path(os.getenv("XDG_DATA_HOME", home/".local/share")))
    return base/"TapeShift/reports/pilot"
