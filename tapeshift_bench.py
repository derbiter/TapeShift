"""Compare ProRes settings with synthetic timing trials and optional private quality checks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import product
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import median
import subprocess
import tempfile
from time import perf_counter

import tapeshift as ts

CPU, VT = ts.CPU, ts.VT


def fixture(path, seconds):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=720x480:rate=30000/1001", "-f", "lavfi", "-i",
                    "sine=frequency=400:sample_rate=48000", "-t", str(seconds),
                    "-c:v", "dvvideo", "-threads", "1", "-pix_fmt", "yuv411p",
                    "-c:a", "pcm_s16le", "-ac", "2", str(path)], check=True, timeout=120)
    return ts.inspect(path)[0]


def validate(src, reference):
    for output, profile, _ in ts.outputs(src):
        video, info = ts.inspect(output)
        width, height, tag = {"3": (720, 480, "apch"), "0": (640, 426, "apco")}[profile]
        actual = (video["width"], video["height"], video["codec_tag_string"])
        if (video["codec_name"] != "prores" or actual != (width, height, tag)
                or video["nb_frames"] != reference["nb_frames"]
                or video["avg_frame_rate"] != reference["avg_frame_rate"]):
            raise ValueError(f"Unexpected ProRes profile, dimensions or cadence in {output.absolute()}")
        audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
        if len(audio) != 1 or (audio[0]["codec_name"], audio[0]["channels"],
                               audio[0]["sample_rate"]) != ("pcm_s16le", 2, "48000"):
            raise ValueError(f"Expected a stereo 48 kHz PCM track in {output.absolute()}")


def trial(seed, reference, count, encoder, jobs, threads, decoder=None, filters=None):
    # Use the same amount of source material at each concurrency level.
    with tempfile.TemporaryDirectory(dir=seed.parent) as work:
        sources = [Path(work, f"clip-{i}.avi") for i in range(count)]
        for src in sources:
            shutil.copyfile(seed, src)
        args = ts.parser().parse_args([work, "--color-profile", "minidv", "--log-dir", work,
                                       "--threads", str(threads), "--jobs", str(jobs)])
        args.decoder_threads, args.filter_threads = decoder, filters
        args.encoder = encoder
        args.selection = ts.select_encoder(encoder)
        encode = partial(ts.encode, args=args)
        start = perf_counter()
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            outcomes = list(pool.map(encode, sources))
        elapsed = perf_counter() - start
        for src, (status, message) in zip(sources, outcomes):
            if status != "success":
                raise ValueError(str(message).replace(work, "<scratch>")[:500])
            validate(src, reference)
        return elapsed


def measure(seed, video, count, repeats, encoder, jobs, threads, decoder=None, filters=None):
    row = dict(encoder=encoder, jobs=jobs, threads=threads, trials_s=[],
               decoder_threads=decoder or threads, filter_threads=filters or threads)
    before = os.times()
    try:
        for _ in range(repeats):
            row["trials_s"].append(trial(seed, video, count, encoder, jobs, threads, decoder, filters))
        after = os.times()
        row["child_cpu_seconds_including_checks"] = (after.children_user+after.children_system
                                                       -before.children_user-before.children_system)
        elapsed = median(row["trials_s"])
        row.update(status="ok", median_s=elapsed, realtime=count * float(video["duration"]) / elapsed)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        row.update(status="failed", error=str(error) or type(error).__name__)
    return row


def suggestion(rows):
    valid = [r for r in rows if r["encoder"] == CPU and r["status"] == "ok"]
    if not valid:
        return None
    fastest = max(r["realtime"] for r in valid)
    near = [r for r in valid if r["realtime"] >= fastest * .95]
    chosen = min(near, key=lambda r: (r["jobs"] * r["threads"], r["jobs"]))
    return f"--jobs {chosen['jobs']} --threads {chosen['threads']}"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for option in ("--jobs", "--threads"):
        p.add_argument(option, nargs="+", default=[1, 2], type=int, choices=range(1, 9),
                       metavar="N", help="one or more values from 1 to 8 (default 1 2)")
    p.add_argument("--seconds", type=int, default=3, choices=range(1, 301), metavar="N",
                   help="generated seconds per clip, 1 to 300 (default 3)")
    p.add_argument("--decoder-threads", type=ts.positive)
    p.add_argument("--filter-threads", type=ts.positive)
    p.add_argument("--clips", type=int, choices=range(1,17))
    p.add_argument("--quality", action="store_true", help="also compare generated NTSC and PAL pictures")
    p.add_argument("--quality-only", action="store_true", help="skip throughput trials")
    p.add_argument("--quality-source", type=Path, help="read the first six seconds of one selected SD DV recording")
    p.add_argument("--repeat", type=int, default=1, choices=range(1, 6), metavar="N",
                   help="trials per setting, 1 to 5 (default 1)")
    p.add_argument("--videotoolbox", action="store_true", help="also try hardware-only ProRes on macOS")
    p.add_argument("--output", type=Path, help="save a new JSON file with timings and system details")
    args = p.parse_args(argv)
    if args.output and (args.output.suffix.lower() != ".json" or args.output.exists()
                        or args.output.is_symlink() or not args.output.parent.is_dir()):
        p.error("--output must be a new .json file under an existing directory")
    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
        p.error("ffmpeg and ffprobe are required")
    quality = args.quality or args.quality_only
    if args.quality_source:
        if not args.quality_only or not args.output:
            p.error("--quality-source requires --quality-only and a private --output")
        path = args.quality_source.expanduser().absolute()
        try:
            ts.verify.scope.select_roots([path.parent])
            if path.is_symlink() or not path.is_file() or path.suffix.lower() not in ts.verify.SOURCE:
                raise ValueError("Select one regular DV or AVI recording")
            args.quality_source = path.resolve(strict=True)
            args.output = ts.verify.scope.outside([args.quality_source.parent], args.output)
        except (OSError,ValueError) as exc:
            p.error(str(exc))
    if quality:
        if not args.output:
            args.output = Path(tempfile.mkdtemp(prefix="TapeShift-quality-"))/"scores.json"
        page = args.output.with_suffix(".quality.html")
        if page.exists() or page.is_symlink():
            p.error("quality HTML already exists")
    count = args.clips or max(args.jobs)
    if not args.quality_only and count < max(args.jobs):
        p.error("--clips must be at least the largest job count")
    rows = []
    encoders = [CPU]
    report = dict(tapeshift=ts.VERSION, system=platform.system(), os_version=platform.mac_ver()[0] or platform.release(),
                  architecture=platform.machine(), logical_cpus=os.cpu_count(), clips=count,
                  repeats=args.repeat, rows=rows, videotoolbox_requested=args.videotoolbox)
    try:
        report["ffmpeg"] = subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0]
        hardware = False
        if args.videotoolbox or quality:
            problem = ts.hardware_probe()
            hardware = problem is None
            if hardware:
                encoders.append(VT)
            else:
                rows.append(dict(encoder=VT, status="unavailable", error=problem))
                print(problem)
        scratch = args.output.parent if args.quality_source else None
        with tempfile.TemporaryDirectory(prefix="tapeshift-bench-",dir=scratch) as work:
            reserve = (3 << 30 if quality else 0) + (0 if args.quality_only else
                                                    count*args.seconds*25_000_000)
            if shutil.disk_usage(work).free < reserve+(1 << 30):
                raise ValueError("Insufficient benchmark scratch space")
            if not args.quality_only:
                seed = Path(work, "seed.avi")
                video = fixture(seed, args.seconds)
                report.update(frames_per_clip=int(video["nb_frames"]), seconds_per_clip=float(video["duration"]))
                for config in product(encoders, dict.fromkeys(args.jobs), dict.fromkeys(args.threads)):
                    row = measure(seed, video, count, args.repeat, *config,
                                  args.decoder_threads,args.filter_threads)
                    rows.append(row)
                    result = row.get("error") or f"{row['median_s']:.2f}s, {row['realtime']:.2f}x realtime"
                    print(f"{config[0]} jobs={config[1]} threads={config[2]}  {result}", flush=True)
            if quality:
                import tapeshift_quality as qc
                report["quality"],pictures = qc.run(Path(work),hardware,args.quality_source)
                with os.fdopen(os.open(page, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as out:
                    out.write(qc.page(report,pictures))
                print(page.absolute())
        report["suggested_software_flags"] = suggestion(rows)
        if not args.quality_only:
            print("Suggested prores_ks settings", report["suggested_software_flags"] or "unavailable")
        if args.output:
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2)
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        p.error(str(error))
    if quality and (not hardware or any(not row["audio_equal"] or row["cadence_exceptions"]
                                         or row["interlaced_frames"] or row["color_exceptions"]
                                         for row in report["quality"]["rows"])):
        return 1
    return 0 if args.quality_only or report["suggested_software_flags"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
