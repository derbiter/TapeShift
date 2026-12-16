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

from tapeshift_av import FORMATS, MAX_TRACKS, MAX_WORK, movie
from tapeshift_guide import questions
from tapeshift_paths import absolute_report
from tapeshift_windows import plan, unavailable
from tapeshift_solo import is_solo, solo_movie, solo_plan, solo_unavailable

RENDERER = "tapeshift.av/1"
FOLDER = "tapeshift-av"
ASSET = re.compile(r"[0-9a-f]{64}\.(?:mp4|png|wav)")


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
        parser.add_argument("--previews",type=int,metavar="N",
                            help="optional excerpt count limit in addition to the size budget. Set 0 to disable playback and stills")
        parser.add_argument("--no-cache",action="store_true",help="skip saved playback cache")


def validate(parser,args):
    if args.previews is not None and args.previews < 0:
        parser.error("--previews must be zero or greater")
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
    clips = {c["path"]:c for c in absolute_report(report)["clips"]}
    keys = {}
    for i,q in enumerate(cards):
        solo = is_solo(q,clips)
        if q["pair"] is not None or solo:
            keys[i] = _hash(["solo/v1" if solo else "pair/v1",scan,q["pair"],[f["path"] for f in q["files"]]])
    return keys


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


def _names(sample, solo=False):
    """Receipts cannot substitute a solo WAV for paired video, or vice versa."""
    if solo:
        names = [sample["solo"]]
        if any(k in sample for k in ("picture","tracks","stills")):
            raise ValueError("Unexpected video in audio excerpt")
    else:
        if "solo" in sample:
            raise ValueError("Unexpected solo playback in paired excerpt")
        # The renderer emits at most five changed frames plus each one's
        # neighbors, and up to MAX_TRACKS audio streams on either side.
        if (len(sample["tracks"]) > 2*MAX_TRACKS or len(sample["stills"]) > 15 or
                any(len(s["images"]) != 2 for s in sample["stills"])):
            raise ValueError("Invalid cached playback dimensions")
        names = [sample["picture"]] if sample["picture"] else []
        names.extend(t["file"] for t in sample["tracks"])
        names.extend(name for still in sample["stills"] for name in still["images"])
    if not names or any(not isinstance(n,str) or not ASSET.fullmatch(n) or
                        n.endswith(".wav") != solo for n in names):
        raise ValueError("Invalid playback asset")
    return set(names)


def _assets(folder,names):
    """Apply the same per-window memory bound to cached and newly rendered assets."""
    result, size = {}, 0
    for name in names:
        data = _asset(folder,name)
        size += len(data)
        if size > MAX_WORK:
            raise ValueError("Cached excerpt exceeds playback workspace")
        result[name] = data
    return result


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


class _Page:
    """Apply the same fair, whole-excerpt fit rule online and offline."""
    def __init__(self,budget,limit):
        self.remaining = budget << 20
        self.limit = limit
        self.count = 0
        self.seen = set()

    def full(self,entry):
        if self.limit is not None and self.count >= self.limit:
            entry["notice"] = "Playback count limit reached. Remove --previews or request more excerpts."
        elif self.remaining <= 0:
            entry["notice"] = "Playback stopped at the size budget. Increase --av-max-mib or select fewer items."
        else:
            return False
        return True

    def add(self,entry,sample,assets,folder=None):
        fresh = assets.keys() - self.seen
        size = sum(len(assets[n]) for n in fresh)
        if size > self.remaining:
            # The next complete window would not fit. Do not keep hashing
            # and encoding a long archive hoping to find a smaller window.
            self.remaining = 0
            self.full(entry)
            return False
        if folder is not None:
            for name in fresh:
                try:
                    _write(folder/name,assets[name])
                except FileExistsError:
                    _asset(folder,name)
        self.seen.update(fresh)
        self.remaining -= size
        self.count += 1
        entry["bytes"] += size
        entry["samples"].append(sample)
        return True


def _finish(entries):
    for entry in entries.values():
        # Legacy receipts know how many samples were saved, but not how
        # many had been requested. Never infer additional missing excerpts.
        known = entry.get("planned",entry.get("saved",0))
        entry["omitted"] = known-len(entry["samples"])
        if entry["omitted"] and not entry.get("notice"):
            entry["notice"] = "Some planned playback was not saved. Reconnect the archive to create more excerpts."
    return entries


def _reason_unavailable(item,report,clips):
    return solo_unavailable(item,clips) if is_solo(item,clips) else unavailable(item,report,clips)


def restore(report, directory, budget=96, limit=None):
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
            if _reason_unavailable(cards[index],view,clips):
                continue
            solo = len(cards[index]["files"]) == 1
            entry = next(_load(folder,key),None if solo else legacy.get(str(index)))
            if not isinstance(entry,dict) or not isinstance(entry.get("samples"),list) or not entry["samples"]:
                continue
            samples = entry["samples"][:6]
            current = entries[index] = dict(samples=[],folder=FOLDER,saved=len(samples),bytes=0)
            planned = entry.get("planned")
            if type(planned) is int and len(samples) <= planned <= 6:
                current["planned"] = planned
            queue.extend((rank,index,sample,solo) for rank,sample in enumerate(samples))
        except (KeyError,ValueError,TypeError,AttributeError,IndexError,ArithmeticError):
            continue
    page = _Page(budget,limit)
    for rank,index,sample,solo in sorted(queue,key=lambda t:t[:2]):
        current = entries[index]
        if page.full(current):
            continue
        try:
            if solo and (not 1 <= sample["rate"] <= 120 or not 0 <= sample["cue"] < sample["frames"]
                         or len(sample["starts"]) != 1 or type(sample["starts"][0]) is not int
                         or not all(isinstance(n,str) for n in sample["notes"])):
                raise ValueError("Invalid audio timing or notes")
            assets = _assets(folder,_names(sample,solo)-page.seen)
            page.add(current,sample,assets)
        except (KeyError,OSError,ValueError,TypeError):
            current["notice"] = "Saved playback is missing or damaged. Rebuild this excerpt with the archive connected."
    return _finish(entries)


def _cached(folders,key,solo=False):
    for folder in folders:
        for sample in _load(folder,key):
            try:
                assets = _assets(folder,_names(sample,solo))
                if assets:
                    return sample,assets
            except (KeyError,TypeError,ValueError,OSError):
                continue
    return None


def _key(pair,w,tool):
    inputs = [[c["sha256"],c.get("audio",[]),c.get("streams",[])] for c in pair]
    if len(pair)==1:
        return _hash([RENDERER,"solo/v1",tool,inputs,w.starts,w.frames,str(w.rate),w.marks])
    return _hash([RENDERER,tool,inputs,w.starts,w.frames,str(w.rate),
                  w.marks if w.kind=="Picture" and w.total<=5 else []])


def notices(report, reason):
    """Keep missing playback explicit without adding a player or touching media."""
    view = absolute_report(report)
    clips = {c["path"]:c for c in view["clips"]}
    result = {}
    for index,item in enumerate(questions(view)):
        if len(item["files"]) != 2 and not is_solo(item,clips):
            continue
        try:
            message = _reason_unavailable(item,view,clips) or reason
        except (ValueError,KeyError,TypeError,ArithmeticError,IndexError):
            message = "Timing is uncertain. Inspect the recordings separately."
        result[index] = dict(samples=[],notice=message)
    return result


def _schedule(report,clips,cards,items,context,result):
    queue = []
    for index,item in enumerate(cards):
        if len(item["files"]) != 2 and not is_solo(item,clips):
            continue
        entry = result[index] = dict(samples=[],bytes=0,planned=0)
        try:
            reason = _reason_unavailable(item,report,clips)
            if reason:
                entry["notice"] = reason
                continue
            if items and index+1 not in items:
                entry["notice"] = f"Playback was requested for other items. Include --item {index+1} to preview this comparison."
                continue
            windows = (solo_plan(item,clips,context) if len(item["files"]) == 1 else
                       plan(item,report,clips,context))
            entry["planned"] = len(windows)
            if not windows:
                pair = report["pairs"][item["pair"]] if item["pair"] is not None else {}
                if any(e.get("mapping")=="unequal gaps" for e in pair.get("recovery_review",[])):
                    entry["notice"] = "The gaps have different lengths. Playing them in sync would be misleading."
                else:
                    entry["notice"] = "No reliable synchronized range was found. Inspect the recordings separately."
                continue
            pair = [clips[f["path"]] for f in item["files"]]
            for rank,w in enumerate(windows):
                queue.append((rank,index,pair,w))
        except (ValueError,KeyError,TypeError,ArithmeticError,IndexError):
            entry["notice"] = "Uncertain timing. Inspect the original recordings independently."
    # Give each review item one turn before returning for more windows.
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


def _save_selection(folder,key,entry):
    """A smaller page must not replace a fuller, compatible offline receipt."""
    samples = entry["samples"]
    if len(samples) < entry["planned"]:
        old = next(_load(folder,key),None)
        if isinstance(old,dict) and isinstance(old.get("samples"),list):
            prior = old["samples"]
            if (len(samples) < len(prior) <= entry["planned"]
                    and _hash(prior[:len(samples)]) == _hash(samples)):
                return
    # Page-specific stats and notices are recomputed on reopen.
    _receipt(folder,key,dict(samples=samples,planned=entry["planned"]))


def usage(entries,budget):
    count = sum(len(e["samples"]) for e in entries.values())
    used = sum(e.get("bytes",0) for e in entries.values())
    omitted = sum(e.get("omitted",0) for e in entries.values())
    label = f"{count} playback excerpt{'s' if count!=1 else ''}"
    if omitted:
        label += f" · {omitted} omitted"
    return f"{label} · {used/(1<<20):.1f} of {budget} MiB"


def build(report, roots, directory, limit=None, *, budget=96, items=(), context=2,
          cache=True, workspace=None):
    """Verify content before cache lookup and fail closed on changes or disconnects."""
    if not roots or (limit is not None and limit < 1) or not 1 <= budget <= 512:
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
    result,checked,failed = {},{},set()
    queue = _schedule(report,clips,cards,items,context,result)
    if not queue:
        return _finish(result)
    folder = (_private(directory/FOLDER) if cache else
              Path(tempfile.mkdtemp(dir=directory,prefix="av-")))
    folders = [folder]
    if cache and workspace and workspace != directory:
        folders.append(workspace/FOLDER)
    tool = subprocess.check_output(["ffmpeg","-version"],timeout=15).decode().splitlines()[0]
    page = _Page(budget,limit)
    video_ok = None
    attempts = hits = 0
    for rank,index,pair,w in queue:
        entry = result[index]
        entry["folder"] = folder.name
        if index in failed or page.full(entry):
            continue
        solo = len(pair) == 1
        try:
            if not solo and video_ok is None:
                encoders = subprocess.check_output(["ffmpeg","-hide_banner","-encoders"],timeout=15)
                video_ok = b" libx264 " in encoders and b" aac " in encoders
            if not solo and not video_ok:
                raise ValueError("Paired playback needs FFmpeg with libx264 and AAC")
            with ExitStack() as stack:
                fds = [stack.enter_context(_recording(Path(c["path"]),roots)) for c in pair]
                if len({_stamp(fd)[:2] for fd in fds}) != len(fds):
                    raise ValueError("Ambiguous paths refer to the same recording")
                for fd,c in zip(fds,pair):
                    if c["path"] not in checked:
                        print(f"Checking SHA-256 · {c['path']}",file=sys.stderr,flush=True)
                    _verify(fd,c,checked)
                attempts += 1
                print(f"Excerpt {attempts}/{len(queue)} · item {index+1} · {w.kind}",file=sys.stderr,flush=True)
                key = _key(pair,w,tool)
                hit = _cached(folders,key,solo) if cache else None
                if hit:
                    sample,assets = hit
                    hits += 1
                else:
                    with tempfile.TemporaryDirectory(dir=directory,prefix="motion-") as work:
                        render = solo_movie if solo else movie
                        sample,paths = render(Path(work),fds,pair,w)
                        assets = {name:paths[name].read_bytes() for name in _names(sample,solo)}
                for fd,c in zip(fds,pair):
                    _verify(fd,c,checked)
                display = dict(sample,starts=w.starts,frames=w.frames,rate=float(w.rate),
                               marks=w.marks,cue=w.cue,label=w.label,kind=w.kind,total=w.total,event=w.event)
                if page.add(entry,display,assets,folder) and cache and not hit:
                    _receipt(folder,key,sample)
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
                _save_selection(folder,key,result[index])
    _finish(result)
    print(f"{usage(result,budget)} · {hits} cache hits · {monotonic()-started:.2f} s",file=sys.stderr)
    return result


def prepare(report,roots,directory,args,workspace=None):
    if args.previews == 0:
        return notices(report,"Previews were disabled with --previews 0.")
    if not args.av_previews:
        return {}
    try:
        return build(report,roots,directory,args.previews,budget=args.av_max_mib,
                     items=args.item,context=args.context,cache=not args.no_cache,workspace=workspace)
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        message = f"Playback unavailable. {_reason(exc)}."
        print(message,"Retaining the evidence-only review.",file=sys.stderr)
        return notices(report,message)
