# Changelog

## Unreleased (draft)
- Read-only video/PCM overlap and archival integrity verification.
- Shared Python CLI, standard-library concurrency and timeouts, and single-pass dual-output transcodes.
- Full-duration exports by default, optional bob deinterlacing, stricter validation, collision checks, and actual dry runs.
- Single-pass verification, bounded configurable file concurrency, progress/ETA, and indexed keeper lookup.

## v1.3.1 - 2025-08-03
### Added
- Interactive tape format prompt (MiniDV, Hi8, PAL) for automatic color metadata.
- `--color-profile` flag to skip the prompt: `minidv`, `hi8`, or `pal`.
### Improved
- PAL encodes retry automatically with `smpte170m` if `bt470bg` color tags are rejected by the encoder.
