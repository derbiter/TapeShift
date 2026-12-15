# Benchmark TapeShift on your Mac

With Python 3.10+ and FFmpeg/FFprobe installed, run from the repository root.

```bash
./tapeshift.sh benchmark --videotoolbox --output "$HOME/Desktop/TapeShift-bench-$(date +%Y%m%d-%H%M%S).json"
```

The quick run tests one and two concurrent clips with one and two threads each.
For a longer comparison on AC power, close other intensive apps and run
`./tapeshift.sh benchmark --jobs 1 2 4 --threads 1 2 4 --seconds 10 --repeat 3 --videotoolbox`.
Use a new JSON filename for each saved run. Omitting `--output` prints results only.
Use the same settings when comparing machines.

## What the numbers mean

* TapeShift generates NTSC DV AVI clips with 48 kHz stereo PCM in private
  temporary storage. Each trial processes the same number of clips (the highest
  job count selected). The command takes no media paths. Only a requested JSON
  report persists after a normal run.
* Wall time includes TapeShift's dual HQ and proxy transcode, ordinary output
  checks and provenance work. It excludes fixture generation and the benchmark's
  extra FFprobe checks of ProRes profiles, frame counts, rates, dimensions and
  audio format. Throughput divides total source seconds by median wall time.
  Short runs include substantial process startup overhead.
* The suggested software flags use the lowest jobs × threads among successful
  `prores_ks` settings within 5% of peak throughput, favoring fewer jobs on
  ties. A failed repeat disqualifies that setting. This heuristic prioritizes
  lighter settings in near ties. It does not set a CPU limit or change defaults.
* `--videotoolbox` requests a separate dual ProRes hardware encode on macOS
  when FFmpeg lists `prores_videotoolbox`. Both outputs request `-allow_sw 0`
  ([FFmpeg implementation](https://ffmpeg.org/doxygen/trunk/videotoolboxenc_8c_source.html)).
  An unavailable or failed hardware run is reported separately. Jobs affect
  concurrent exports, and threads affect software decoding and filtering.
  The benchmark does not measure hardware utilization, evaluate visual quality,
  or enable hardware encoding for ordinary exports.
* A valid software result yields exit code 0 even if optional hardware trials
  fail. Check the hardware rows. With no valid software result the command
  exits 1. Argument and setup failures exit 2.

Measurements describe this machine, FFmpeg build, and temporary storage.
Repeat on the target Mac with native tools. Linux tests cover software encoding
and failure handling. Hardware support and performance require a real Mac run.
This exercise does not measure NAS throughput or archive verification speed.
