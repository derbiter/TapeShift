# TapeShift Verify (experimental)

Run after ingest of a Sony HVR-MRC1 CompactFlash recording, or on an existing
transcoded archive. Verification is independent of the transcoder. It does not create media derivatives, tag files, rename,
move, trim, delete or overwrite archive files.

## Quick start (macOS)

Install Python 3.10 or newer and FFmpeg (including ffprobe; FFmpeg 6+
recommended). For Homebrew: `brew install python ffmpeg`.

Run from the TapeShift repository:

```bash
./tapeshift.sh verify "/Volumes/Archive/Tape 01" --output "$HOME/Desktop/Tape01-audit"
open "$HOME/Desktop/Tape01-audit/report.html"
```

Alternatively run `python3 tapeshift_verify.py ROOT --output NEW_DIRECTORY`.
Use a new output directory on a healthy local disk outside the scanned tree.
The parent directory must already exist. Use a stable read-only mount if
possible; never run this intensive scan on an unreliable disk before imaging.
The scanner only reads media, but some filesystems may update access times.
It will not follow symlinks and reports skipped paths. Use a fresh report
directory on reruns. Reports contain private paths and metadata: do not commit
or upload them to a public repository.

## What it does

* Recursively inventories AVI, DV, MOV, M4V, MP4 and IDX files, including SHA-256.
  A matching IDX stem in the same source directory is associated; IDX contents
  are not interpreted and sidecars are never recommended for removal.
* Separates source, interlaced, deinterlaced, proxy, and other derivative variants.
  In names such as `2025-01-01_123456_0123abcd_deinterlaced.mov`, the timestamp
  prefix and eight-character hexadecimal capture ID remain separate. A filename
  is a discovery hint, never evidence of identity or capture lineage.
* Decodes video end to end, hashes unscaled decoded frames, records FFmpeg
  warnings/errors, cadence/count/duration discrepancies, and repeated-frame
  counts. Builds inexpensive grayscale perceptual fingerprints at each frame;
  unique triples and independent hash bands propose candidate alignments.
* Compares the best aligned window with frame-level exact hashes and perceptual
  similarity. Reports full, contained and partial overlap, internal mismatches,
  and start/end coordinates for both files. A 2x-rate comparison samples
  alternate frames for discovery only. Comparisons are not restricted to
  matching filenames or sizes.
* Decodes all audio streams without resampling into temporary 32-bit PCM.
  Compares aligned samples for each stream, reporting mismatching one-second
  ranges relative to the start of the overlap. Unknown timing or incompatible
  track layouts cannot corroborate a verified non-byte-identical match.
* Reports filename-linked source candidates, associated derivatives, missing
  interlaced/deinterlaced variants (for this archival workflow), and possible
  derivative truncation or duration anomalies. A clip near the legacy 19:45
  limit is flagged if its named source is longer. Current transcodes are full length by default; legacy output may have been
  capped. Legacy outputs do not have a provenance manifest; the verifier cannot
  reconstruct proven historical lineage.
* Writes a standalone HTML report and machine-readable JSON, plus temporary
  decoded PCM in the output directory while running. Scratch is removed on
  normal exit. Keep the JSON with the HTML for detailed stream metadata and
  hashes. The report does not include or upload video/audio samples.

## Review and keeper rules

The tool recommends retaining everything unless a clean file has byte-identical
content or full verified coverage in a single retained file of the same variant.
Non-byte-identical verification requires every aligned frame hash to agree,
matching video format and exact PCM in all compatible tracks, known zero-based
stream timing, no extra unverified data streams, and complete audio coverage of
the proposed candidate. Candidate keepers cannot themselves be candidates for
removal. Skipped paths or files changing during the scan suppress recommendations.

These are **review candidates**, not approvals. Never substitute a derivative for
an original AVI/DV. Keep IDX files, CF structure, source-level metadata and
independent backups even where decoded content matches. DV packets may contain
additional tape metadata that decoded video/audio hashes do not capture.
Approximate or partial overlaps, frame/audio differences, decode errors, and
unresolved cases are not redundant-coverage candidates. If two captures have
complementary good segments, retain both and inspect those ranges separately.

In the HTML:
- Candidate sizes are logical file bytes, not guaranteed reclaimable disk space.
- Frame positions are zero-based and ranges end-exclusive.
- Mismatch ranges are relative to the overlap start; add the respective file's
  start frame to locate them. Pair detail includes both files' seconds ranges.
- Exact video comparison is of decoded pixels, not encoded DV packets.
- Provenance is inferred from names, duration and available content evidence.
  It does not prove which command or source created an existing derivative.

Before any cleanup, verify the retained file and an independent backup, check
sidecars, timecode, all metadata and NLE references, and review the report's
disagreements. The tool cannot perform or authorize cleanup.

## Limits and acceptance testing

This is a conservative first implementation for small, stable folders, not a
certified preservation or forensic tool. Codec error concealment may bake in
damaged pixels without decoder warnings. Repeated frames can also be natural.
Image differences are not automatically attributable to corruption. Compare
the flagged intervals visually and listen for dropouts before making any
decision. No match is not proof that material is unique. There is no audio-only
search, elastic time alignment, arbitrary frame-rate conversion, or multi-file
coverage optimization. A single best offset per pair is reported; inserted or
dropped frames, noisy captures, resampling, repeated/static scenes, and short
overlaps can prevent correct alignment. The 2x-rate mode does not examine
every field. Audio timing checks do not diagnose every discontinuity.

The scanner hashes file bytes, then decodes video and audio together once per file.
Use `--jobs N` to control parallel scans (default up to two). It retains fingerprints in
memory and decoded PCM in local scratch until comparison finishes. Stereo
48 kHz 32-bit PCM needs roughly 1.38 GB per hour of media; allow adequate space.
Pair comparisons scale quadratically with file count; start with a small
representative tape directory. There is currently no persistent cache, resume,
thumbnail review, or quarantine. On interruption rerun
with a new output directory. Synthetic tests do not establish behavior for all
real MRC1 captures, particularly tape-level metadata and silent concealment.

## Tests

From the repo root:

```bash
python3 -m unittest discover -s tests -v
bash -n tapeshift.sh
```

The test suite constructs synthetic moving video and PCM with FFmpeg, an NTSC
DV AVI, IDX sidecar and ProRes derivatives in temporary directories. It checks
full and contained matches, partial overlaps, a deliberately altered frame,
different audio, a 2x-rate derivative, truncated derivative detection, unreadable
media, keeper dependency safety, HTML escaping and source byte preservation.
FFmpeg integration tests skip if ffmpeg or ffprobe is unavailable.

Next: run on a small real card copy, review known duplicate and damaged
captures, validate the results on macOS, and tune discovery thresholds before
using it on a large archive.

## Refactor benchmark (synthetic, Linux FFmpeg 7.1.6)

On three files totaling 60 seconds of media (a 20-second NTSC DV AVI,
byte-identical copy, and derived ProRes MOV), the prior verifier took 5.923 s,
the single-pass verifier with `--jobs 1` took 5.044 s, and the same verifier
with `--jobs 2` took 4.027 s. Pair evidence and keeper recommendations were
identical across the three runs (3 pair findings, no approved review
candidates because the conservative integrity gates remained in effect).
This is one wall-clock measurement per configuration, not a general benchmark;
storage, codec, CPU, cache effects and workload affect results.
