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
# DV25 samples per channel before the AAUX AF_SIZE increment, indexed by
# 48, 44.1 and 32 kHz (FFmpeg AVDVProfile, libavcodec/dv_profile.c).
MIN_SAMPLES = {10: (1580, 1452, 1053), 12: (1896, 1742, 1264)}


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


def _linear_audio(frame, packs, sequences):
    """Consistent two-channel 16-bit AAUX source data only."""
    formats = {(frame[p+6] & 31, (frame[p+7] >> 3) & 7, frame[p+4] & 63) for p in packs}
    if len(formats) == 1:
        kind, freq, extra = formats.pop()
        if kind == 0 and freq < 3:
            samples = MIN_SAMPLES[sequences][freq]+extra
            if samples <= sequences*9*18:
                return freq, samples


def _channel_counts(errors, sequences, samples):
    """DV25 audio shuffle in per-channel sample units, excluding tail padding."""
    half = sequences//2
    stride = 9*half
    totals = [0,0]
    for block in errors:
        seq, j = divmod(block,9)
        channel, row = divmod(seq,half)
        # Each sequence has three triplets spaced a third of a stride apart.
        # This is FFmpeg's dv_audio_shuffle525/625 with channel parity removed.
        first = (3*row-5*(j//3)) % (3*half) + (j%3)*3*half
        totals[channel] += min(36,(samples-first+stride-1)//stride)
    return totals


def _inspect(stream, sequences, result, picture_repeats=()):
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

    previous = previous_audio = None
    invalid_samples = [0,0]
    repeated = []
    result["ranges"] = {}
    while frame := stream.read(size):
        n = result["frames_checked"]
        if len(frame) != size:
            raise ValueError(f"short DV frame {n} ({len(frame)} of {size} bytes)")
        result["frames_checked"] += 1
        prior_audio, previous_audio = previous_audio, None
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
        packs = [p for p in audio if frame[p+3] == 0x50]
        modes = {frame[p+7] & 7 for p in packs}
        if not modes:
            counts["no_aaux_source"] += 1
        elif modes not in ({0}, {1}):
            event("ambiguous_aaux")
        else:
            mode = modes.pop()
            marker = AUDIO_ERRORS[mode]
            errors = [i for i,p in enumerate(audio) if frame.startswith(marker, p+8)]
            # Gather payloads only on either side of a repeated picture. No
            # extra read or hashing pass over the archive is necessary.
            compare = n+1 < len(picture_repeats) and picture_repeats[n+1]
            if not errors and not compare and prior_audio is None:
                continue
            fmt = _linear_audio(frame,packs,sequences) if mode == 0 else None
            if errors:
                counts["audio_blocks"] += len(errors)
                if fmt:
                    channels = _channel_counts(errors,sequences,fmt[1])
                    event("audio_errors", blocks=len(errors),invalid_samples_by_channel=channels)
                    if invalid_samples is not None:
                        invalid_samples = [a+b for a,b in zip(invalid_samples,channels)]
                else:
                    event("audio_errors", blocks=len(errors))
                    invalid_samples = None
            elif fmt:
                # The first 16 words per block are active even at 32 kHz.
                # Ignore silence and constant fills, including padded silence.
                if not any(frame[p+8:p+40] != frame[p+8:p+10]*16 for p in audio):
                    continue
                payload = (fmt,b"".join(frame[p+8:p+80] for p in audio))
                if payload == prior_audio:
                    if repeated and repeated[-1][1] == n:
                        repeated[-1][1] = n+1
                    else:
                        repeated.append([n,n+1])
                if compare:
                    previous_audio = payload
    if not result["frames_checked"]:
        raise ValueError("no complete DV frames")
    if repeated and len(picture_repeats) == result["frames_checked"]:
        result["repeated_av_frames"] = repeated
    if counts["audio_blocks"] and invalid_samples is not None:
        result["invalid_samples_by_channel"] = invalid_samples
        counts["invalid_audio_samples"] = sum(invalid_samples)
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


def analyze(path, video, picture_repeats=()):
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
                _inspect(stream, sequences, result, picture_repeats)
        else:
            # Stream copy unwraps AVI without allocating a second file or decoding pixels.
            cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                   "-i", str(path), "-map", "0:v:0", "-c:v", "copy", "-f", "rawvideo", "pipe:1"]
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as process:
                _inspect(process.stdout, sequences, result, picture_repeats)
                if process.wait():
                    raise ValueError("FFmpeg could not extract the complete DV stream")
        result["status"] = "review" if result["issues"] else "checked"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result.pop("repeated_av_frames", None)
        result["status"] = "incomplete"
        result["issues"].append(f"DV check incomplete: {exc}")
    return result
