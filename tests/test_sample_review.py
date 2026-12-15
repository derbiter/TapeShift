"""Bounded frame review with synthetic evidence and generated media only."""
import base64
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tapeshift_qc as qc


def clip(name, variant="source", **fields):
    return dict(dict(path=name, variant=variant, rate="25", frames=60, issues=[]), **fields)


def pair(a, b, changes=(), **fields):
    return dict(dict(a=a, b=b, a_start=2, b_start=0, frames=58, verified=False,
                     mismatch_frames=changes, perceptual_mismatch_frames=changes,
                     exact_frames=58-sum(y-x for x, y in changes)), **fields)


def samples(clips, pairs, limit=6):
    report = dict(clips=clips, pairs=pairs)
    with patch.object(qc, "_frames", side_effect=ValueError):
        qc.add_previews(report, ".", limit)
    return report["previews"]


def positions(items):
    return [[view["frame"] for view in row["views"]] for row in items]


class SampleReview(unittest.TestCase):
    def test_two_changes_and_context(self):
        p = pair("a", "b", [[9, 11]])
        items = samples([clip("a"), clip("b")], [p])
        self.assertEqual(positions(items), [[11, 9], [12, 10], [10, 8], [13, 11]])
        self.assertIn("first of 2", items[0]["reason"])
        self.assertIn("last of 2", items[1]["reason"])
        self.assertIn("before", items[2]["reason"])
        self.assertIn("after", items[3]["reason"])
        self.assertFalse(p["verified"])

    def test_late_short_change_beats_leading_gaps_and_format_noise(self):
        clips = [clip("a"), clip("b"), clip("c", "interlaced")]
        noise = pair("a", "c", [[0, 58]], perceptual_mismatch_frames=[])
        self.assertEqual(samples(clips, [noise]), [])
        noise.update(perceptual_mismatch_frames=[[1, 2]])
        short = pair("a", "b", [[0, 8], [15, 20], [56, 58]], perceptual_mismatch_frames=[])
        items = samples(clips, [noise, short], 2)
        self.assertEqual(positions(items), [[58, 56], [59, 57]])
        self.assertTrue(all(item["pair"] == 1 for item in items))
        self.assertIn("Pixel hash difference", items[0]["reason"])

    def test_neighbor_claims_require_hash_matches_inside_overlap(self):
        clips = [clip("a"), clip("b")]
        p = pair("a", "b", [[0, 2]])
        self.assertEqual(positions(samples(clips, [p])), [[2, 0], [3, 1], [4, 2]])
        p.update(mismatch_frames=[[0, 4]], exact_frames=54)
        self.assertEqual(positions(samples(clips, [p])), [[2, 0], [3, 1]])

    def test_alternate_phase_is_an_estimate(self):
        clips = [clip("a", "deinterlaced"), clip("b", "deinterlaced", rate="50", frames=120)]
        p = pair("a", "b", [[4, 6]], comparison_rate="25", b_start=1,
                 mismatch_frames=[], exact_frames=0)
        items = samples(clips, [p])
        self.assertEqual(positions(items), [[6, 9], [7, 11]])
        self.assertIn("alternate-frame estimate", items[0]["reason"])

    def test_dv_peer_must_be_same_variant_clean_and_cover_frame(self):
        events = [dict(frame=1, kind="audio_errors"), dict(frame=9, kind="video_sta")]
        a = clip("a", dv=dict(status="review", frames_checked=60, events=events))
        clips = [a, clip("transcode", "interlaced"), clip("issues", issues=["error"]),
                 clip("partial"), clip("clean")]
        pairs = [pair("a", "transcode"), pair("a", "issues"),
                 pair("a", "partial", a_start=10, frames=50), pair("clean", "a", [[9, 10]])]
        items = samples(clips, pairs, 1)
        self.assertEqual(items[0]["pair"], 3)
        self.assertEqual(positions(items), [[9, 11]])
        self.assertIn("estimated counterpart", items[0]["reason"])
        self.assertEqual(positions(samples(clips, pairs[:-1])), [[9]])

    def test_dv_marker_after_capped_event_detail(self):
        dv = dict(status="review", frames_checked=60, ranges=dict(video_sta=[[1, 20], [50, 52]]),
                  events=[dict(frame=1, kind="video_sta")])
        clips = [clip("a", dv=dv), clip("b")]
        items = samples(clips, [pair("a", "b")], limit=2)
        self.assertEqual(positions(items), [[50, 48], [51, 49]])

    def test_visual_and_hash_only_runs_can_coexist(self):
        p = pair("a", "b", [[8, 17], [22, 24]], perceptual_mismatch_frames=[[9, 16]])
        items = samples([clip("a"), clip("b")], [p], limit=3)
        self.assertEqual(positions(items), [[24, 22], [25, 23], [11, 9]])
        self.assertIn("Visual difference", items[2]["reason"])

    def test_recovery_uses_local_flanking_runs(self):
        clips = [clip("a"), clip("b")]
        event = dict(kind="video_sta", affected="b", inspect="a", mapping="flanking offset",
                     affected_ranges=[[9, 11]], inspect_ranges=[[20, 22]], peer_markers=[])
        p = pair("a", "b", [[0, 8]], type="multiple matching regions", recovery_review=[event])
        self.assertEqual(positions(samples(clips, [p])), [[9, 20], [10, 21]])
        event.update(peer_markers=["video_sta"])
        self.assertEqual(samples(clips, [p]), [])
        event.update(peer_markers=[], mapping="unequal gaps")
        self.assertEqual(samples(clips, [p]), [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_widescreen_pal_has_square_pixel_display_dimensions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            path = root / "widescreen.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x576",
                            "-vf", "setsar=64/45", "-frames:v", "1", "-c:v", "ffv1", str(path)], check=True)
            original = path.read_bytes()
            jpeg = base64.b64decode(qc._frames(root, path.name, [0])[0])
            dimensions = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                                  "stream=width,height", "-of", "csv=p=0", "-"], input=jpeg)
            self.assertEqual(dimensions.strip(), b"1024,576")
            self.assertEqual(path.read_bytes(), original)
