"""Rebuild an offline review from a saved TapeShift audit, without a media scan."""
import argparse
import base64
from datetime import datetime
from fractions import Fraction
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from tapeshift_paths import absolute_report
from tapeshift_groups import eligible
from tapeshift_guide import brief
from tapeshift_pilot import default_output
import tapeshift_qc as qc


def _jpeg(value):
    """Accept bounded, canonical base64 for a single baseline JPEG thumbnail."""
    if not value or len(value) > 2_000_000:
        return False
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:
        return False
    if (base64.b64encode(data).decode() != value or not data.startswith(b"\xff\xd8")
            or not data.endswith(b"\xff\xd9")):
        return False
    pos = 2
    markers = set()
    while pos + 4 < len(data) and data[pos] == 255:
        marker = data[pos+1]
        size = int.from_bytes(data[pos+2:pos+4], "big")
        if size < 2 or pos + size + 2 >= len(data) - 2:
            return False
        if marker == 0xC0:
            height = int.from_bytes(data[pos+5:pos+7], "big")
            width = int.from_bytes(data[pos+7:pos+9], "big")
            if (marker in markers or size < 11 or data[pos+4] != 8 or
                    not (0 < width <= 1024 and 0 < height <= 576)):
                return False
        if marker == 0xDA:
            payload = data[pos+size+2:-2]
            return (size >= 8 and {0xC0, 0xC4, 0xDB} <= markers and
                    not re.search(rb"\xff(?![\x00\xd0-\xd7])", payload))
        if marker not in (0xDB, 0xC0, 0xC4, 0xDD, 0xFE) and not 0xE0 <= marker <= 0xEF:
            return False
        markers.add(marker)
        pos += size + 2
    return False


class _Images(HTMLParser):
    """Extract only data JPEGs. Never copy markup, URLs or captions."""
    def __init__(self):
        super().__init__()
        self.images = {}
        self.bindings = []
        self.roots, self.evidence = set(), set()
        self.tag = self.caption = self.pending = None

    def handle_starttag(self, tag, attrs):
        self.tag = tag
        if tag == "figure":
            self.caption = self.pending = None
        a = dict(attrs)
        if tag == "meta" and a.get("name") == "tapeshift-report":
            self.bindings.append(a.get("content"))
        if tag != "img" or len(a) != len(attrs) or len(self.images) >= qc.MAX_PREVIEWS * 2:
            return
        prefix = "data:image/jpeg;base64,"
        src = a.get("src") or ""
        if not src.startswith(prefix):
            return
        modern = "data-review-path" in a or "data-review-frame" in a
        if modern:
            name, frame = a.get("data-review-path"), a.get("data-review-frame")
        else:
            name, _, frame = (a.get("alt") or "").rpartition(" · frame ")
        if not name or not re.fullmatch("[0-9]{1,12}", frame or ""):
            return
        value = src[len(prefix):]
        if _jpeg(value):
            if modern:
                self._store((True, name, int(frame)), value)
            else:
                self.pending = (name, int(frame), value)

    def _store(self, key, value):
        if self.images.setdefault(key, value) != value:
            self.images[key] = None  # Conflicting copies cannot identify a frame.

    def handle_endtag(self, tag):
        self.tag = None
        if tag == "figure":
            self.caption = self.pending = None

    def handle_data(self, text):
        if self.bindings:
            return
        if self.tag == "code":
            self.roots.add(text)
        elif self.tag == "pre":
            self.evidence.add(hashlib.sha256(text.encode()).digest())
        elif self.tag == "figcaption":
            self.caption = text
        elif self.tag == "b" and self.pending:
            name, frame, value = self.pending
            if self.caption == name and text == f"Frame {frame}":
                self._store((False, name, frame), value)
            self.pending = None


def _legacy_selections(report, clips):
    # Older reports used the start of each mismatch, including cross-format
    # pixel changes which the current selection algorithm may omit.
    for number, pair in enumerate(report["pairs"]):
        if not eligible(pair,clips) or pair.get("type") == "multiple matching regions":
            continue
        visual = pair.get("perceptual_mismatch_frames")
        ranges = visual or pair.get("mismatch_frames", [])
        if not ranges:
            continue
        rate = Fraction(pair.get("comparison_rate") or clips[pair["a"]]["rate"])
        for start, _ in ranges[:qc.MAX_PREVIEWS]:
            views = []
            for side in "ab":
                name = pair[side]
                fps = Fraction(clips[name]["rate"])
                frame = pair[side + "_start"] + start * int(fps / rate)
                views.append(dict(path=name, frame=frame, seconds=float(frame / fps)))
            yield dict(reason="Visual difference" if visual else "Pixel hash difference",
                       pair=number, views=views)


def _reuse(path, report):
    if path.name != "report.json":
        return []
    page = path.with_name("report.html")
    if page.is_symlink() or not page.is_file() or page.stat().st_size > 128 * 1024 * 1024:
        return []
    parser = _Images()
    parser.feed(page.read_text(encoding="utf-8"))
    parser.close()
    modern = bool(parser.bindings)
    if modern:
        payload = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
        if parser.bindings != [hashlib.sha256(payload).hexdigest()]:
            return []
        report = absolute_report(report)  # Modern markup displays absolute names even for schema 3.
    elif report["root"] not in parser.roots:
        return []

    clips = {c["path"]: c for c in report["clips"]}
    choices = qc._selections(report, clips, qc.MAX_PREVIEWS)
    if not modern:
        from itertools import chain
        choices = chain(choices, _legacy_selections(report, clips))
    samples, seen = [], set()
    for preview in choices:
        views = preview["views"]
        key = tuple(sorted((v["path"], v["frame"]) for v in views))
        if key in seen or not any((modern, name, frame) in parser.images for name, frame in key):
            continue
        if not modern:
            # Legacy pages lack a digest. Require the exact corresponding evidence.
            pair = preview["pair"]
            evidence = report["pairs"][pair] if pair is not None else clips[views[0]["path"]]["dv"]
            body = json.dumps(evidence, ensure_ascii=False, indent=2)
            if hashlib.sha256(body.encode()).digest() not in parser.evidence:
                continue
        for v in views:
            name, frame = v["path"], v["frame"]
            image = parser.images.get((modern, name, frame))
            if not image or not 0 <= frame < clips[name]["frames"]:
                continue
            v["jpeg"] = image
        if any(v.get("jpeg") for v in views):
            samples.append(preview)
            seen.add(key)
            if len(samples) >= qc.MAX_PREVIEWS:
                break
    return samples


def _reports(path):
    if path.is_symlink():
        raise ValueError("Choose a direct report file or audit directory")
    if path.is_file() and path.suffix.lower() == ".json":
        return [path]
    if not path.is_dir():
        return []
    paths = [path / "report.json"]
    paths.extend(d / "report.json" for d in path.glob("run-*") if not d.is_symlink() and d.is_dir())
    return sorted((p for p in paths if not p.is_symlink() and p.is_file()),
                  key=lambda p: p.stat().st_mtime_ns, reverse=True)


def _read(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") not in (3, 4) or not isinstance(data.get("root"), str):
        raise ValueError("Expected a TapeShift schema 3 or 4 report")
    data.pop("previews", None)
    try:
        data["previews"] = _reuse(path, data)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, AssertionError):
        data["previews"] = []
    return data


def _render(path):
    data = _read(path)
    return data, qc.report_html(data, saved=True, report_path=path)


def _destination(path, requested, report):
    name = datetime.now().strftime("review-%Y%m%d-%H%M%S-%f.html")
    output = requested.expanduser() if requested else path.with_name(name)
    if output.suffix.lower() != ".html" or output.is_symlink():
        raise ValueError("Choose a new .html file")
    output = output.parent.resolve(strict=True) / output.name
    # Never resolve, stat or open a path from report data. Compare lexical names
    # against the canonical user-selected destination, folding case and Unicode composition.
    def key(p):
        return Path(unicodedata.normalize("NFD", os.path.abspath(p)).casefold())
    scope = report.get("scope", {})
    roots = (scope.get("roots") or [report["root"]]) if isinstance(scope, dict) else None
    if not isinstance(roots, list) or not all(isinstance(r, str) and r for r in roots):
        raise ValueError("Invalid archive scope")
    if any(key(r) in key(output).parents or key(r) == key(output) for r in roots):
        raise ValueError("Choose an output outside the archive")
    return output


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("report", nargs="?", type=Path, help="report JSON or pilot directory")
    p.add_argument("--output", type=Path, help="new HTML path outside the archive")
    p.add_argument("--open", action="store_true", help="open the generated page on macOS")
    p.add_argument("--media-root", type=Path, action="append", default=[], metavar="DIR",
                   help="create private playback excerpts using only this folder (repeatable)")
    p.add_argument("--choose", action="count", default=0, help="pick a media folder on macOS (repeatable)")
    import tapeshift_motion as av
    av.options(p,saved=True)
    args = p.parse_args(argv)
    av.validate(p,args)
    if args.av_previews != bool(args.media_root or args.choose):
        p.error("Enrichment requires --av-previews and one or more --media-root DIR or --choose")
    if not 0 <= args.previews <= av.MAX_CLIPS:
        p.error("previews must be between 0 and 24")
    try:
        paths = _reports(Path(os.path.abspath((args.report or default_output()).expanduser())))
        for path in paths:
            try:
                report, page = _render(path)
                break
            except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError,
                    ArithmeticError, RecursionError) as error:
                print(f"Skipping unreadable or incomplete report {path} ({error})", file=sys.stderr)
        else:
            p.error("No complete TapeShift schema 3 or 4 report found. Pass a report.json or pilot directory.")
        output = _destination(path, args.output, report)
        if output.exists():
            raise ValueError("Choose a new HTML file. Existing reviews stay intact.")
        if args.choose and args.previews:
            from tapeshift_pilot import folder
            args.media_root.extend(folder() for _ in range(args.choose))
        if not args.previews:
            motion = av.notices(report,"Previews were disabled with --previews 0.")
        elif args.media_root:
            from tapeshift_pilot import outside, select_roots
            roots = select_roots(args.media_root)
            outside(roots, output)
            outside(roots, output.parent/av.FOLDER)
            motion = av.prepare(report,roots,output.parent,args)
        elif args.no_cache:
            motion = av.notices(report,"Saved playback was disabled with --no-cache.")
        else:
            motion = av.notices(report,"No matching playback was saved for this comparison. "
                               "Reconnect the archive and create previews with --av-previews and --media-root.")
            motion.update(av.restore(report,output.parent,args.av_max_mib,args.previews))
        count = sum(len(entry["samples"]) for entry in motion.values())
        if not args.previews:
            report["previews"] = []
        if motion or not args.previews:
            page = qc.report_html(report,saved=True,motion=motion,report_path=path)
        print(f"{count} local playback excerpts.",file=sys.stderr)
        with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            f.write(page)
        print(f"Using saved scan {path}", file=sys.stderr)
        stills = len(report["previews"])
        note = "" if args.media_root else " No recordings were opened."
        print(f"Reused {stills} saved preview{'s' if stills != 1 else ''}.{note}", file=sys.stderr)
        print(brief(absolute_report(report)), file=sys.stderr)
        print(output)
        if args.open and sys.platform == "darwin":
            subprocess.run(["/usr/bin/open", str(output)], check=True)
        if args.media_root and args.previews and not count:
            print("No playback available. The evidence-only review is still usable.", file=sys.stderr)
            return 1
    except KeyboardInterrupt:
        print("Interrupted. Earlier reports are unchanged.", file=sys.stderr)
        return 130
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        p.error(str(error))
    return 0
