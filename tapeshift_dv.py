"""Inspect encoded SD DV25 DIF blocks without re-encoding or writing media."""
from collections import Counter
from pathlib import Path
import subprocess

# Each 150-block DIF sequence has 6 metadata blocks, then 9 groups of
# 1 audio and 15 video blocks. Read the ID fields using strided byte slices.
SECTIONS = bytes([0, 1, 1, 2, 2, 2] + ([3] + [4] * 15) * 9)
NUMBERS = bytes([0, 0, 1, 0, 1, 2]) + b"".join(
    bytes([i]) + bytes(range(15 * i, 15 * i + 15)) for i in range(9))
SECTION = bytes(x >> 5 for x in range(256))
NIBBLE = bytes(x >> 4 for x in range(256))
AUDIO_ERRORS = {0: b"\x80\x00" * 36, 1: b"\x80\x80\x00" * 24}
EVENT_LIMIT = 100


def timecode(frame, ntsc):
    """First valid subcode time pack, expressed as a linear frame ordinal."""
    fps = 30 if ntsc else 25
    for pos in (110, 190, 126, 206, 86, 166):
        if frame[pos] != 0x13:
            continue
        raw = frame[pos+1:pos+5]
        digits = [v & mask for v,mask in zip(raw, (63,127,127,63))]
        if any((v & 15) > 9 for v in digits):
            continue
        f, s, m, h = [10*(v >> 4)+(v & 15) for v in digits]
        if f >= fps or s >= 60 or m >= 60 or h >= 24:
            continue
        minutes = 60*h + m
        drop = ntsc and bool(raw[0] & 64)
        if drop and m % 10 and not s and f < 2:
            continue
        skipped = 2*(minutes - minutes//10) if drop else 0
        return ((minutes*60+s)*fps + f - skipped, drop)
    return None


def _inspect(stream, sequences, result):
    size = sequences * 12000
    section_ids, block_ids = SECTIONS * sequences, NUMBERS * sequences
    seq_ids = bytes(i for i in range(sequences) for _ in range(150))
    audio = [i * 12000 + block * 80 for i in range(sequences) for block in range(6, 150, 16)]
    counts = result["counts"]
    events = result["events"]

    def event(kind, **details):
        counts[kind] += 1
        ranges = result["ranges"].setdefault(kind, [])
        if ranges and ranges[-1][1] == n:
            ranges[-1][1] = n+1
        else:
            ranges.append([n,n+1])
        if len(events) < EVENT_LIMIT:
            events.append(dict(frame=n, kind=kind, **details))
        elif not result["notes"]:
            result["notes"].append(f"DV event details limited to the first {EVENT_LIMIT} findings.")

    previous = None
    result["ranges"] = {}
    while frame := stream.read(size):
        n = result["frames_checked"]
        if len(frame) != size:
            raise ValueError(f"short DV frame {n} ({len(frame)} of {size} bytes)")
        result["frames_checked"] += 1
        if (frame[0::80].translate(SECTION) != section_ids or frame[1::80].translate(NIBBLE) != seq_ids
                or frame[2::80] != block_ids or any(x >> 7 != int(sequences == 12) for x in frame[3::12000])):
            event("dif_structure")
            previous = None
            # Payload positions cannot be trusted when the ID sequence is broken.
            continue
        tc = timecode(frame, sequences == 10)
        if tc is not None:
            counts["timecode_frames"] += 1
            if previous and (tc[0] != previous[0]+1 or tc[1] != previous[1]):
                event("timecode_break", previous=previous[0], current=tc[0])
        previous = tc
        # Only the high nibble of byte 3 in a video block is STA.
        codes = frame[3::80].translate(NIBBLE)
        flagged = Counter()
        for seq in range(0, len(codes), 150):
            for i in range(seq+7, seq+150, 16):
                group = codes[i:i+15]
                if group.count(0) != 15:
                    flagged.update(x for x in group if x)
        if flagged:
            counts["video_blocks"] += sum(flagged.values())
            event("video_sta", sta={f"{k:X}": v for k, v in sorted(flagged.items())})
        # AAUX Source pack specifies linear 16-bit or nonlinear 12-bit DV.
        modes = {frame[p+7] & 7 for p in audio if frame[p+3] == 0x50}
        if not modes:
            counts["no_aaux_source"] += 1
        elif modes not in ({0}, {1}):
            event("ambiguous_aaux")
        else:
            marker = AUDIO_ERRORS[modes.pop()]
            errors = sum(frame.startswith(marker, p+8) for p in audio)
            if errors:
                counts["audio_blocks"] += errors
                event("audio_errors", blocks=errors)
    if not result["frames_checked"]:
        raise ValueError("no complete DV frames")
    for key, reason in (("dif_structure", "invalid DIF layout"), ("video_sta", "nonzero video STA"),
                        ("audio_errors", "invalid embedded audio blocks"),
                        ("ambiguous_aaux", "inconsistent or unsupported AAUX quantization")):
        if counts[key]:
            result["issues"].append(f"DV: {counts[key]} frame(s) with {reason}")
    if counts["timecode_break"]:
        result["notes"].append("DV timecode discontinuity or reset. Check capture boundaries and edits.")
    if counts["no_aaux_source"]:
        result["notes"].append(f"DV: no AAUX source pack in {counts['no_aaux_source']} frame(s). "
                               "Embedded audio unchecked there. AVI may store audio separately.")


def analyze(path, video):
    """Return JSON-safe findings. Frame numbers are zero-based encoded DV ordinals."""
    path = Path(path)
    result = dict(status="not_applicable", frames_checked=0, counts=Counter(), issues=[], notes=[], events=[])
    if video.get("codec_name") != "dvvideo":
        return result
    sequences = {480: 10, 576: 12}.get(video.get("height"))
    if not sequences or video.get("width") != 720 or video.get("pix_fmt") not in ("yuv411p", "yuv420p"):
        result.update(status="unsupported", issues=["DV: only SD DV25 DIF analysis is supported"])
        return result
    try:
        if path.suffix.lower() == ".dv":
            with path.open("rb") as stream:
                _inspect(stream, sequences, result)
        else:
            # Stream copy unwraps AVI without allocating a second file or decoding pixels.
            cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                   "-i", str(path), "-map", "0:v:0", "-c:v", "copy", "-f", "rawvideo", "pipe:1"]
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as process:
                _inspect(process.stdout, sequences, result)
                if process.wait():
                    raise ValueError("FFmpeg could not extract the complete DV stream")
        result["status"] = "review" if result["issues"] else "checked"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result["status"] = "incomplete"
        result["issues"].append(f"DV check incomplete: {exc}")
    return result
