# TapeShift Verify (experimental)

Run after ingest of a Sony HVR-MRC1 CompactFlash recording, or on an existing
transcoded archive. Verification is independent of the transcoder. It never
tags, renames, moves, trims, deletes or overwrites archive files. Optional
playback copies live in the private audit folder.

## Quick start (macOS)

Install Python 3.10 or newer and FFmpeg with ffprobe. Use FFmpeg 6+.
With Homebrew, run `brew install python ffmpeg`. Then run these commands
from the TapeShift repository.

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
* Every scan re-inventories the folder and reads file bytes for SHA-256.
  A matching name, size or modification date alone cannot produce a hit.
  Scanner or FFmpeg build changes invalidate cached analysis. Unreadable
  clips and unresolved decoder errors are retried. Newly required PCM is
  decoded on demand and checked against the stored digest.
* The scanner reads manifests again and rebuilds recommendations. Open the
  path printed at completion. If earlier reports exist, new results go into a
  separate `run-*` directory within the original audit directory.
* HTML and JSON include absolute paths and metadata. HTML and the cache may
  include JPEGs. Store all three privately. To start a fresh
  scan with no persistent cache or images, use a new output directory with
  `--no-cache --previews 0`. This still writes both reports. Disabling previews
  on a later run leaves existing images in previous reports and the cache.

## Optional playback

```bash
./tapeshift.sh verify "/Volumes/Archive/Tape 01" --output "$HOME/Tape01-playback" \
  --av-previews
```

Playback rendering runs after comparisons, integrity checks, Finder validation
and keeper selection. The output JSON excludes preview media. Without
`--av-previews` the existing JPEG workflow remains the default. Playback
defaults to 96 MiB per page. Set `--av-max-mib 256` for a larger page
or `--previews N` for an additional count limit. Zero omits new stills,
movies and audio excerpts. Playback uses one renderer at a time,
independently of scan jobs and transcode threading.

The [review guide](QC.md) explains timing, supported audio layouts and
coverage. To add playback to an existing report, use the explicit
[enrichment command](PILOT.md#add-playback-to-a-saved-pilot). It reads
only approved, hash-checked recordings. Decisions and playback success
never change the scan result.

## What it does

* Recursively inventories AVI, DV, MOV, M4V, MP4, IDX and DAT, including
  SHA-256. Select several roots by passing multiple paths to `verify`.
  [Pilot mode](PILOT.md) adds a storage estimate and optional output defaults.
  [DV evidence](DV.md) explains Sony index hints. Keep all auxiliary files.
* Compares original AVI and DV captures with each other. Exports stay in
  separate groups for interlaced, deinterlaced, proxy and other renders.
  Exports must also share a file extension and matching video codec and
  profile fields. Source-to-export links trace provenance and check exports.
  In names such as `2025-01-01_123456_0123abcd_deinterlaced.mov`, the timestamp
  prefix and eight-character hexadecimal capture ID remain separate. A filename
  is a discovery hint, never evidence of identity or capture lineage.
* Decodes video end to end, hashes unscaled decoded frames, records FFmpeg
  warnings/errors, cadence/count/duration discrepancies, and repeated-frame
  counts. Builds grayscale perceptual fingerprints at each frame and uses
  unique triples and independent hash bands to propose candidate alignments.
* Reports a primary alignment and up to 256 non-overlapping evidence
  intervals in each same-rate pair. Exact runs take priority. Independent
  decoded runs can reveal an insertion or drop. Uncovered intervals include
  missed matches and uncertain frames. Alternate fields in 2× mode are only
  sampled. Short or low-variation matches can be suppressed.
* Decodes all audio streams without resampling into temporary 32-bit PCM.
  Compares aligned samples for each stream, reporting mismatching one-second
  ranges relative to the start of the overlap. Unknown timing or incompatible
  track layouts cannot corroborate a verified non-byte-identical match.
  The separate audio index reports full PCM hashes and unique, non-silent
  quarter-second window triples. For mismatches within a video alignment,
  up to nine nonconstant PCM landmarks search within one second (at most
  96,000 samples). Changing offsets can indicate drift or edits. Check the
  reported sample positions and differing channels. Digital silence is a
  clue, not proof of a dropout. If several landmarks agree on a shift, a
  separate byte comparison checks the adjusted interval. Small PCM tails
  (up to 100 ms) beyond a nominal frame boundary get a similar check.
  `additional_exact_interval` records sample coordinates only on success.
  For matching whole-track hashes and a shifted video window, the offset
  review can cite the full hash without extracting PCM again. The original
  video-aligned result stands. None of these checks promote a candidate.
* Inspects [DV25 blocks](DV.md) for structural problems, embedded audio errors
  and video status markers. Checks repeated pictures for matching repeated
  embedded audio when timing and format permit. A concealed error can be
  invisible in the decoded image. Without playback the [visual report](QC.md)
  samples up to six still groups by default. Use `--previews N` to choose
  0 through 48.
* Checks [transcode records](MANIFEST.md) against scanned hashes. Legacy
  files may have content overlaps or name-only hints. Neither proves lineage.
  Complete non-silent PCM hash agreement can narrow video matches.
  Other overlaps remain visible. A source outside the scope stays unresolved.
  No variants are assumed.
  Repeat `--expect interlaced`, `--expect deinterlaced` or `--expect proxy`
  to list variants absent from identified associations. Check the provenance
  section for possible truncation, including exports near the legacy 19:45 cap.

## Review and keeper rules

**Keep every original**, even when two captures have identical bytes.
Compare original captures for duplicate footage, damage and possible recovery
points. Only exports can count toward potential savings.

A candidate export needs a clean, retained export of the same kind that has
identical bytes or fully verified coverage of the candidate.
Non-byte-identical verification requires every aligned frame hash to agree,
matching video format and exact PCM in all compatible tracks, known zero-based
stream timing, no extra unverified data streams, and complete audio coverage of
the proposed candidate. Candidate keepers cannot themselves be candidates for
removal. Skipped paths or files changing during the scan suppress recommendations.

Flagging a copy records an opinion only. Keep IDX files, CF structure,
source-level metadata and independent backups even where decoded content
matches. DV packets may contain additional tape metadata that decoded
video/audio hashes do not capture.
Approximate or partial overlaps, frame/audio differences, decode errors, and
unresolved cases are not redundant-coverage candidates. If two captures have
complementary good segments, retain both and inspect those ranges separately.

Decoded-only candidates are limited to supported integer PCM in non-DV
streams. Byte matches still require integrity review. A damaged file cannot
serve as a clean keeper. In multi-offset DV comparisons, two exact runs can bracket
an event. Equal gaps support a local alignment hypothesis. Unequal gaps
only identify a window to inspect. A counterpart without a recorded marker
can still be damaged. Listen and inspect each range before making decisions.

### Reading the HTML report

The [originals panel](QC.md#originals-to-inspect) groups potential problems,
possible recovery comparisons and associated exports by source path. Use
**Download events CSV** for a private list of measured ranges. An inherited
source warning alone does not establish that an export failed.

The [guided review](QC.md) highlights selected checks. Only eligible exports
get a duplicate suggestion. The full report also lists identical originals,
missing expected variants and other findings that may have no review card.
A short or empty queue does not establish uniqueness.

- Candidate sizes count logical export bytes only. Reclaimed space may differ.
- Frame positions are zero-based and ranges end-exclusive.
- Mismatch ranges start at the overlap origin. Add each file's start frame
  after allowing for alternate-frame sampling in 2× comparisons. Pair detail
  includes both files' time ranges.
- Exact video comparison is of decoded pixels, not encoded DV packets.
- A verified manifest confirms recorded file hashes. These records are unsigned.
  Invalid, conflicting or unresolved records block verified coverage for the
  affected pair. Missing records allow content and filename hints.
  Inferred channel layouts restrict recommendations to byte-identical files.

Before any cleanup, verify the retained file and an independent backup, check
sidecars, timecode, all metadata and NLE references, and review the report's
items flagged for inspection. The tool cannot perform or authorize cleanup.

## Limits and acceptance testing

This is a conservative first implementation for small, stable folders, not a
certified preservation or forensic tool. Codec error concealment may bake in
damaged pixels without decoder warnings. Repeated frames can also be natural.
Image differences are not automatically attributable to corruption. Compare
the flagged intervals visually and listen for dropouts before making any
decision. A failed search cannot establish uniqueness. There is no arbitrary time warping,
resampled audio matching, arbitrary frame-rate conversion or multi-file
coverage optimization. The search samples large indexes and bounds offsets.
Short or repeated sequences and low-contrast scenes may produce unreliable
alignments. Compressed or floating-point audio can lose information in the
integer comparison representation. Audio matches do not establish video
identity. Full PCM hash equality can include silence.

On a cache miss the scanner decodes video and audio together. Encoded DV
analysis adds a sequential read. New previews require another decode through
the selected frames. Use `--jobs N` to control parallel scans (default up to
two). Fingerprints stay in memory and temporary PCM uses local scratch until
comparisons finish. Stereo 48 kHz 32-bit PCM needs roughly 1.38 GB per hour.
Scratch is removed on normal exit. Comparisons and cache rows can grow
quadratically with file count. Start with a small representative tape folder.

Schema 4 saves absolute recording and sidecar paths. The saved-scan viewer
accepts schema 3 and 4 JSON. It reconstructs older paths from the recorded
scan root where possible. An earlier inventory path without a known root
stays unresolved. These are locations at scan time. Rebuilding the page with
`./tapeshift.sh review "$HOME/Desktop/Tape01-audit" --open` leaves the
original reports and transcode manifests untouched and checks no media.

## Tests and field validation

Run `python3 -m unittest discover -s tests -v` and `bash -n tapeshift.sh`.
The tests generate disposable NTSC/PAL DV, ProRes and other small fixtures.
They cover overlap evidence, injected DV errors, previews, interruption,
changed content, manifests and source preservation. FFmpeg integration tests
require FFmpeg and FFprobe. Before relying on the results, check a real card
copy with known duplicate and damaged segments on the intended Mac and storage.
The [transcode benchmark](BENCHMARK.md) measures local encoding separately.
