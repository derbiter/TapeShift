import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import tapeshift as t
import tapeshift_manifest as m
import tapeshift_verify as v


def clip(path):
    return SimpleNamespace(path=path, size=path.stat().st_size, sha=v.digest(path))


class ManifestTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.src = self.root / "My tape.AVI"
        self.dst = self.root / "PRORES" / "My tape.mov"
        self.dst.parent.mkdir()
        self.src.write_bytes(b"source bytes")
        self.dst.write_bytes(b"mov bytes")
        self.file = m.sidecar(self.dst)
        self.meta = dict(schema=m.SCHEMA, created_utc="2020-01-01T00:00:00+00:00",
                         ffmpeg="example", settings={}, checks={},
                         source=m.media(self.src.name, self.src, {}, {"streams":[]}, v.digest(self.src)),
                         derivative=m.media("PRORES/My tape.mov", self.dst, {}, {"streams":[]}, v.digest(self.dst)))

    def report(self):
        return m.verify_records(self.root, [clip(self.src), clip(self.dst)])[0]

    def test_recheck_real_bytes(self):
        self.assertEqual(self.report()["status"], "missing")
        self.file.write_text(json.dumps(self.meta))
        self.assertEqual(self.report()["status"], "verified")
        self.assertEqual(m.verify_records(self.root, [clip(self.dst)])[0]["status"], "unresolved")
        self.src.write_bytes(b"Source bytes")
        self.assertEqual(self.report()["status"], "mismatch")
        self.assertIn("source", self.report()["detail"])
        self.dst.write_bytes(b"Mov bytes")
        self.assertIn("derivative", self.report()["detail"])

    def test_invalid_manifest_cannot_be_used_or_clobbered(self):
        args = t.parser().parse_args(["--overwrite"])
        self.meta["source"]["path"] = "../My tape.AVI"
        for invalid in (json.dumps(self.meta), "{", "[]", "x" * (m.MAX_BYTES + 1)):
            self.file.write_text(invalid)
            self.assertEqual(self.report()["status"], "invalid")
            with self.assertRaises(ValueError):
                list(t.planned(self.src, args))
            self.assertEqual(self.file.read_text(), invalid)

    def test_symlink_rejected(self):
        try:
            self.file.symlink_to(self.src)
        except OSError:
            self.skipTest("symlinks unsupported")
        self.assertEqual(self.report()["status"], "invalid")
        with self.assertRaises(ValueError):
            m.target_stamp(self.dst, self.src)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class TranscodeManifestTests(unittest.TestCase):
    def test_transcode_skip_retry_overwrite_and_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "Clip 1.AVI"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=160x120:rate=25:duration=0.4", "-c:v", "ffv1", str(src)], check=True)
            args = t.parser().parse_args(["--color-profile", "pal", "--clean-tmp-on-fail"])
            self.assertEqual(t.encode(src, args)[0], "success")
            master, proxy = [x[0] for x in t.outputs(src)]
            original_records = [m.sidecar(out).read_bytes() for out in (master, proxy)]
            for output, profile in ((master, 3), (proxy, 0)):
                data = m.read(output)
                self.assertNotIn(str(root), json.dumps(data))
                self.assertEqual(data["settings"]["profile"], profile)
                self.assertEqual(data["derivative"]["frames"], 10)
                self.assertEqual(data["checks"]["frame_count"], "passed")
                self.assertIn("ffmpeg version", data["ffmpeg"])
                self.assertEqual(data["tapeshift"], "2.0.0-dev.1")
                self.assertEqual(m.verify_records(root, [clip(src), clip(output)])[0]["status"], "verified")
            self.assertEqual(t.encode(src, args)[0], "skipped")
            self.assertEqual(original_records, [m.sidecar(out).read_bytes() for out in (master, proxy)])
            proxy.unlink()
            self.assertEqual(t.encode(src, args)[0], "success")
            self.assertEqual(original_records[0], m.sidecar(master).read_bytes())
            args.overwrite = True
            args.max_duration = "0.2"
            args.deinterlace = "bob"
            self.assertEqual(t.encode(src, args)[0], "success")
            self.assertEqual(m.read(proxy)["settings"]["deinterlace"], "bob")
            self.assertEqual(m.read(master)["checks"]["frame_count"], "skipped")
            prior = m.sidecar(master).read_bytes()
            args.deinterlace = "frame"
            real_publish = t.publish

            def fail_manifest(tmp, dst, overwrite):
                if dst == m.sidecar(master):
                    raise OSError("simulated failure")
                real_publish(tmp, dst, overwrite)

            with patch("tapeshift.publish", side_effect=fail_manifest):
                status, message = t.encode(src, args)
            self.assertEqual(status, "failed")
            self.assertIn("published MOV without updated manifest", message)
            self.assertEqual(m.sidecar(master).read_bytes(), prior)
            self.assertEqual(m.verify_records(root, [clip(src), clip(master)])[0]["status"], "mismatch")
            self.assertFalse(list(root.rglob("*.tmp")))
