import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import tapeshift_bench as bench


class BenchmarkTests(unittest.TestCase):
    def test_prefer_lighter_valid_software_setting(self):
        rows = [dict(encoder=bench.VT, status="ok", realtime=20),
                dict(encoder=bench.CPU, status="failed", jobs=4, threads=4)]
        self.assertIsNone(bench.suggestion(rows))
        rows.extend([dict(encoder=bench.CPU, status="ok", jobs=2, threads=2, realtime=10),
                     dict(encoder=bench.CPU, status="ok", jobs=1, threads=2, realtime=9.6)])
        self.assertEqual(bench.suggestion(rows), "--jobs 1 --threads 2")

    def test_no_report_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "prior.json")
            path.write_text("existing")
            with self.assertRaises(SystemExit):
                bench.main(["--output", str(path)])
            self.assertEqual(path.read_text(), "existing")

    def test_wrong_profile_disqualifies_output(self):
        reference = dict(nb_frames="30", avg_frame_rate="30000/1001")
        video = dict(codec_name="prores", codec_tag_string="apco", width=720, height=480,
                     **reference)
        with patch.object(bench.ts, "inspect", return_value=(video, {})):
            with self.assertRaisesRegex(ValueError, "Unexpected ProRes"):
                bench.validate(Path("clip.avi"), reference)

    def test_hardware_failure_cannot_count_as_a_valid_trial(self):
        with patch.object(bench, "trial", side_effect=[.5, ValueError("encoder unavailable")]):
            row = bench.measure(None, None, 1, 2, bench.VT, 1, 1)
        self.assertEqual(row["status"], "failed")
        self.assertNotIn("realtime", row)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_synthetic_dual_export(self):
        with tempfile.TemporaryDirectory() as tmp, patch("platform.system", return_value="Linux"):
            target = Path(tmp, "results.json")
            self.assertEqual(bench.main(["--seconds", "1", "--jobs", "1", "--threads", "1",
                                         "--videotoolbox", "--output", str(target)]), 0)
            self.assertEqual(list(Path(tmp).iterdir()), [target])
            report = json.loads(target.read_text())
            results = {r["encoder"]: r["status"] for r in report["rows"]}
            self.assertEqual(results, {bench.CPU: "ok", bench.VT: "unavailable"})
            self.assertEqual(report["suggested_software_flags"], "--jobs 1 --threads 1")
