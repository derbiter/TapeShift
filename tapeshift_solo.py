"""Single-capture listening excerpts for DV error markers. No second clock or alignment."""
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
import re
import subprocess
import wave

from tapeshift_av import FORMATS, _name, _video
from tapeshift_windows import _sample


def _markers(clip):
    dv = clip.get("dv") or {}
    ranges = dv.get("ranges", {}).get("audio_errors")
    if ranges:
        return ranges
    return [(e["frame"], e["frame"] + 1) for e in dv.get("events", [])
            if e.get("kind") == "audio_errors" and type(e.get("frame")) is int]


def is_solo(item, clips):
    if len(item["files"]) != 1 or item.get("pair") is not None:
        return False
    c = clips[item["files"][0]["path"]]
    return c.get("variant") == "source" and bool(_markers(c))


def solo_unavailable(item, clips):
    if not is_solo(item, clips):
        return "No single-capture DV audio marker is available."
    c = clips[item["files"][0]["path"]]
    dv = c["dv"]
    if (dv.get("status") not in ("checked", "review") or type(c.get("frames")) is not int
            or c["frames"] <= 0 or dv.get("frames_checked") != c["frames"]):
        return "DV and decoded frame counts could not be matched. Inspect the capture separately."
    video = _video(c)
    if c.get("events", {}).get("cadence_break_frames"):
        return "Picture timing jumps prevent locating this audio marker reliably."
    if not c.get("audio"):
        return "No exposed audio track was found. The marker is in the embedded DV data."
    t = c["audio"][0]
    if (t.get("codec") not in ("pcm_s16le", "pcm_s16be")
            or type(t.get("rate")) is not int or not 8000 <= t["rate"] <= 96000
            or type(t.get("channels")) is not int or t["channels"] not in (1, 2)
            or t.get("layout") not in (None, "", "unknown", "mono" if t["channels"] == 1 else "stereo")):
        return "Listening requires a mono or two-channel 16-bit PCM first track."
    if type(t.get("samples")) is not int or t["samples"] <= 0:
        return "No decoded samples were counted for the first track."
    try:
        if not 1 <= Fraction(c["rate"]) <= 120:
            return "The picture rate is unsupported."
        Fraction(video.get("start_time"))
        Fraction(t.get("start"))
    except (TypeError, ValueError, ZeroDivisionError, KeyError, OverflowError):
        return "The picture or sound clock is unknown. Listen in the original capture."
    return ""


def solo_plan(item, clips, context=2):
    if solo_unavailable(item, clips):
        return []
    if not 2 <= context <= 5:
        raise ValueError("Invalid audio preview context")
    c = clips[item["files"][0]["path"]]
    windows = _sample((0,), c["frames"], Fraction(c["rate"]), _markers(c), "DV audio marker", 0, context)
    # "End" normally points to the recovery boundary, one past the flagged frames.
    return [replace(w, cue=w.cue-1) if w.label == "End" and not any(a <= w.cue < b for a,b in w.marks)
            else w for w in windows]


def _decode(fd, fmt, t, first, end):
    """Read by ordinal and verify the native sample clock throughout this exact window."""
    rate = t["rate"]
    size = (end-first) * t["channels"] * 2
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-xerror", "-v", "info",
           "-threads", "1", "-filter_threads", "1", "-copyts", "-guess_layout_max", "0",
           "-protocol_whitelist", "file", "-f", fmt, "-i", f"/dev/fd/{fd}", "-map", "0:a:0",
           "-vn", "-sn", "-dn", "-af",
           f"asettb=1/{rate},atrim=start_sample={first}:end_sample={end},ashowinfo@solo",
           "-c:a", "pcm_s16le", "-f", "s16le", "-fs", str(size+1), "pipe:1"]
    p = subprocess.run(cmd, pass_fds=(fd,), capture_output=True, timeout=180, check=True)
    if len(p.stdout) != size:
        raise ValueError("Decoded audio sample count changed")
    pts = round(Fraction(t["start"])*rate) + first
    seen = 0
    for line in p.stderr.splitlines():
        if b"ashowinfo@solo" not in line:
            continue
        info = re.search(rb" pts:(-?\d+) .* channels:(\d+) .* rate:(\d+) nb_samples:(\d+)", line)
        if not info:
            raise ValueError("Audio timestamps could not be checked")
        clock, channels, sr, count = map(int, info.groups())
        if (clock, channels, sr) != (pts + seen, t["channels"], rate):
            raise ValueError("Audio timing or format changed in the selected window")
        seen += count
    if seen != end-first:
        raise ValueError("Audio coverage could not be confirmed")
    return p.stdout


def solo_movie(work, fds, clips, w):
    """Publish only the first native PCM track, never a synthesized A/B pair."""
    fd, = fds
    c, = clips
    start, = w.starts
    t = c["audio"][0]
    sr = t["rate"]
    offset = Fraction(_video(c)["start_time"]) - Fraction(t["start"])
    first = round((start/w.rate + offset)*sr)
    end = round(((start + w.frames)/w.rate + offset)*sr)
    if not (0 <= first < end <= t["samples"] and end-first <= 16*sr+1):
        raise ValueError("The audio track does not cover the requested listening window")
    data = _decode(fd, FORMATS[Path(c["path"]).suffix.lower()], t, first, end)
    path = work/"listen.wav"
    with path.open("xb") as out, wave.open(out, "wb") as wav:
        wav.setparams((t["channels"], 2, sr, 0, "NONE", "not compressed"))
        wav.writeframes(data)
    name = _name(path)
    notes = ["The exposed audio track may be separate from the flagged DV blocks."]
    if t["channels"] == 2 and t.get("layout") != "stereo":
        notes.append("Channel order preserved. Left and right assignments are unconfirmed.")
    return dict(solo=name, notes=notes, track=0, channels=t["channels"], sample_rate=sr,
                first_sample=first, samples=end-first), {name: path}
