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

Choose a new local directory outside the scanned tree. Its parent must
already exist. Use a stable, read-only mount when possible. Avoid simultaneous
ingest, edits or transcoding. Image an unreliable disk before intensive scans.
Verification skips symlinks and reports skipped paths. Some filesystems update
access times on reads.

## Resume or repeat a scan

Use the same original archive and audit paths. Keep the hidden
`.tapeshift.sqlite3` database in place. Only resume a trusted local audit.

```bash
./tapeshift.sh verify "/Volumes/Archive/Tape 01" --output "$HOME/Desktop/Tape01-audit" --resume
```

* Eligible file scans and pair comparisons are committed independently,
  including pairs without overlap. Ctrl+C may wait for active jobs to finish.
  Incomplete work restarts at the clip or comparison level. An abrupt shutdown
  may leave temporary files in the audit directory.
* Every run re-inventories the folder and reads file bytes for SHA-256.
  A matching name, size or modification date alone cannot produce a hit.
  Scanner or FFmpeg build changes invalidate cached analysis. Unreadable
  clips and unresolved decoder errors are retried. Newly required PCM is
  decoded on demand and checked against the stored digest.
* The scanner reads manifests again and rebuilds recommendations. Open the
  path printed at completion. If earlier reports exist, new results go into a
  separate `run-*` directory within the original audit directory.
* The HTML and cache may include private JPEGs, paths and metadata. JSON
  contains evidence without images. Keep these local. To start a fresh
  scan with no persistent cache or images, use a new output directory with
  `--no-cache --previews 0`. This still writes both reports. Disabling previews
  on a later run leaves existing images in previous reports and the cache.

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
* Inspects [DV25 blocks](DV.md) for structural problems, embedded audio errors
  and video status markers. A concealed error can be invisible in the decoded
  image. The [visual report](QC.md) samples up to six discrepancies by default.
  Use `--previews N` to choose 0 through 48.
* Compares source and output hashes against [transcode records](MANIFEST.md).
  The two expected variants are interlaced and deinterlaced. Missing variants
  are inventory hints. A normal TapeShift master/proxy export can intentionally
  lack an interlaced MOV. Review duration differences, especially if a legacy
  export ends near 19:45 and its associated original continues.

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
- A verified manifest confirms recorded file hashes. These records are unsigned.
  Invalid, conflicting or unresolved records block verified coverage for the
  affected pair. Missing records allow legacy filename and duration hints only.
  Inferred channel layouts restrict recommendations to byte-identical files.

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

On a cache miss the scanner decodes video and audio together. Encoded DV
analysis adds a sequential read. New previews require another decode through
the selected frames. Use `--jobs N` to control parallel scans (default up to
two). Fingerprints stay in memory and temporary PCM uses local scratch until
comparisons finish. Stereo 48 kHz 32-bit PCM needs roughly 1.38 GB per hour.
Scratch is removed on normal exit. Comparisons and cache rows can grow
quadratically with file count. Start with a small representative tape folder.

## Tests and field validation

Run `python3 -m unittest discover -s tests -v` and `bash -n tapeshift.sh`.
The tests generate disposable NTSC/PAL DV, ProRes and other small fixtures.
They cover overlap evidence, injected DV errors, previews, interruption,
changed content, manifests and source preservation. FFmpeg integration tests
require FFmpeg and FFprobe. Before relying on the results, check a real card
copy with known duplicate and damaged segments on the intended Mac and storage.
The [transcode benchmark](BENCHMARK.md) measures local encoding separately.
