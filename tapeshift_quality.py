"""Private synthetic or explicitly selected SD DV quality checks in isolated scratch."""
import base64
from fractions import Fraction
import html
import json
import math
from pathlib import Path
import shutil
from statistics import mean
import subprocess
from time import perf_counter

import tapeshift as ts

LIMITS = ("Generated SD DV only. Compare encoders within one standard, rate and profile. "
          "Reference is the decoded DV after the same YADIF, scale and 10-bit conversion. "
          "Scores include chroma. PSNR means are arithmetic frame dB means. "
          "Pictures show reference, decoded output and 12× absolute luma error. "
          "The highest-error picture can differ between metrics. FFmpeg is the only decoder tested. "
          "Keep prores_ks as the archival default pending independent capture and NLE review.")


def ff(work, *args):
    proc = subprocess.run(["ffmpeg","-v","error","-nostdin","-xerror",*map(str,args)],
                          cwd=work, capture_output=True, timeout=180)
    if proc.returncode or proc.stderr:
        raise ValueError(proc.stderr.decode(errors="replace")[:600] or "FFmpeg failed")
    return proc.stdout


def fixture(work, pal):
    height, field_rate, fmt = (576,"50","yuv420p") if pal else (480,"60000/1001","yuv411p")
    # Three moving sections at field cadence, woven bottom field first.
    common = f"size=720x{height}:rate={field_rate}:duration=1"
    graph = (f"testsrc2=size=960x{height}:rate={field_rate}:duration=1,"
             f"crop=720:{height}:x='120+120*sin(t*8)':y=0,format=yuv420p[a];"
             f"gradients={common}:c0=black:c1=red:c2=cyan:n=3:seed=7:speed=0.02,"
             "format=yuv420p[b];"
             f"testsrc2={common},eq=brightness=-0.35:contrast=0.45,"
             "noise=alls=18:allf=t+u:all_seed=23,format=yuv420p[c];"
             f"[a][b][c]concat=n=3:v=1:a=0,fps={field_rate},"
             "tinterlace=interleave_bottom,setfield=bff,setdar=4/3")
    src = work/"controlled.avi"
    ff(work,"-f","lavfi","-i",graph,"-f","lavfi","-i","sine=sample_rate=48000:duration=3",
       "-c:v","dvvideo","-pix_fmt",fmt,"-threads","1","-c:a","pcm_s16le","-ac","2",src)
    return src


def pcm(work, path):
    return ff(work,"-i",path,"-map","0:a:0","-c:a","pcm_s32le","-f","hash","-hash","sha256","-").decode().strip()


def scores(path, key):
    values = []
    for line in path.read_text().splitlines():
        fields = dict(pair.split(":",1) for pair in line.split() if ":" in pair)
        if int(fields["n"]) != len(values)+1:
            raise ValueError("Nonsequential quality log")
        value = float(fields[key])
        if not math.isfinite(value) and not (value == math.inf and key=="psnr_avg"):
            raise ValueError("Invalid metric")
        values.append(value)
    return values


def number(value):
    return value if math.isfinite(value) else "infinity"


def statistics(values):
    ordered = sorted(values)
    return dict(mean=number(mean(values)), minimum=number(ordered[0]),
                p05=number(ordered[math.ceil(.05*len(values))-1]),
                median=number(ordered[(len(values)-1)//2]), worst_frame=values.index(ordered[0]))


def measure(work, dst, raw, rate, count, size, source_pcm):
    video, meta = ts.inspect(dst)
    reference = ["-f","rawvideo","-pix_fmt","yuv422p10le","-video_size",size,
                 "-framerate",str(rate),"-i",raw]
    inputs = [*reference,"-i",dst]
    for name in ("psnr","ssim"):
        stats = work/f"{name}.log"
        stats.unlink(missing_ok=True)
        ff(work,*inputs,"-filter_complex",f"[1:v][0:v]{name}=stats_file={name}.log:shortest=1",
           "-an","-f","null","-")
    psnr = scores(work/"psnr.log","psnr_avg")
    ssim = scores(work/"ssim.log","All")
    if len(psnr) != count or len(ssim) != count or int(video["nb_frames"]) != count:
        raise ValueError("Reference and output frame counts disagree")
    probe = subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0","-show_frames",
            "-show_entries","frame=best_effort_timestamp_time,interlaced_frame,top_field_first",
            "-of","json",str(dst)],timeout=120)
    frames = json.loads(probe)["frames"]
    if len(frames) != count:
        raise ValueError("Decoded output count differs from reference")
    cadence = [i for i,f in enumerate(frames)
               if abs(float(f["best_effort_timestamp_time"])-float(i/rate)) > .00001]
    interlaced = [i for i,f in enumerate(frames) if f.get("interlaced_frame")]
    row = dict(psnr=statistics(psnr),ssim=statistics(ssim),
               frames=[dict(frame=i,seconds=float(i/rate),psnr=number(p),ssim=s)
                       for i,(p,s) in enumerate(zip(psnr,ssim))],
               audio_equal=pcm(work,dst)==source_pcm,
               stream=ts.manifest.media(str(dst.resolve()),dst,video,meta,ts.verify.digest(dst)),
               chroma="4:2:2",bit_depth=10, average_bitrate=int(meta["format"]["bit_rate"]),
               reference_frames=count,reference_rate=str(rate),cadence_exceptions=cadence,
               interlaced_frames=interlaced,decoder="FFmpeg")
    pictures = {}
    for i in sorted({row[k]["worst_frame"] for k in ("psnr","ssim")}):
        select = f"select='eq(n,{i})',split"
        graph = (f"[0:v]{select}[ref][a];[1:v]{select}[dst][b];"
                 "[a][b]blend=all_expr='abs(A-B)*12',extractplanes=y,format=yuv422p10le[diff];"
                 "[ref][dst][diff]hstack=3")
        image = ff(work,*inputs,"-filter_complex",graph,"-frames:v","1","-an",
                   "-c:v","png","-f","image2pipe","-")
        if not image.startswith(b"\x89PNG"):
            raise ValueError("Missing comparison picture")
        pictures[i] = base64.b64encode(image).decode()
    return row,pictures


def excerpt(work, path):
    before = ts.verify.snapshot(path)
    video,meta = ts.inspect(path)
    if (video["codec_name"]!="dvvideo" or video["width"]!=720 or video["height"] not in (480,576)
            or len([s for s in meta["streams"] if s["codec_type"]=="audio"]) != 1):
        raise ValueError("Selected quality fixture requires SD DV and one audio track")
    seed = work/"sample.avi"
    ff(work,"-protocol_whitelist","file,pipe","-i",path,"-t","6","-map","0:v:0","-map","0:a:0",
       "-map_metadata","-1","-r:v",str(ts.verify.video_rate(video)),"-c","copy",seed)
    if ts.verify.snapshot(path)!=before:
        raise ValueError("Selected recording changed during sample extraction")
    return seed,video["height"]==576


def run(work, hardware, selected=None):
    results, pictures = [], []
    sample,standard_pal = excerpt(work,selected) if selected else (None,None)
    standards = (standard_pal,) if selected else (False,True)
    for pal in standards:
        standard = "PAL" if pal else "NTSC"
        folder = work/standard
        folder.mkdir()
        seed = sample or fixture(folder,pal)
        video,meta = ts.inspect(seed)
        audio = pcm(folder,seed)
        for mode in ("frame","bob"):
            rate = Fraction(video["avg_frame_rate"]) * (2 if mode=="bob" else 1)
            count = int(video["nb_frames"]) * (2 if mode=="bob" else 1)
            refs = {}
            for _,prof,scale in ts.OUTPUTS:
                size = ("720x576" if pal else "720x480") if prof=="3" else ("640x512" if pal else "640x426")
                raw = folder/f"{mode}-{prof}.yuv"
                filters = ts.video_filter(mode,scale,"pal" if pal else "minidv")
                ff(folder,"-i",seed,"-an","-vf",filters,"-fps_mode","passthrough",
                   "-pix_fmt","yuv422p10le","-f","rawvideo",raw)
                width,height = map(int,size.split("x"))
                if raw.stat().st_size != count*width*height*4:
                    raise ValueError("Unexpected uncompressed reference size")
                refs[prof] = raw,size
            for encoder in ([ts.CPU,ts.VT] if hardware else [ts.CPU]):
                src = folder/f"{mode}-{encoder}.avi"
                shutil.copyfile(seed,src)
                args = ts.parser().parse_args(["--encoder",encoder,"--deinterlace",mode,
                                               "--color-profile","pal" if pal else "minidv"])
                start = perf_counter()
                status, detail = ts.encode(src,args)
                elapsed = perf_counter()-start
                if status!="success":
                    raise ValueError(detail)
                for dst,prof,_ in ts.outputs(src):
                    raw,size = refs[prof]
                    row,images = measure(folder,dst,raw,rate,count,size,audio)
                    row.update(standard=standard,mode=mode,encoder=encoder,dual_export_seconds=elapsed,
                               profile="HQ" if prof=="3" else "Proxy",
                               source=ts.manifest.media(str(seed.resolve()),seed,video,meta,ts.verify.digest(seed)))
                    tags = row["stream"]["video"]
                    expected = "bt470bg" if pal else "smpte170m"
                    row["color_exceptions"] = {key: tags[key] for key in
                        ("color_space","color_transfer","color_primaries") if tags[key] != expected}
                    print(standard, mode, encoder, row["profile"],row["psnr"]["mean"],
                          row["ssim"]["mean"],flush=True)
                    results.append(row)
                    pictures.append(images)
    differences = []
    for a in results:
        if a["encoder"] != ts.CPU:
            continue
        for b in results:
            if b["encoder"] != ts.VT or any(a[k]!=b[k] for k in ("standard","profile","mode")):
                continue
            for key, value in a["stream"]["video"].items():
                if key !="bit_rate" and b["stream"]["video"][key]!=value:
                    differences.append([a["standard"],a["profile"],a["mode"],key,
                                        value,b["stream"]["video"][key]])
    method = LIMITS.replace("Generated SD DV only.", "First six seconds, packet-copy excerpt of selected SD DV.") if selected else LIMITS
    return dict(method=method, selected_source=str(selected.resolve()) if selected else None, hardware_tested=hardware,rows=results,metadata_differences=differences), pictures


def page(report,pictures):
    data = report["quality"]
    out = ['<!doctype html><meta charset=utf-8><title>TapeShift quality</title>'
           '<style>body{margin:3% auto;width:93%;max-width:1300px;font:16px/1.5 system-ui;'
           'background:#12242d;color:#def}img{width:100%}summary{cursor:pointer;color:#6ee7cc}'
           'pre{white-space:pre-wrap}body{overflow-wrap:anywhere}h2{margin-top:2em}</style><h1>DV • ProRes comparison</h1>',
           html.escape(data["method"]),
           ("<p>Selected recording<br><code>"+html.escape(data["selected_source"])+"</code></p>"
            if data.get("selected_source") else ""), "<h2>Metadata differences</h2>",
           "<pre>"+html.escape(json.dumps(data["metadata_differences"],indent=2))+"</pre>"]
    for r,images in zip(data["rows"],pictures):
        out.append("<h2>"+html.escape(" · ".join(r[k] for k in ("standard","mode","profile","encoder")))+"</h2>")
        out.append("<p>Temporary test input and output</p><pre>" +
                   html.escape(r["source"]["path"]+"\n"+r["stream"]["path"])+"</pre>")
        for k in ("psnr","ssim"):
            out.append(f'<p>{k.upper()} · ' + html.escape(str(r[k])) + '</p>')
        out.append(f'<p>Equal PCM {r["audio_equal"]} · {len(r["frames"])} frames · '
                   f'{r["stream"]["bytes"]:,} bytes</p>')
        for i,image in images.items():
            out.append(f'<p>Frame {i} · {r["frames"][i]["seconds"]:.6f} s · Reference / output / error</p>'
                       f'<img alt="Comparison" src="data:image/png;base64,{image}">')
        out.append("<details><summary>Stream and frame measurements</summary><pre>"+
                   html.escape(json.dumps(r,indent=2))+"</pre></details>")
    return "".join(out)
