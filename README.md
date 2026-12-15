# TapeShift

Fast, safe MiniDV/Hi8 to ProRes transcoding and archival verification.

TapeShift recursively scans DV/AVI sources and makes ProRes HQ masters and
ProRes proxies in adjacent `PRORES/` and `PROXIES/` folders. The experimental
verification workflow audits originals and derivatives without changing media.

## Requirements

- Python 3.10+ and FFmpeg/FFprobe 6+ with `prores_ks`.
- macOS: `brew install python ffmpeg`. Linux: install the equivalent packages.
- Python standard library only; no GNU coreutils or macOS-specific utilities.

The Python entry point also avoids the Bash dependency on other platforms.
Linux/FFmpeg 7.1.6 synthetic tests pass; macOS, Windows and NAS acceptance
testing is still required.

## Transcode

```bash
./tapeshift.sh "/Volumes/Archive/Tape 01" --color-profile minidv --dry-run
./tapeshift.sh "/Volumes/Archive/Tape 01" --color-profile minidv
```

Or run `python3 tapeshift.py` and follow the prompts. Existing invocation
flags remain supported. Masters and proxies share one decoding and
deinterlacing pass when both outputs are needed; independently existing
outputs are skipped. See `./tapeshift.sh --help` for all options.

- `--jobs N`: file concurrency (default: up to 4, based on CPU count).
- `--threads N`: FFmpeg threads per encoder (default 2).
- `--color-profile minidv|hi8|pal`: color tagging. PAL uses BT.470 BG
  matrix/primaries and gamma 2.8 transfer instead of relabeling as NTSC.
- `--deinterlace frame|bob`: one frame per source frame (legacy default) or
  one per field (NTSC 59.94p/PAL 50p for ordinary interlaced DV).
- `--timeout N`: seconds per encode attempt.
- `--retry FILE`: one source path per line, compatible with failed-file logs.
- `--overwrite`: replace existing derived MOVs after validating new outputs.
- `--clean-tmp-on-fail`: remove temporary files created by that failed job.
- `--log-dir DIR`: location of timestamped success/failure/error logs.

**Behavior change from v1.3.1:** Full source duration is now the default.
The earlier hard-coded 19:45 cap could discard valid footage. To intentionally
reproduce that limit, use `--max-duration 00:19:45`. FAT32 source splits remain
separate captures; the tool does not concatenate files or split output for FAT32.
Use an output filesystem capable of storing large ProRes files.

## Verify an archive (experimental)

```bash
./tapeshift.sh verify "/Volumes/Archive/Tape 01" --jobs 2 \
  --output "$HOME/Desktop/Tape01-audit"
open "$HOME/Desktop/Tape01-audit/report.html"
```

The output directory must be new and outside the archive. Verification uses
one FFmpeg decode pass per media file, plus a file hash read. It reports
AVI/DV/IDX inventory, exact and approximate video/audio overlaps, integrity
findings, inferred source associations, and conservative keeper suggestions.
No cleanup or source deletion is implemented. See [VERIFY.md](VERIFY.md) for
limits and interpretation.

## Safety

- Neither mode overwrites source files. Transcoding only writes derived MOVs;
  verification only writes reports and scratch data outside the archive.
- Dry run does not write output directories or logs.
- Conflicting source/output names and unsafe output symlinks fail preflight.
- Outputs use unique temporary files, checked frame counts and durations when
  available, and audio stream counts before publication. Existing outputs are
  not replaced unless explicitly requested; existing files skipped by the
  transcoder have not necessarily passed validation.
- Publication is atomic per file, not per pair. On filesystems lacking hard
  links, a no-clobber reservation is used; interruption can leave an empty
  destination, which must be inspected before explicit overwrite.
- Originals and sidecars remain the archival source. Keep independently
  verified backup copies and review flagged ranges before any cleanup.

## Tests

```bash
python3 -m unittest discover -s tests -v
bash -n tapeshift.sh
```

See [CHANGELOG.md](CHANGELOG.md) and [LICENSE](LICENSE).
