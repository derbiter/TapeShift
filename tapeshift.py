#!/usr/bin/env python3
"""TapeShift: portable DV transcoding and read-only verification."""
import argparse
import errno
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from time import monotonic

import tapeshift_verify as verify
import tapeshift_manifest as manifest
from tapeshift_version import VERSION

PROFILES = {"minidv": ("smpte170m",)*3, "hi8": ("smpte170m",)*3,
            "pal": ("bt470bg", "bt470bg", "gamma28")}
ALIASES = {"dv":"minidv", "ntsc":"minidv", "ntsc-dv":"minidv",
           "hi-8":"hi8", "ntsc-hi8":"hi8"}
OUTPUTS = (("PRORES", "3", ""), ("PROXIES", "0", ",scale=640:-2"))


def positive(value):
    n = int(value)
    if n <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return n


def parser():
    p = argparse.ArgumentParser(description=__doc__,
        epilog="Use pilot or verify for archive audits, review for a saved scan or benchmark for performance tests.")
    p.add_argument("--version", action="version", version=f"TapeShift {VERSION}")
    p.add_argument("root", nargs="?", type=Path, help="source folder; prompt if omitted")
    p.add_argument("--retry", type=Path, help="one source path per line (legacy format)")
    p.add_argument("--jobs", type=positive, default=max(1,min(4,(os.cpu_count() or 2)//2)))
    p.add_argument("--threads", type=positive, default=2)
    p.add_argument("--decoder-threads", type=positive)
    p.add_argument("--filter-threads", type=positive)
    p.add_argument("--encoder", choices=(CPU, VT, "auto"), default=CPU,
                   help="software (default), strict VideoToolbox, or prefer hardware")
    p.add_argument("--timeout", type=positive, default=3600, help="seconds per encoding attempt")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--overwrite", action="store_true", help="replace derived MOVs and their TapeShift records")
    p.add_argument("--clean-tmp-on-fail", action="store_true")
    p.add_argument("--color-profile", type=str.lower)
    p.add_argument("--max-duration", help="optional FFmpeg duration limit (legacy: 00:19:45)")
    p.add_argument("--deinterlace", choices=("frame","bob"), default="frame",
                   help="one frame per input frame or one frame per field")
    p.add_argument("--log-dir", type=Path, default=Path.cwd())
    return p


def sources(args):
    if args.retry:
        if args.root:
            raise ValueError("use either a source folder or --retry")
        raw = [Path(x) for x in args.retry.read_text().splitlines() if x]
    else:
        selected = str(args.root) if args.root else input("Source directory: ").strip()
        if not selected:
            raise ValueError("source directory required")
        root = Path(selected).expanduser()
        root = verify.scope.select_roots([root])[0]
        paths,skipped=verify.inventory(root.resolve())
        if skipped:
            print("Skipped paths: "+ "; ".join(skipped),file=sys.stderr)
        raw = [p for p in paths if p.suffix.lower() in verify.SOURCE]
    if any(p.is_symlink() or not p.is_file() or p.suffix.lower() not in verify.SOURCE for p in raw):
        raise ValueError("retry contains missing, symlinked, or non-DV/AVI paths")
    if args.retry:
        verify.scope.select_roots({p.parent for p in raw})
    return sorted({p.resolve() for p in raw})


def outputs(src):
    return [(src.parent / folder / (src.stem+".mov"), profile, scale)
            for folder,profile,scale in OUTPUTS]


def inspect(path):
    p = verify.run(["ffprobe","-v","error","-protocol_whitelist","file,pipe","-show_streams","-show_format","-of","json",str(path)],
                   capture_output=True,text=True)
    if p.returncode or p.stderr:
        raise ValueError(p.stderr.strip() or "ffprobe failed")
    stream = json.loads(p.stdout)
    video = next((s for s in stream.get("streams",[]) if s["codec_type"]=="video"),None)
    if not video:
        raise ValueError("missing video stream")
    if video.get("codec_name") == "dvvideo":
        video = dict(video, avg_frame_rate=str(verify.video_rate(video)))
    return video,stream


def planned(src,args):
    for dst,prof,scale in outputs(src):
        if dst.parent.is_symlink() or dst.is_symlink() or (dst.exists() and not dst.is_file()):
            raise ValueError(f"unsafe destination: {dst}")
        if dst.exists() and dst.samefile(src):
            raise ValueError(f"destination aliases source: {dst}")
        if dst.exists() and not dst.stat().st_size and not args.overwrite:
            raise ValueError(f"empty output; inspect and use --overwrite: {dst}")
        if args.overwrite or not dst.exists():
            manifest.target_stamp(dst,src)
            yield dst,prof,scale


def publish(tmp,dst,overwrite):
    if overwrite:
        os.replace(tmp,dst)
        return
    try:
        os.link(tmp,dst)
    except OSError as e:
        if e.errno not in (errno.EOPNOTSUPP,errno.ENOTSUP,errno.ENOSYS,errno.EPERM,errno.EXDEV):
            raise
        # FAT/exFAT and some SMB shares lack hard links. Reserve only a new
        # destination atomically, then publish over that reservation.
        fd=os.open(dst,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        try:
            reserved=os.fstat(fd)
            current=dst.lstat()
            if (reserved.st_dev,reserved.st_ino)!=(current.st_dev,current.st_ino):
                raise ValueError(f"destination changed: {dst}")
            os.replace(tmp,dst)
        finally:
            os.close(fd)
    else:
        tmp.unlink()


CPU = "prores_ks"
VT = "prores_videotoolbox"


def hardware_problem(stderr):
    """Allowlist session failures. A simultaneous input or I/O problem takes precedence."""
    import re
    if re.search(r"disk|space left|denied|permission|read.only|I/O error|input/output|"
                 r"decod|corrupt|demux|invalid data|conceal|error reading|failed to write|"
                 r"error writing|muxing a packet|broken pipe|file too large|quota", stderr, re.I):
        return None
    if re.search(r"(?im)^\[prores_videotoolbox @ [^]]+\] (?:"
                 r"cannot create compression session|could not create compression session|"
                 r"try -allow_sw 1|error: cannot create compression session|"
                 r"error: cannot encode frame: -(?:12915|12917|12903)\b)", stderr):
        return "VideoToolbox compression session unavailable"
    return None


def hardware_probe():
    if platform.system() != "Darwin":
        return "VideoToolbox requires macOS"
    listing = verify.run(["ffmpeg","-hide_banner","-encoders"], capture_output=True,
                         text=True, timeout=15, check=True)
    if VT not in listing.stdout.split():
        return "FFmpeg lacks the VideoToolbox ProRes encoder"
    # The encoder being listed does not establish that this host can use it.
    cmd = ["ffmpeg","-nostdin","-v","error","-xerror","-f","lavfi","-i",
           "color=size=720x480:rate=30000/1001:duration=0.1"]
    for profile in ("3","0"):
        cmd += ["-map","0:v","-c:v",VT,"-allow_sw","0","-profile:v",profile,
                "-pix_fmt","p210le","-f","null","-"]
    probe = verify.run(cmd, capture_output=True, text=True, timeout=20)
    if probe.returncode or probe.stderr:
        reason = hardware_problem(probe.stderr)
        if not reason:
            raise ValueError("VideoToolbox probe failed: " + probe.stderr.strip())
        return reason
    return None


def select_encoder(request):
    if request == CPU:
        return CPU, None
    reason = hardware_probe()
    if reason and request != "auto":
        raise ValueError(reason)
    return (CPU if reason else VT), reason


def yadif(mode):
    fields = 1 if mode == "bob" else 0
    return f"yadif=mode={fields}:parity=auto:deint=all"


def finish_filter(profile):
    matrix, primaries, trc = PROFILES[profile]
    # setparams uses bt470bg for the transfer called gamma28 by the CLI.
    transfer = "bt470bg" if trc == "gamma28" else trc
    return ("format=yuv422p10le,setparams="
            f"colorspace={matrix}:color_primaries={primaries}:color_trc={transfer}")


def video_filter(mode, scale, profile):
    return yadif(mode)+scale+","+finish_filter(profile)


def encode_attempt(src, args, encoder, temps):
    color = PROFILES[args.color_profile]
    cmd = ["ffmpeg","-nostdin","-hide_banner","-v","error","-xerror","-y",
           "-threads",str(args.decoder_threads or args.threads),
           "-protocol_whitelist","file,pipe","-i",str(src)]
    graph = "[0:v:0]" + yadif(args.deinterlace)
    finish = finish_filter(args.color_profile)
    if len(temps) == 2:
        graph += f",split=2[master][proxy];[master]{finish}[v0];[proxy]scale=640:-2,{finish}[v1]"
    else:
        graph += temps[0][3]+","+finish+"[v0]"
    cmd += ["-filter_complex_threads",str(args.filter_threads or args.threads),"-filter_complex",graph]
    for i,(_,tmp,prof,_) in enumerate(temps):
        cmd += ["-map",f"[v{i}]","-map","0:a:?","-map_metadata","0",
                "-c:v",encoder,"-profile:v",prof,"-threads",str(args.threads),
                "-c:a","pcm_s16le","-movflags","+use_metadata_tags+write_colr",
                "-colorspace",color[0],"-color_primaries",color[1],"-color_trc",color[2]]
        if encoder == VT:
            cmd += ["-allow_sw","0","-pix_fmt","p210le"]
        if args.max_duration:
            cmd += ["-t",args.max_duration]
        cmd += ["-f","mov",str(tmp)]
    return verify.run(cmd,capture_output=True,text=True,timeout=args.timeout)


def validate_streams(source, output, prof, bob):
    expected_tag = "apch" if prof == "3" else "apco"
    stream = output["video"]
    if (output["codec"] != "prores" or stream["codec_tag_string"] != expected_tag
            or output["pixel_format"] != "yuv422p10le"):
        raise ValueError("Unexpected ProRes profile or pixel format")
    if prof == "3":
        if (output["width"],output["height"]) != (source["width"],source["height"]):
            raise ValueError("Master dimensions changed")
    elif output["width"] != 640 or abs(output["height"]-source["height"]*640/source["width"]) > 1:
        raise ValueError("Unexpected proxy dimensions")
    rate = verify.fraction(source["frame_rate"])
    if rate and verify.fraction(output["frame_rate"]) != rate*(2 if bob else 1):
        raise ValueError("Unexpected frame cadence")
    if len(source["audio"]) != len(output["audio"]):
        raise ValueError("Audio stream count mismatch")
    for a,b in zip(source["audio"],output["audio"]):
        if b["codec_name"] != "pcm_s16le" or any(a[k]!=b[k] for k in ("channels","sample_rate")):
            raise ValueError("Unexpected PCM output format")


def encode(src,args,encoder=None):
    requested = encoder or args.encoder
    temps=[]
    records={}
    published=[]
    try:
        pending = list(planned(src,args))
        if not pending:
            return "skipped",str(src)
        if args.dry_run:
            return "planned",f"{src} ({requested}) -> "+", ".join(str(x[0]) for x in pending)
        before = verify.snapshot(src)
        if not before[0]:
            raise ValueError("empty source")
        selection = getattr(args, "selection", None) if encoder is None else None
        encoder, fallback = selection or select_encoder(requested)
        video,meta=inspect(src)
        source=manifest.media(src.name,src,video,meta,verify.digest(src))
        stamps={dst:manifest.target_stamp(dst,src) for dst,_,_ in pending}
        targets={dst:verify.snapshot(dst) if dst.exists() else None for dst,_,_ in pending}
        color=PROFILES[args.color_profile]
        while True:
            for dst,prof,scale in pending:
                dst.parent.mkdir(exist_ok=True)
                if dst.parent.is_symlink():
                    raise ValueError("unsafe output directory")
                fd,name=tempfile.mkstemp(prefix=dst.stem+".",suffix=".mov.tmp",dir=dst.parent)
                os.close(fd)
                temps.append((dst,Path(name),prof,scale))
            result = encode_attempt(src,args,encoder,temps)
            if not result.returncode and not result.stderr.strip():
                break
            reason = hardware_problem(result.stderr)
            if not (result.returncode > 0 and requested == "auto" and encoder == VT and reason):
                raise ValueError(result.stderr.strip() or f"FFmpeg exit {result.returncode}")
            if verify.snapshot(src) != before:
                raise ValueError("source changed during hardware attempt")
            for _,tmp,_,_ in temps:
                tmp.unlink()
            temps.clear()
            encoder, fallback = CPU, reason
        for dst,tmp,prof,scale in temps:
            out,output_meta=inspect(tmp)
            if not out.get("nb_frames") or int(out["nb_frames"])<=0:
                raise ValueError(f"no output frames: {tmp}")
            # Full-length source expected unless the operator explicitly requested a cap.
            source_duration=verify.fraction(video.get("duration") or meta.get("format",{}).get("duration"))
            output_duration=verify.fraction(out.get("duration"))
            rate=verify.fraction(video.get("avg_frame_rate"))
            expected=video.get("nb_frames")
            frame_check=not args.max_duration and str(expected).isdigit()
            duration_check=bool(not args.max_duration and source_duration and rate)
            if frame_check and int(out["nb_frames"]) != (
                    int(expected)*(2 if args.deinterlace=="bob" else 1)):
                raise ValueError(f"frame count mismatch: {tmp}")
            if duration_check and (
                    not output_duration or abs(source_duration-output_duration)>2/rate):
                raise ValueError(f"duration mismatch: {tmp}")
            output=manifest.media(dst.relative_to(src.parent).as_posix(),tmp,out,output_meta,verify.digest(tmp))
            validate_streams(source, output, prof, args.deinterlace == "bob")
            # FFprobe reports the CLI's gamma28 transfer as bt470bg.
            expected_tags = (color[0], color[1], "bt470bg" if color[2]=="gamma28" else color[2])
            for field, expected_tag in zip(("color_space","color_primaries","color_transfer"),expected_tags):
                if output["video"][field] != expected_tag:
                    raise ValueError(f"Unexpected or missing output {field}: {tmp}")
            settings=dict(encoder=encoder, requested_encoder=requested, actual_encoder=encoder,
                          fallback_reason=fallback, profile=int(prof), audio="pcm_s16le",
                          threads=args.threads, decoder_threads=args.decoder_threads or args.threads,
                          filter_threads=args.filter_threads or args.threads,
                          color_profile=args.color_profile, color_tags=color, deinterlace=args.deinterlace,
                          filters=video_filter(args.deinterlace,scale,args.color_profile),
                          max_duration=args.max_duration)
            record=manifest.make_record(source,output,settings,frame_check,duration_check)
            records[dst]=manifest.stage(dst,record)
        if verify.snapshot(src) != before:
            raise ValueError("source changed during encode")
        for dst,tmp,_,_ in temps:
            if dst.parent.is_symlink() or dst.is_symlink() or (dst.exists() and not dst.is_file()):
                raise ValueError(f"destination changed: {dst}")
            if manifest.target_stamp(dst,src)!=stamps[dst]:
                raise ValueError(f"manifest changed: {dst}")
            if (verify.snapshot(dst) if dst.exists() else None) != targets[dst]:
                raise ValueError(f"output changed during encode: {dst}")
            publish(tmp,dst,args.overwrite)
            published.append(dst)
            try:
                publish(records[dst],manifest.sidecar(dst),stamps[dst] is not None)
            except (OSError,ValueError) as e:
                raise ValueError(f"published MOV without updated manifest: {dst}: {e}") from e
        reason = f"; fallback: {fallback}" if fallback else ""
        return "success",f"{src} requested={requested} actual={encoder}{reason}"
    except (ValueError,OSError,subprocess.SubprocessError) as e:
        if args.clean_tmp_on_fail:
            for _,tmp,_,_ in temps:
                tmp.unlink(missing_ok=True)
        detail = f"; already published: {published}" if published else ""
        return "failed",f"{src}: {e}{detail}"
    finally:
        for tmp in records.values():
            tmp.unlink(missing_ok=True)


def main(argv=None):
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("verify", "--verify", "pilot"):
        return verify.main(argv[1:], pilot=argv[0] == "pilot")
    if argv and argv[0] == "review":
        import tapeshift_rerender
        return tapeshift_rerender.main(argv[1:])
    if argv and argv[0] == "benchmark":
        import tapeshift_bench
        return tapeshift_bench.main(argv[1:])
    p=parser(); args=p.parse_args(argv)
    if not all(shutil.which(x) for x in ("ffmpeg","ffprobe")):
        p.error("ffmpeg and ffprobe required")
    try:
        files=sources(args)
        if not files:
            raise ValueError("no source files")
        if not args.color_profile:
            selected=input("Color profile [1 MiniDV / 2 Hi8 / 3 PAL]: ").strip()
            args.color_profile={"1":"minidv","2":"hi8","3":"pal"}.get(selected,"minidv")
        args.color_profile=ALIASES.get(args.color_profile,args.color_profile)
        if args.color_profile not in PROFILES:
            raise ValueError("unknown color profile; choose minidv, hi8 or pal")
        # Case-insensitive collisions must fail preflight even on Linux.
        destinations=Counter(str(d).casefold() for f in files for d,*_ in outputs(f))
        if any(n>1 for n in destinations.values()):
            raise ValueError("source names collide in output directories")
        todo = [list(planned(f,args)) for f in files]
        if not args.dry_run and any(todo):
            args.selection = select_encoder(args.encoder)
    except (OSError,ValueError,EOFError,subprocess.SubprocessError) as e:
        p.error(str(e))
    # No directories, report files, or encode subprocesses on dry run.
    started=monotonic(); counts=Counter(); failed=[]; success=[]; messages=[]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        work={pool.submit(encode,f,args):f for f in files}
        for i,future in enumerate(as_completed(work),1):
            status,message=future.result()
            counts[status]+=1
            if status=="failed":
                failed.append(work[future])
            elif status=="success":
                success.append(work[future])
            messages.append(f"{status}: {message}")
            eta=(monotonic()-started)*(len(files)-i)/i
            print(f"[{i}/{len(files)}] {status}: {message} (ETA ~{eta:.0f}s)",flush=True)
    if not args.dry_run:
        args.log_dir.mkdir(parents=True,exist_ok=True)
        stamp=datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
        for name,lines in (("errors",[m for m in messages if m.startswith("failed:")]),
                           ("failed_files",failed),("success_files",success),("encoders",messages)):
            ext="log" if name=="errors" else "txt"
            with (args.log_dir/f"tapeshift_{name}_{stamp}.{ext}").open("x",encoding="utf-8") as log:
                log.writelines(str(x)+"\n" for x in lines)
    print(dict(counts))
    return 1 if failed else 0


if __name__=="__main__":
    sys.exit(main())
