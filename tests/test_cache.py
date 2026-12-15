import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tapeshift as ts
import tapeshift_cache as cache
import tapeshift_manifest as records
import tapeshift_verify as v


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root, self.output = self.base / "archive", self.base / "results"
        self.root.mkdir()

    def test_output_alias(self):
        link = self.base / "alias"
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(SystemExit):
            v.main([str(self.root), "--output", str(link / "audit")])
        self.assertEqual(list(self.root.iterdir()), [])
        with patch.object(Path, "samefile", return_value=True), self.assertRaises(ValueError):
            with cache.workspace(self.root, self.output, False, True):
                self.fail("filesystem aliases should fail preflight")

    def test_appledouble(self):
        (self.root / "._tape.avi").write_bytes(bytes.fromhex("00051607"))
        valid = self.root / "._valid.mov"
        valid.write_bytes(b"other")
        self.assertEqual(v.inventory(self.root), ([valid], []))

    def test_audio_failure_cannot_poison_next_pair(self):
        def damaged(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"partial PCM")
            return subprocess.CompletedProcess(cmd, 0, stderr=b"")
        track = dict(stream=1, pcm=self.base / "test.pcm", sha256="bad")
        clip = v.Clip(self.root / "clip.avi", cache_hit=True)
        with patch.object(v, "run", side_effect=damaged) as run:
            for _ in range(2):
                with self.assertRaises(OSError):
                    v.ensure_pcm(clip, track)
                self.assertFalse(track["pcm"].exists())
            self.assertEqual(run.call_count, 2)

    @patch("tapeshift_cache.engine_version", return_value="a")
    def test_root_engine_and_corruption(self, version):
        with cache.workspace(self.root, self.output, False, True) as state:
            state.put("clip", 1, ["test"])
        other = self.base / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            with cache.workspace(other, self.output, True, True):
                self.fail("wrong archive")
        version.return_value = "b"
        with cache.workspace(self.root, self.output, True, True) as state:
            self.assertIsNone(state.get("clip", 1))
        version.return_value = "a"
        with cache.workspace(self.root, self.output, True, True) as state:
            self.assertEqual(state.get("clip", 1), ["test"])
            with state.db:
                state.db.execute("UPDATE entries SET payload = X'00'")
            self.assertIsNone(state.get("clip", 1))
            self.assertEqual(state.stats["errors"], 1)

    def test_no_cache_and_unrecognized_directory(self):
        with cache.workspace(self.root, self.output, False, False) as state:
            state.put("pair", 1, "test")
        self.assertFalse(list(self.output.iterdir()))
        with self.assertRaises(ValueError):
            with cache.workspace(self.root, self.output, True, True):
                self.fail("no checkpoint DB")
        db = self.output / cache.DB_NAME
        db.symlink_to(self.root / "missing")
        with self.assertRaises(ValueError):
            with cache.workspace(self.root, self.output, True, True):
                self.fail("never follow a symlinked database")


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *map(str, args)], check=True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class ResumeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.root, self.output = base / "media", base / "audit"
        self.root.mkdir()
        self.a, self.b = self.root / "a.mov", self.root / "b.mov"
        ff("-f", "lavfi", "-i", "testsrc2=size=128x96:rate=25:duration=1",
           "-f", "lavfi", "-i", "sine=frequency=400:duration=1:sample_rate=48000",
           "-c:v", "png", "-threads", "1", "-c:a", "pcm_s16le", self.a)
        self.args = [str(self.root), "--output", str(self.output), "--jobs", "1"]

    def audit(self, *options, expected_exit=0):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(v.main(self.args + list(options)), expected_exit)
        page = Path(out.getvalue().strip())
        return json.loads(page.with_suffix(".json").read_text()), page

    def test_interrupted_scan_reuses_completed_clip_and_audio(self):
        ff("-ss", "0.2", "-i", self.a, "-t", "0.6", "-c:v", "png",
           "-threads", "1", "-c:a", "pcm_s16le", self.b)
        real_scan = v.scan
        def stop(path, *args):
            if path == self.b:
                raise KeyboardInterrupt
            return real_scan(path, *args)
        with patch.object(v, "scan", side_effect=stop):
            self.assertEqual(v.main(self.args), 130)
        self.assertFalse((self.output / "report.html").exists())
        resumed, page = self.audit("--resume")
        self.assertEqual(resumed["cache"]["hits"], 1)
        self.assertEqual(resumed["cache"]["misses"], 1)
        self.assertEqual(resumed["pairs"][0]["audio"]["status"], "exact PCM")
        self.assertEqual(resumed["candidates"][0]["candidate"], str(self.b))
        self.assertEqual(page.parent, self.output)
        self.assertFalse(list(self.output.rglob("*.pcm")))

    def test_warm_cache_identical_and_stale_manifest_blocks_keeper(self):
        shutil.copyfile(self.a, self.b)
        first, page = self.audit()
        self.assertEqual(len(first["candidates"]), 1)
        original_page = page.read_bytes()
        records.sidecar(self.b).write_text("bad record")
        with patch.object(v, "run", side_effect=AssertionError("unexpected media decode")):
            second, next_page = self.audit("--resume")
        self.assertEqual(second["cache"]["hits"], 2)
        self.assertEqual(second["cache"]["pair_hits"], 1)
        self.assertEqual(second["clips"][1]["manifest"]["status"], "invalid")
        self.assertEqual(second["candidates"], [])
        self.assertNotEqual(page, next_page)
        self.assertEqual(page.read_bytes(), original_page)

    def test_record_changed_during_comparison_blocks_candidates(self):
        shutil.copyfile(self.a, self.b)
        compare = v.compare
        def change_record(a, b):
            records.sidecar(self.b).write_text("changed")
            return compare(a, b)
        with patch.object(v, "compare", side_effect=change_record):
            result, _ = self.audit(expected_exit=1)
        self.assertIn("records changed", result["skipped"][0])
        self.assertFalse(result["candidates"])

    def test_changed_bytes_same_stat(self):
        first, _ = self.audit()
        original = self.a.stat()
        with self.a.open("r+b") as f:
            f.seek(1000)
            value = f.read(1)[0]
            f.seek(1000)
            f.write(bytes([value ^ 1]))
        os.utime(self.a, ns=(original.st_atime_ns, original.st_mtime_ns))
        changed, _ = self.audit("--resume")
        self.assertNotEqual(first["clips"][0]["sha256"], changed["clips"][0]["sha256"])
        self.assertEqual(changed["cache"]["misses"], 1)

    def test_one_frame_preview_and_interrupted_comparison(self):
        ff("-i", self.a, "-vf", "drawbox=color=black:t=fill:enable='eq(n,8)'",
           "-c:v", "png", "-threads", "1", "-c:a", "copy", self.b)
        shutil.copyfile(self.a, self.root / "c.mov")
        real = v.cached_comparison
        def stop(a, b, state):
            if b.path.name == "c.mov":
                raise KeyboardInterrupt
            return real(a, b, state)
        with patch.object(v, "cached_comparison", side_effect=stop):
            self.assertEqual(v.main(self.args), 130)
        first, page = self.audit("--resume")
        self.assertGreaterEqual(first["cache"]["pair_hits"], 1)
        self.assertIn("Frame 8", page.read_text())
        self.assertIn("data:image/jpeg", page.read_text())
        self.assertNotIn("previews", first)
        with patch.object(v, "add_previews", side_effect=AssertionError("unexpected thumbnail decode")):
            second, _ = self.audit("--resume")
        self.assertTrue(second["cache"]["previews_reused"])
        self.assertEqual(first["pairs"], second["pairs"])
        self.assertEqual(first["candidates"], second["candidates"])
        self.assertEqual(second["cache"]["pair_hits"], 3)
        _, private = self.audit("--resume", "--previews", "0")
        self.assertNotIn("data:image/jpeg", private.read_text())

    def test_real_manifest_association(self):
        src = self.root / "source.avi"
        ff("-i", self.a, "-c:v", "ffv1", "-c:a", "copy", src)
        args = ts.parser().parse_args(["--color-profile", "pal"])
        self.assertEqual(ts.encode(src, args)[0], "success")
        results, _ = self.audit("--previews", "0", "--expect", "interlaced", "--expect", "deinterlaced")
        associated = [r for r in results["provenance"] if r.get("status") == "manifest verified"]
        self.assertEqual(len(associated), 2)
        source = next(r for r in results["provenance"] if r.get("source") == str(src))
        self.assertEqual(source["missing_expected_variants"], ["interlaced"])
        self.assertEqual([c["manifest"]["status"] for c in results["clips"] if c["manifest"]
                          and Path(c["path"]).parent != self.root], ["verified", "verified"])
