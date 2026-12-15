# Changelog

## v2.0.0 (unreleased draft)
- `--version` and newly created transcode records now share the application version. Schema versions are independent.
- Multi-root pilots with storage preflight, optional Finder validation and prior inventory comparisons.
- Multiple decoded matching regions, PCM landmarks, DV timecode checks and experimental Sony index hints.
- Guided offline review with saved decisions, sampled frame comparisons and optional change highlighting.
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
