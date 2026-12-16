# Changelog

## v2.0.0 (unreleased draft)
- The current build identifies itself as `2.0.0-dev.1` in the CLI, new scan and benchmark reports, review HTML and newly written transcode records. Schema versions are independent.
- Optional synchronized A/B playback with frame stepping, channel-preserving listening, common-scale waveforms, separate source stills and explicit coverage.
- Private playback folders, content-bound caching and offline reopening. Enrich trusted schema 3 or 4 reports with explicit media roots and fresh SHA-256 checks.
- Migration from v1.3.1 retains the Bash launcher and requires Python 3.10+. Keep the modules and review assets together. Existing reports and provenance sidecars stay in place.
- Multi-root pilots with storage preflight, optional Finder validation and prior inventory comparisons.
- Multiple decoded matching regions, PCM landmarks, DV timecode checks and experimental Sony index hints.
- Separate duplicate review for original captures and each type of export. Original copies never count toward potential savings. Source-to-export links stay in provenance checks.
- Guided offline review with explicit decision buttons, saved choices and magnified frame differences. New reviews require fresh decisions when the questions change.
- Playback scheduling by storage budget, including offline reopening. The default is 96 MiB per page. `--previews N` adds an optional count limit.
- Standalone WAV excerpts for eligible DV audio warnings on single originals. The report explains when playback is unavailable or unnecessary.
- Source inspection priorities, possible recovery comparisons, associated exports grouped by original and downloadable event ranges in CSV.
- New scans check for repeated pictures accompanied by repeated embedded DV audio and count mapped invalid audio samples where supported.
- `review --open` rebuilds a page from schema 3 or 4 evidence without rescanning. New schema 4 reports use absolute paths.
- Searchable evidence, timelines and scope-aware derivative expectations.
- Optional hardware-only VideoToolbox ProRes, guarded automatic fallback, explicit 10-bit conversion and validated color tags.
- Version 2 records with encoder decisions, stream details and hash-based source relocation. Version 1 remains readable.
- Synthetic NTSC/PAL quality matrices and optional isolated SD DV excerpts with frame metrics and private images.
- Read-only video/PCM overlap and archival integrity verification.
- Shared Python CLI, standard-library concurrency and timeouts, and single-pass dual-output transcodes.
- Full-duration exports by default, optional bob deinterlacing, stricter validation, collision checks, and actual dry runs.
- Shared video/audio decoding, configurable concurrency, progress estimates and indexed keeper lookup.
- Persistent SQLite checkpoints and `verify --resume` with fresh media hashes. `--no-cache` disables checkpoints.
- DV25 block checks and sampled side-by-side HTML previews. Use `--previews 0` to omit images.
- Per-MOV transcode manifests with source and output hashes, encoder settings and verification against scanned files.
- Local transcode benchmark for job and thread settings with optional hardware-only VideoToolbox trials on macOS.

## v1.3.1 - 2025-08-03
### Added
- Interactive tape format prompt (MiniDV, Hi8, PAL) for automatic color metadata.
- Use `--color-profile` with `minidv`, `hi8` or `pal` to skip the prompt.
### Improved
- PAL encodes retry automatically with `smpte170m` if `bt470bg` color tags are rejected by the encoder.
