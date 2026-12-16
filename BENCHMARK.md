# Encoding performance and image quality

Keep `prores_ks` for archival work. Retain the original recordings and
sidecars regardless of encoder. Hardware is optional and requires macOS
and a compatible FFmpeg build.

## Select an encoder

```bash
./tapeshift.sh "/Volumes/WorkingCopy/Inputs" --color-profile minidv \
  --encoder prores_ks --jobs 2 --threads 2
```

Use a working copy. Normal transcoding writes beside its inputs.

- `--encoder prores_videotoolbox` requires a listed encoder and a successful
  two-profile test encode. Each hardware output explicitly sets
  [FFmpeg's hardware requirement](https://ffmpeg.org/doxygen/trunk/videotoolboxenc_8c_source.html)
  with `-allow_sw 0`. A runtime failure stops that clip.
- `--encoder auto` selects software when hardware is unavailable. A recognized
  VideoToolbox session failure can retry pending outputs once with software.
  Temporary files are isolated per attempt. Fallback ends before validation
  or publication. Disk, permission, input, mixed and unknown failures require
  investigation. No partial publication is retried automatically.
- Check the console, encoder log and MOV record for the actual selection.
  Inspect partial outputs before retrying. Never assume a skipped MOV is valid.

## Timing trials

```bash
./tapeshift.sh benchmark --videotoolbox --jobs 1 2 4 --threads 1 2 4 \
  --seconds 10 --repeat 3 --output "$HOME/dual-trials.json"
./tapeshift.sh benchmark --videotoolbox --jobs 1 --threads 2 4 8 --seconds 120
./tapeshift.sh benchmark --videotoolbox --jobs 4 6 8 --threads 2 4 --clips 8 --seconds 30
```

The matrix uses synthetic NTSC DV with stereo 48 kHz audio. Each job encodes
HQ and Proxy together. By default all rows use the largest selected job
count as their clip count. Fix `--clips` for cross-run comparisons. Change
`--decoder-threads` or `--filter-threads` independently. The VideoToolbox
encoder itself does not expose a software encoder thread pool.

Wall time covers encoding, normal validation and provenance. Fixture
creation, capability checks and the benchmark's extra output checks are
excluded. Child CPU seconds include checks across all repeats. Throughput
is total source seconds divided by median elapsed seconds. A failed trial
disqualifies that row. The software suggestion favors the smallest jobs ×
threads within 5% of peak. It never changes the defaults. Retain local JSON
to reproduce a choice. Select explicit flags for a similar workload.

In short synthetic trials, hardware improved aggregate throughput. Increasing
concurrency also increased total CPU work for some settings. The best single
clip settings differed from the best batch settings. Test longer clips on
the intended storage before adopting a preset. Verification has separate
threading and I/O requirements. Local trials cannot measure NAS behavior,
thermal throttling or media-engine occupancy.

## Compare quality

```bash
./tapeshift.sh benchmark --quality-only --output "$HOME/generated.json"
./tapeshift.sh benchmark --quality --videotoolbox --output "$HOME/combined.json"
./tapeshift.sh benchmark --quality-only --quality-source "/Volumes/WorkingCopy/Test.avi" \
  --output "$HOME/excerpt.json"
```

Choose a fresh path. Keep outputs and temporary storage outside all archives.
Generated comparisons use bottom-field-first motion, a pan over detailed
graphics, gradients, saturated edges and dark noise in NTSC and PAL. They
exercise both frame and bob deinterlacing and both output profiles. A
selected SD DV source must have one audio stream. TapeShift copies packets
from its first six seconds into isolated scratch beside the requested report.
The scratch excerpt uses the nominal DV rate. Any comparison applies to
that excerpt only. Inspect the source separately for timing or capture faults.

Compare each decoded result with the same filtered, uncompressed 10-bit
4:2:2 reference for its variant. The JSON gives frame ordinals, seconds,
PSNR in dB, SSIM, worst frames, 5th percentiles, metadata and decoded PCM
equality. The companion `.quality.html` embeds reference, output and amplified
luma differences. Stored pixels may have nonsquare aspect. Use the reported
aspect ratios for display. These reports can contain sensitive material.
Allow several GiB for scratch and additional space for persistent reports.

Synthetic testing found higher average hardware HQ scores on the selected
patterns, with larger files. Some hardware Proxy frames scored lower on
PSNR. Color tags need explicit filter and output settings. Higher averages
cannot certify an encoder, detect every deinterlacing defect or guarantee
decoder compatibility. Review field order, motion and color in a second
decoder and the target NLE before changing workflows.

A timing-only run exits 0 if a software setting succeeds, even when optional
hardware fails. Quality runs return 1 for unavailable hardware or detected
PCM, color, interlace or cadence exceptions. Argument, setup and measurement
errors exit 2. Incomplete comparisons must never be used as successful trials.
