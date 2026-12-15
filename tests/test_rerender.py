from contextlib import redirect_stdout
import hashlib
import html
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tapeshift_rerender as render
from tapeshift_review import summary

# A synthetic 32x32 black frame encoded with FFmpeg's MJPEG encoder.
JPEG = ("/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYxLjE5LjEwMQD/2wBDAAgGBgcGBwgICAgICAkJCQoK"
        "CgkJCQkKCgoKCgoMDAwKCgoKCgoKDAwMDA0ODQ0NDA0ODg8PDxISEREVFRUZGR//xABLAAEBAAAAAAAA"
        "AAAAAAAAAAAACAEBAAAAAAAAAAAAAAAAAAAAABABAAAAAAAAAAAAAAAAAAAAABEBAAAAAAAAAAAAAAAAAAAAAP/"
        "AABEIACAAIAMBIgACEQADEQD/2gAMAwEAAhEDEQA/AJ/AAAAAAAB//9k=")


def fixture(root, schema=3):
    files = ["take & a.avi", "take b.mov"]
    if schema == 4:
        files = [str(root / name) for name in files]
    clips = [dict(path=name, frames=12, rate="25", variant="source", bytes=100,
                  issues=[], notes=[], duration=0.48) for name in files]
    pair = dict(a=files[0], b=files[1], a_start=1, b_start=0, frames=11, exact_frames=9,
                mismatch_frames=[[2, 3]], type="contained overlap", verified=False,
                audio=dict(status="unavailable"))
    result = dict(root=str(root), schema=schema, scope=dict(roots=[str(root)]), clips=clips,
                  pairs=[pair], candidates=[], potential_logical_bytes=0, cache=dict(hits=0),
                  recommendations={name: "retain" for name in files}, provenance=[], sidecars=[],
                  skipped=[], elapsed_seconds=1)
    result["summary"] = summary(result)
    return result


def page(data, modern, image=JPEG, frame=3):
    name = html.escape(data["clips"][0]["path"])
    evidence = html.escape(json.dumps(data["pairs"][0], ensure_ascii=False, indent=2))
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    marker = f'<meta name="tapeshift-report" content="{digest}">' if modern else ""
    attrs = f'data-review-path="{name}" data-review-frame="{frame}"' if modern else ""
    return (f'<html>{marker}<code>{html.escape(data["root"])}</code><script>evil()</script>'
            f'<figure><img alt="{name} · frame {frame}" {attrs} '
            f'src="data:image/jpeg;base64,{image}"><figcaption>{name}<br><b>Frame {frame}</b>'
            f'</figcaption></figure><pre>{evidence}</pre></html>')


class RerenderTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.audit = Path(work.name).resolve()
        self.archive = self.audit / "offline archive"
        self.data = fixture(self.archive)
        self.json = self.audit / "report.json"
        self.html = self.audit / "report.html"
        self.json.write_text(json.dumps(self.data))

    def test_both_schemas_only_reuse_mapped_jpegs(self):
        self.assertTrue(render._jpeg(JPEG))
        for schema in (3, 4):
            data = fixture(self.archive, schema)
            self.html.write_text(page(data, schema == 4))
            groups = render._reuse(self.json, data)
            self.assertEqual(groups[0]["views"][0]["jpeg"], JPEG)
            self.assertNotIn("jpeg", groups[0]["views"][1])
            self.html.write_text(page(data, schema == 4, frame=7))
            self.assertFalse(render._reuse(self.json, data))
            self.html.write_text(page(data, schema == 4, image="/9g8c2NyaXB0Pv/Z"))
            self.assertFalse(render._reuse(self.json, data))
            self.html.write_text(page(data, schema == 4))
            data["pairs"][0]["exact_frames"] -= 1
            self.assertFalse(render._reuse(self.json, data))

    def test_legacy_requires_visible_evidence_and_matching_caption(self):
        original = page(self.data, False)
        for wrong in (original.replace("<pre>", "<!--<pre>").replace("</pre>", "</pre>-->"),
                      original.replace("<b>Frame 3", "<b>Frame 4"),
                      original.replace("<code>", "<script><code>").replace("</code>", "</code></script>")):
            self.html.write_text(wrong)
            self.assertFalse(render._reuse(self.json, self.data))

    def test_current_renderer_round_trip_with_and_without_saved_picture(self):
        for schema in (3, 4):
            data = fixture(self.archive, schema)
            self.json.write_text(json.dumps(data))
            self.html.unlink(missing_ok=True)
            _, page = render._render(self.json)
            self.assertIn("Saved scan", page)
            self.assertIn("No paired preview saved", page)
            self.assertIn(html.escape(str(self.archive / "take & a.avi")), page)
            self.assertNotIn("data:image/jpeg;base64,", page)
            clips = {c["path"]: c for c in data["clips"]}
            data["previews"] = list(render.qc._selections(data, clips, 1))
            for view in data["previews"][0]["views"]:
                view["jpeg"] = JPEG
            self.html.write_text(render.qc.report_html(data))
            _, page = render._render(self.json)
            self.assertEqual(page.count(JPEG), 2)
            self.assertNotIn("No paired preview saved", page)

    def test_latest_valid_json_and_no_media_access(self):
        run = self.audit / "run-2"
        run.mkdir()
        newest = run / "report.json"
        newest.write_text(json.dumps(fixture(self.archive, 4)))
        os.utime(self.json, (1, 1))
        os.utime(newest, (2, 2))
        broken = self.audit / "run-3"
        broken.mkdir()
        (broken / "report.json").write_text("{")
        stream = io.StringIO()
        with (patch.object(render, "default_output", return_value=self.audit),
              patch("tapeshift_qc._frames", side_effect=AssertionError) as frames,
              patch("subprocess.run") as execute, redirect_stdout(stream)):
            self.assertEqual(render.main([]), 0)
        output = Path(stream.getvalue().strip())
        self.assertEqual(output.parent, run)
        self.assertTrue(output.is_file())
        self.assertFalse(self.archive.exists())
        frames.assert_not_called()
        execute.assert_not_called()

    def test_old_html_never_copied_or_overwritten(self):
        self.html.write_text(page(self.data, False))
        self.data["previews"] = [{"jpeg": "untrusted-pixel-payload"}]
        self.json.write_text(json.dumps(self.data))
        output = self.audit / "new review.html"
        args = [str(self.json), "--output", str(output), "--open"]
        with patch.object(render.sys, "platform", "darwin"), patch("subprocess.run") as execute:
            self.assertEqual(render.main(args), 0)
        execute.assert_called_once_with(["/usr/bin/open", str(output)], check=True)
        content = output.read_text()
        self.assertIn(JPEG, content)
        self.assertNotIn("evil()", content)
        self.assertNotIn("untrusted-pixel-payload", content)
        with self.assertRaises(SystemExit):
            render.main(args)
        self.assertEqual(output.read_text(), content)
        self.assertIn("evil()", self.html.read_text())

    def test_archive_and_symlink_boundaries(self):
        self.archive.mkdir()
        dest = self.archive / "review.html"
        with self.assertRaises(SystemExit):
            render.main([str(self.json), "--output", str(dest)])
        self.assertFalse(dest.exists())
        try:
            self.html.symlink_to(self.json)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(render._reuse(self.json, self.data), [])
        with self.assertRaises(SystemExit):
            render.main([str(self.json), "--output", str(self.html)])
