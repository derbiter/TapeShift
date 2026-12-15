# Changelog

## Unreleased (draft)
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
- `--color-profile` flag to skip the prompt: `minidv`, `hi8`, or `pal`.
### Improved
- PAL encodes retry automatically with `smpte170m` if `bt470bg` color tags are rejected by the encoder.
