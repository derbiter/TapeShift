import base64
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tapeshift_qc as qc


def fixture():
    files = ["take & a.avi", "take <b>.avi"]
    clips = [dict(path=name, frames=12, rate="25", variant="source",
                  issues=[], notes=[], duration=0.48) for name in files]
    pair = dict(a=files[0], b=files[1], a_start=1, b_start=0, frames=11, exact_frames=9,
                mismatch_frames=[[2, 3], [6, 7]], perceptual_mismatch_frames=[[2, 3], [6, 7]],
                type="contained overlap", verified=False, audio=dict(status="unavailable"))
    return dict(clips=clips, pairs=[pair], candidates=[], potential_logical_bytes=0,
                recommendations={name: "retain" for name in files}, provenance=[], sidecars=[], skipped=[])


class ReviewTests(unittest.TestCase):
    @patch("tapeshift_qc._frames")
    def test_disable_and_identical(self, frames):
        report = fixture()
        qc.add_previews(report, ".", 0)
        self.assertNotIn("data:image", qc.report_html(report))
        report["pairs"][0].update(perceptual_mismatch_frames=[], mismatch_frames=[])
        qc.add_previews(report, ".", 2)
        self.assertEqual(report["previews"], [])
        frames.assert_not_called()

    @patch("tapeshift_qc._frames", side_effect=ValueError)
    def test_multi_offset_preview_requires_bracketing(self, frames):
        report = fixture()
        pair = report["pairs"][0]
        pair["type"] = "multiple matching regions"
        event = dict(mapping="unequal gaps", kind="video_sta", affected="a", inspect="b",
                     affected_ranges=[[3,4]], inspect_ranges=[[7,8]], peer_markers=[])
        pair["recovery_review"] = [event]
        qc.add_previews(report, ".", 1)
        self.assertEqual(report["previews"], [])
        frames.assert_not_called()
        event["mapping"] = "flanking offset"
        qc.add_previews(report, ".", 1)
        self.assertEqual([v["frame"] for v in report["previews"][0]["views"]],[3,7])

    @patch("tapeshift_qc._frames", side_effect=ValueError)
    def test_missing_and_alternate_cadence(self, frames):
        report = fixture()
        report["clips"][0].update(rate="50", frames=24)
        report["pairs"][0].update(comparison_rate="25")
        qc.add_previews(report, ".", 1)
        self.assertEqual(len(report["previews"]), 1)
        self.assertEqual([v["frame"] for v in report["previews"][0]["views"]], [5, 2])
        rendered = qc.report_html(report)
        self.assertIn("take &lt;b&gt;.avi", rendered)
        self.assertIn("00:00:00.100", rendered)
        self.assertIn("Preview unavailable", rendered)
        self.assertNotIn("<script", rendered)
        self.assertFalse(report["pairs"][0]["verified"])

    @patch("tapeshift_qc._frames", return_value={1: "abcd"})
    def test_dv_counter_must_agree(self, frames):
        report = fixture()
        report["pairs"].clear()
        event = dict(frame=1, kind="video_sta")
        report["clips"][0]["dv"] = dict(frames_checked=11, events=[event])
        qc.add_previews(report, ".", 2)
        frames.assert_not_called()
        report["clips"][0]["dv"]["frames_checked"] = 12
        qc.add_previews(report, ".", 2)
        self.assertIn("expected frame", qc.report_html(report))
        self.assertEqual(frames.call_count, 1)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_exact_offsets_and_batching(self):
        report = fixture()
        report["clips"][1]["path"] = report["pairs"][0]["b"] = "take b.avi"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for clip in report["clips"]:
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                "color=black:s=128x96:r=25:duration=0.48", "-vf",
                                "drawbox=color=white:t=fill:enable='eq(n,3)'",
                                "-c:v", "png", "-threads", "1", str(root / clip["path"])], check=True)
            with patch("tapeshift_qc._frames", wraps=qc._frames) as frames:
                qc.add_previews(report, root, 3)
                self.assertEqual(frames.call_count, 2)
            first, second = report["previews"]
            a, b = first["views"]
            self.assertEqual((a["frame"], b["frame"]), (3, 2))
            self.assertNotEqual(a["jpeg"], b["jpeg"])
            self.assertTrue(base64.b64decode(a["jpeg"]).startswith(b"\xff\xd8"))
            self.assertEqual([v["jpeg"] for v in second["views"]], [b["jpeg"], b["jpeg"]])
            self.assertEqual(qc.report_html(report).count("data:image/jpeg;base64,"), 4)
            with self.assertRaises(ValueError):
                qc._frames(root, "../outside", [1])
