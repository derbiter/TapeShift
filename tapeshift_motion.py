"""Authorize reads and publish opaque private, content-addressed review assets."""
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from time import monotonic, time_ns

from tapeshift_av import FORMATS, MAX_WORK, movie
from tapeshift_guide import questions
from tapeshift_paths import absolute_report
from tapeshift_windows import plan, unavailable

MAX_CLIPS = 24
RENDERER = "tapeshift.av/1"
FOLDER = "tapeshift-av"
LIMIT = 512 << 20
ASSET = re.compile(r"[0-9a-f]{64}\.(?:mp4|png)")


def _stamp(fd):
    s = os.fstat(fd)
    if not stat.S_ISREG(s.st_mode):
        raise ValueError("Not a regular recording")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


@contextmanager
def _recording(path, roots):
    """Walk from a selected directory, refusing links even if an entry is swapped."""
    if ".." in path.parts or path.suffix.lower() not in FORMATS:
        raise ValueError("Unsupported media path")
    root = next((r for r in roots if r in path.parents), None)
    if root is None:
        raise ValueError("Outside selected media folders")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = None
        # Pin every ancestor, including the selected root, so a swapped
        # parent cannot redirect a later descriptor open.
        for component in path.parts[:-1]:
            parent = os.open(component, flags | os.O_DIRECTORY, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=parent)
        stack.callback(os.close, fd)
        _stamp(fd)
        yield fd


def _verify(fd, clip, checked):
    stamp = _stamp(fd)
    path = clip["path"]
    if path in checked:
        if stamp != checked[path]:
            raise ValueError("Recording changed during review")
        return
    if stamp[2] != clip["bytes"] or not re.fullmatch("[0-9a-f]{64}", clip.get("sha256") or ""):
        raise ValueError("Size changed or scan hash missing")
    digest = hashlib.sha256()
    while chunk := os.read(fd, 4 << 20):
        digest.update(chunk)
    if digest.hexdigest() != clip["sha256"] or _stamp(fd) != stamp:
        raise ValueError("Recording no longer matches saved scan")
    checked[path] = stamp
    os.lseek(fd, 0, os.SEEK_SET)


def options(parser, saved=False):
    parser.add_argument("--av-previews",action="store_true",help="prepare private motion and audio excerpts")
    parser.add_argument("--av-max-mib",type=int,default=96,metavar="MIB",help="media budget per page (1–512)")
    parser.add_argument("--item",type=int,action="append",default=[],help="only this review item (1-based, repeatable)")
    parser.add_argument("--context",type=int,default=2,metavar="SECONDS",help="context per side (2–5)")
    if saved:
        parser.add_argument("--previews",type=int,default=MAX_CLIPS,metavar="N",help="maximum excerpts (0–24, default 24)")
        parser.add_argument("--no-cache",action="store_true",help="skip saved playback cache")


def validate(parser,args):
    if not 1 <= args.av_max_mib <= 512 or not 2 <= args.context <= 5 or any(i<1 for i in args.item):
        parser.error("Choose 1–512 MiB, 2–5 seconds of context and positive item numbers")
    if not args.av_previews and (args.item or args.context != 2):
        parser.error("--item and --context require --av-previews")


def _hash(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def _identity(report):
    # Legacy receipts contain only screen positions. They are safe to
    # reopen only when *every* pair and its presentation order agree.
    queue = [[q["pair"],[f["path"] for f in q["files"]]] for q in questions(absolute_report(report))]
    return _hash([{k:v for k,v in report.items() if k != "previews"},queue])


def _keys(report, cards):
    """New receipts survive independent --item runs and reordered queues."""
    scan = _hash({k:v for k,v in report.items() if k != "previews"})
    return {i:_hash(["pair/v1",scan,q["pair"],[f["path"] for f in q["files"]]])
            for i,q in enumerate(cards) if q["pair"] is not None}


def _private(path):
    path.mkdir(mode=0o700,exist_ok=True)
    if path.is_symlink() or path.resolve(strict=True) != path or path.stat().st_mode & 0o077:
        raise ValueError("Unsafe playback folder. Choose a private local destination.")
    return path


def _write(path, data):
    # A complete immutable file becomes visible in one operation. Never
    # truncate a previous review, even after interruption or competing jobs.
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name,path)


def _read(path, cap):
    if path.parent.is_symlink() or path.parent.resolve(strict=True) != path.parent:
        raise ValueError("Unsafe asset folder")
    with os.fdopen(os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),"rb") as f:
        stamp = _stamp(f.fileno())
        if not 0 < stamp[2] <= cap or os.fstat(f.fileno()).st_nlink != 1:
            raise ValueError("Unsafe asset size or link")
        data = f.read(cap+1)
        if len(data) != stamp[2] or stamp != _stamp(f.fileno()):
            raise ValueError("Asset changed while reading")
        return data


def _asset(folder, name):
    if not isinstance(name,str) or not ASSET.fullmatch(name):
        raise ValueError("Invalid local asset reference")
    data = _read(folder/name,12 << 20)
    if hashlib.sha256(data).hexdigest() != name[:64]:
        raise ValueError("Damaged preview asset")
    return data


def _names(sample):
    if sample["picture"]:
        yield sample["picture"]
    for t in sample["tracks"]:
        yield t["file"]
    for still in sample["stills"]:
        yield from still["images"]


def _receipt(folder,key,value):
    body = dict(version=RENDERER,key=key,value=value)
    data = json.dumps(body,separators=(",",":"),allow_nan=False).encode()
    # Repeated enrichment with unchanged selections should not grow the index.
    digest = hashlib.sha256(data).hexdigest()
    latest = max(folder.glob(f"{key}-*.json"),default=None)
    if latest and latest.name.endswith("-"+digest+".json"):
        try:
            if _read(latest,8 << 20) == data:
                return
        except (OSError,ValueError):
            pass
    _write(folder/f"{key}-{time_ns()}-{digest}.json",data)


def _load(folder,key):
    """Read only bounded, local receipts. Never import paths or markup from a page."""
    if not folder.is_dir() or folder.is_symlink() or folder.resolve() != folder:
        return
    for path in sorted(folder.glob(f"{key}-*.json"),reverse=True)[:8]:
        try:
            data = _read(path,8 << 20)
            if not path.name.endswith("-"+hashlib.sha256(data).hexdigest()+".json"):
                continue
            body = json.loads(data)
            if body["version"] == RENDERER and body["key"] == key:
                yield body["value"]
        except (OSError,ValueError,TypeError,KeyError,RecursionError):
            continue


def restore(report, directory, budget=96, limit=MAX_CLIPS):
    """Reopen with no FFmpeg or media access. Missing copies fall back to stills."""
    folder = directory/FOLDER
    if not folder.is_dir() or folder.is_symlink() or folder.resolve() != folder:
        return {}
    view = absolute_report(report)
    cards = questions(view)
    clips = {c["path"]:c for c in view["clips"]}
    legacy = next((r for r in _load(folder,_identity(report)) if isinstance(r,dict)),{})
    entries,queue = {},[]
    for index,key in _keys(report,cards).items():
        try:
            if unavailable(cards[index],view,clips):
                continue
            entry = next(_load(folder,key),legacy.get(str(index)))
            if not isinstance(entry,dict) or not isinstance(entry.get("samples"),list) or not entry["samples"]:
                continue
            entries[index] = dict(samples=[],folder=FOLDER)
            queue.extend((rank,index,sample) for rank,sample in enumerate(entry["samples"][:6]))
        except (KeyError,ValueError,TypeError,AttributeError,IndexError,ArithmeticError):
            continue
    total = count = 0
    seen = set()
    # Share the page budget across questions before adding second excerpts.
    for rank,index,sample in sorted(queue,key=lambda t:t[:2]):
        current = entries[index]
        if count >= limit:
            current["notice"] = ("Playback limit reached. Reopen with a higher --previews count (up to 24)."
                                 if limit < MAX_CLIPS else
                                 f"Only 24 excerpts fit on a page. Use --item {index+1} for a focused review.")
            continue
        try:
            names = set(_names(sample))
            if not names:
                raise ValueError("Empty sample")
            size = sum(len(_asset(folder,name)) for name in names-seen)
        except (KeyError,OSError,ValueError,TypeError):
            current["notice"] = "Saved playback is missing or damaged. Rebuild this excerpt with the archive connected."
            continue
        if total+size > budget << 20:
            current["notice"] = "Playback size budget reached. Increase --av-max-mib or select fewer items."
            continue
        seen.update(names)
        total += size
        count += 1
        current["samples"].append(sample)
    return entries


def _cached(folders,key):
    for folder in folders:
        for sample in _load(folder,key):
            try:
                assets = {name:_asset(folder,name) for name in set(_names(sample))}
                if assets:
                    return sample,assets
            except (KeyError,TypeError,ValueError,OSError):
                continue
    return None


def _key(pair,w,tool):
    inputs = [[c["sha256"],c.get("audio",[]),c.get("streams",[])] for c in pair]
    return _hash([RENDERER,tool,inputs,w.starts,w.frames,str(w.rate),
                  w.marks if w.kind=="Picture" and w.total<=5 else []])


def _publish(folder,assets,used,remaining):
    size = sum(len(data) for name,data in assets.items() if name not in used)
    if size > remaining:
        raise ValueError("Playback size budget reached. Increase --av-max-mib or select fewer items")
    for name,data in assets.items():
        if name in used:
            continue
        try:
            _write(folder/name,data)
        except FileExistsError:
            _asset(folder,name)
    used.update(assets)
    return size


def notices(report, reason):
    """Keep missing playback explicit without adding a player or touching media."""
    view = absolute_report(report)
    clips = {c["path"]:c for c in view["clips"]}
    result = {}
    for index,item in enumerate(questions(view)):
        if len(item["files"]) != 2:
            continue
        try:
            message = unavailable(item,view,clips) or reason
        except (ValueError,KeyError,TypeError,ArithmeticError,IndexError):
            message = "Timing is uncertain. Inspect the recordings separately."
        result[index] = dict(samples=[],notice=message)
    return result


def _schedule(report,clips,cards,items,context,result):
    queue = []
    for index,item in enumerate(cards):
        if len(item["files"]) != 2:
            continue
        entry = result[index] = dict(samples=[])
        try:
            reason = unavailable(item,report,clips)
            if reason:
                entry["notice"] = reason
                continue
            if items and index+1 not in items:
                entry["notice"] = f"Playback was requested for other items. Include --item {index+1} to preview this comparison."
                continue
            windows = plan(item,report,clips,context)
            if not windows:
                entry["notice"] = "No reliable synchronized range was found. Inspect the recordings separately."
                continue
            pair = [clips[f["path"]] for f in item["files"]]
            for rank,w in enumerate(windows):
                queue.append((rank,index,pair,w))
        except (ValueError,KeyError,TypeError,ArithmeticError,IndexError):
            entry["notice"] = "Uncertain timing. Inspect the original recordings independently."
    # Give each pair one turn before returning for more windows.
    return sorted(queue,key=lambda t:t[:2])


def _reason(exc):
    if isinstance(exc,subprocess.TimeoutExpired):
        return "Preview decoding ran out of time"
    if isinstance(exc,FileNotFoundError):
        return ("FFmpeg or FFprobe is missing" if exc.filename in ("ffmpeg","ffprobe")
                else "Recording unavailable. Reconnect the archive and check the selected media folders")
    if isinstance(exc,PermissionError):
        return "Access denied. Check permissions for the recordings and review folder"
    if isinstance(exc,subprocess.SubprocessError):
        return "FFmpeg could not decode or encode this excerpt"
    if type(exc) is ValueError:
        return str(exc).rstrip(".")
    return "Could not read the recording or save playback"


def build(report, roots, directory, limit, *, budget=96, items=(), context=2,
          cache=True, workspace=None):
    """Verify content before cache lookup and fail closed on changes or disconnects."""
    if not roots or not 1 <= limit <= MAX_CLIPS or not 1 <= budget <= 512:
        raise ValueError("Choose media folders and a valid playback budget")
    if shutil.disk_usage(directory).free < MAX_WORK+(budget << 20)+(64 << 20):
        raise ValueError("Insufficient workspace for private previews")
    started = monotonic()
    saved = report
    report = absolute_report(report)
    clips = {c["path"]:c for c in report["clips"]}
    if len(clips) != len(report["clips"]):
        raise ValueError("Ambiguous recording paths in scan")
    cards = questions(report)
    result,checked,used,failed = {},{},set(),set()
    queue = _schedule(report,clips,cards,items,context,result)
    if not queue:
        return result
    folder = (_private(directory/FOLDER) if cache else
              Path(tempfile.mkdtemp(dir=directory,prefix="av-")))
    folders = [folder]
    if cache and workspace and workspace != directory:
        folders.append(workspace/FOLDER)
    tool = subprocess.check_output(["ffmpeg","-version"],timeout=15).decode().splitlines()[0]
    encoders = subprocess.check_output(["ffmpeg","-hide_banner","-encoders"],timeout=15)
    if b" libx264 " not in encoders or b" aac " not in encoders:
        raise ValueError("Playback needs FFmpeg with libx264 and AAC")
    attempts = hits = size = 0
    for rank,index,pair,w in queue:
        entry = result[index]
        entry["folder"] = folder.name
        if index in failed:
            continue
        if attempts >= limit:
            entry["notice"] = (f"Playback limit reached. Use --item {index+1} to focus on this comparison."
                               if not entry["samples"] else "Playback limit reached. Additional excerpts were omitted.")
            continue
        try:
            with ExitStack() as stack:
                fds = [stack.enter_context(_recording(Path(c["path"]),roots)) for c in pair]
                if len({_stamp(fd)[:2] for fd in fds}) != len(fds):
                    raise ValueError("Ambiguous paths refer to the same recording")
                for fd,c in zip(fds,pair):
                    if c["path"] not in checked:
                        print(f"Checking SHA-256 · {c['path']}",file=sys.stderr,flush=True)
                    _verify(fd,c,checked)
                attempts += 1
                print(f"Excerpt {attempts}/{limit} · item {index+1} · {w.kind}",file=sys.stderr,flush=True)
                key = _key(pair,w,tool)
                hit = _cached(folders,key) if cache else None
                if hit:
                    sample,assets = hit
                    hits += 1
                else:
                    with tempfile.TemporaryDirectory(dir=directory,prefix="motion-") as work:
                        sample,paths = movie(Path(work),fds,pair,w)
                        assets = {name:p.read_bytes() for name,p in paths.items()}
                for fd,c in zip(fds,pair):
                    _verify(fd,c,checked)
                size += _publish(folder,assets,used,(budget << 20)-size)
                if cache and not hit:
                    _receipt(folder,key,sample)
                entry["samples"].append(dict(sample,starts=w.starts,frames=w.frames,rate=float(w.rate),
                                              marks=w.marks,cue=w.cue,label=w.label,kind=w.kind,
                                              total=w.total,event=w.event))
        except (OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError,IndexError,ArithmeticError) as exc:
            reason = _reason(exc)
            entry["notice"] = f"Playback unavailable. {reason}."
            print(f"Item {index+1} · {reason}",file=sys.stderr)
            failed.add(index)
    for name,stamp in checked.items():
        with _recording(Path(name),roots) as fd:
            if _stamp(fd) != stamp:
                raise ValueError("Media changed before playback publication")
    if cache and any(e["samples"] for e in result.values()):
        for index,key in _keys(saved,cards).items():
            if result.get(index,{}).get("samples"):
                _receipt(folder,key,result[index])
    print(f"Playback · {size:,} media bytes · {hits} cache hits · {monotonic()-started:.2f} s",file=sys.stderr)
    return result


def prepare(report,roots,directory,args,workspace=None):
    if args.previews == 0:
        return notices(report,"Previews were disabled with --previews 0.")
    if not args.av_previews:
        return {}
    try:
        return build(report,roots,directory,min(args.previews,MAX_CLIPS),budget=args.av_max_mib,
                     items=args.item,context=args.context,cache=not args.no_cache,workspace=workspace)
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        message = f"Playback unavailable. {_reason(exc)}."
        print(message,"Retaining the evidence-only review.",file=sys.stderr)
        return notices(report,message)
