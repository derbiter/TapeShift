# TapeShift 2.0.0

Unreleased development build `2.0.0-dev.1`. Run `./tapeshift.sh --version` to check your checkout.

TapeShift converts DV and AVI captures into ProRes HQ masters and proxies.
Its experimental read-only verifier checks for duplicate captures, duplicate
exports and possible damage. Review the findings privately, offline.

## Requirements

Use Python 3.10+. Scanning and transcoding also require FFmpeg and FFprobe.
Use FFmpeg 6+ with `prores_ks` for software encoding. On macOS, run
`brew install python ffmpeg`. On Linux, install the equivalent packages.
The Python code uses the standard library. You can replace `./tapeshift.sh`
with `python3 tapeshift.py` when that interpreter meets the minimum. The
launcher checks PATH and common Homebrew locations for a compatible Python.

## Review an existing scan

On macOS, open the newest readable scan in the default pilot directory.

```bash
./tapeshift.sh review --open
```

For a custom audit, use `./tapeshift.sh review "$HOME/TapeShift-audit" --open`
or pass its `report.json`. On Linux, open the printed HTML path yourself.
This creates a new page from saved evidence without reading the recordings,
running FFmpeg or repeating the scan. The archive can stay disconnected.
Keep the HTML beside its private `tapeshift-av/` folder for offline playback.
Without playable assets, use the stills and frame cues.

**Start with [Originals to inspect](QC.md#originals-to-inspect)** if the
scan found problems. Open a capture to see when to look or listen, which
exports may be linked and where another capture might help. Several exports
can share one source problem. Keep every original and its sidecars.

**Check both paths before choosing.** TapeShift compares originals with
originals and exports with the same type of export. An AVI and its ProRes
render can be linked in provenance checks. They never compete for a keeper.

Choose **Keep both**, **Flag for inspection** or **Decide later** on
uncertain pairs. Only verified exports can be flagged as duplicates or
covered by another export. **Save review** downloads your notes, including
full paths. No choice changes files or Finder tags.

### Add motion and sound to a saved scan

With the drives mounted, select the folders TapeShift may read. Repeat
`--media-root` as needed or use `--choose` on macOS.

```bash
./tapeshift.sh review "$HOME/TapeShift-audit" --av-previews \
  --media-root "/Volumes/Tapes/Card A" --media-root "/Volumes/Edits/Exports" --open
```

TapeShift checks selected files against their saved SHA-256 and writes a
new page outside the archive. It makes short, synchronized A/B movies and
can play an isolated DV audio warning from a single original. Byte-identical
files need no preview. Creating movies requires FFmpeg with libx264 and AAC.

Playback defaults to 96 MiB per page. Add `--av-max-mib 256` to allow more
excerpts, including when reopening a saved scan. Use `--item 2 --context 4`
to generate playback just for the second item with more context. See
[visual review](QC.md) for timing, preview limits and saved decisions.

## Start a read-only pilot

Select folders independently. Keep the audit on local storage outside every
input. No directory layout or complete set of derivatives is required.

```bash
audit="$HOME/TapeShift-audit"
./tapeshift.sh pilot --source "/Volumes/Tapes/Card A" \
  --source "/Volumes/Tapes/Card B" --derivative "/Volumes/Edits/Exports" \
  --finder-tags --preflight --output "$audit"
```

Remove `--preflight` to run. Add `--av-previews` to include motion and sound
on a new pilot or verification. Add `--resume` to that command to repeat or
continue with fresh SHA-256 checks. The printed HTML already includes the
guided review. The [pilot guide](PILOT.md) covers storage planning,
folder selection, Finder tags, offline review and inventory comparisons.

**Keep originals, sidecars and independent backups.** A candidate is a prompt
for human review. Matching pixels can hide tape metadata, audio errors and
concealment. TapeShift never cleans up an archive.

## Verify a tape folder

Start with a small, stable copy. Choose a new audit directory on a healthy
local disk outside the scanned tree. These examples use macOS paths.

```bash
tape="/Volumes/Archive/Tape 01"
audit="$HOME/Desktop/Tape01-audit"
./tapeshift.sh verify "$tape" --output "$audit" --jobs 2
open "$audit/report.html"
```

- The [verification guide](VERIFY.md) explains file hashes, overlap ranges,
  audio comparisons, source associations and keeper recommendations.
- [DV checks](DV.md) inspect encoded DV25 blocks for signs of damage or
  concealment, including errors that can survive a clean video decode.
- [Visual review](QC.md) includes up to six still comparisons by default
  without playback. Set `--previews 0` to omit new images and movies.
  Keep reports and cached previews private.

To continue after an interruption or repeat an audit, reuse both paths.
TapeShift rechecks file hashes and reuses eligible fingerprints, comparisons
and previews. Open the report path printed at completion. Earlier reports
are preserved.

```bash
./tapeshift.sh verify "$tape" --output "$audit" --resume
```

For a fresh audit without persistent checkpoints or thumbnails, use a new
directory. This run still writes HTML and JSON reports and cannot be resumed.

```bash
./tapeshift.sh verify "$tape" --output "$HOME/Desktop/Tape01-once" --no-cache --previews 0
```

Verification never modifies media. Keep AVI/DV originals, IDX sidecars and
independent backups. Inspect flagged frames and audio before any cleanup.
TapeShift has no deletion or quarantine command.

## Moving from v1.3.1

Keep the entire checkout together, including the Python modules, CSS,
JavaScript and player template. The same Bash launcher now needs Python
3.10 or later. Existing positional folder arguments still transcode.
Use `verify`, `pilot` or `review` for read-only archive work.

The default export runs to the end. Use `--max-duration 00:19:45` only
to reproduce the historical limit. Software ProRes remains the default.
VideoToolbox is optional. New MOVs get portable provenance sidecars.
Existing exports and old records stay in place. Verification and review
do not generate missing manifests or repair old exports.

## Transcode

```bash
./tapeshift.sh "/Volumes/Archive/Tape 01" --color-profile minidv --dry-run
./tapeshift.sh "/Volumes/Archive/Tape 01" --color-profile minidv
```

Run `./tapeshift.sh` for prompts or `./tapeshift.sh --help` for all options.
Dry runs create no outputs or logs. Masters and proxies share one decode
and deinterlacing pass when both are needed. Every newly encoded MOV in
`PRORES/` or `PROXIES/` gets a [manifest](MANIFEST.md) named
`<clip>.mov.tapeshift.json` recording source and output hashes, encoding
settings and validation results. Keep these records beside their MOVs.

- `--encoder prores_ks` is the archival default. Use
  `--encoder prores_videotoolbox` for strict Apple hardware or
  `--encoder auto` to prefer hardware with limited, pre-publication fallback.
  [Quality and hardware guidance](BENCHMARK.md) explains the tradeoffs.
- `--jobs N` controls concurrent files (up to four by default).
  `--threads N` sets FFmpeg threads per encoder (default two).
  `--decoder-threads` and `--filter-threads` override the shared thread setting.
- `--color-profile minidv|hi8|pal` selects color tags. PAL uses BT.470 BG
  matrix and primaries with gamma 2.8 transfer.
- `--deinterlace frame|bob` gives one frame per input frame by default or
  one per field with bob (59.94p NTSC or 50p PAL for ordinary interlaced DV).
- `--timeout N` sets the encode timeout in seconds. Use `--log-dir DIR` for
  timestamped logs and `--retry FILE` for one source path per line.
- `--clean-tmp-on-fail` removes the failed job's temporary MOVs.

FAT32 source splits stay separate. Choose storage that supports large ProRes files.

The transcoder skips existing MOVs without validating or backfilling them.
`--overwrite` replaces derivatives and their TapeShift records after output
checks. Source files stay untouched. Conflicting names and unsafe output
symlinks fail preflight. Publication happens one file at a time. An interrupted
job can leave an empty destination or a missing or stale manifest. Inspect the
files before retrying with overwrite enabled.

## Benchmark a Mac

Compare software job and thread counts on your Mac and request a separate
hardware-only VideoToolbox trial.

```bash
./tapeshift.sh benchmark --videotoolbox --output "$HOME/Desktop/TapeShift-bench-$(date +%Y%m%d-%H%M%S).json"
```

Run `./tapeshift.sh benchmark --quality-only --output "$HOME/dv-test.json"`
for frame measurements and a private HTML comparison. Choose a fresh filename.

The [benchmark](BENCHMARK.md) generates temporary DV clips and leaves production
settings unchanged. Check the hardware result separately. Availability and
performance depend on the Mac and FFmpeg build. Local encode timings do not
measure NAS throughput or verifier speed.

## Tests

```bash
python3 -m unittest discover -s tests -v
bash -n tapeshift.sh
```

The tests use disposable synthetic fixtures. A hardware test runs on supported
macOS hosts and reports a skip elsewhere. Validate the workflow on your
Mac, storage, captures and editing software before relying on it.
See [CHANGELOG.md](CHANGELOG.md) and [LICENSE](LICENSE).
