import errno
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tapeshift as t
import tapeshift_verify as v


class SafetyTests(unittest.TestCase):
    def test_no_clobber_and_no_hardlinks(self):
        with tempfile.TemporaryDirectory() as work:
            tmp,dst=Path(work,"tmp"),Path(work,"output")
            tmp.write_bytes(b"new")
            dst.write_bytes(b"old")
            with self.assertRaises(FileExistsError):
                t.publish(tmp,dst,False)
            self.assertEqual(dst.read_bytes(),b"old")
            dst.unlink()
            with patch("tapeshift.os.link",side_effect=OSError(errno.EOPNOTSUPP,"unsupported")):
                t.publish(tmp,dst,False)
            self.assertEqual(dst.read_bytes(),b"new")
            self.assertFalse(tmp.exists())

    def test_collision(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            (root/"Same.avi").touch()
            (root/"same.dv").touch()
            with self.assertRaises(SystemExit):
                t.main([work,"--dry-run","--color-profile","minidv"])
            self.assertFalse((root/"PRORES").exists())


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class TranscodeTests(unittest.TestCase):
    def test_ntsc_and_pal(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            for fmt,rate,size,pix in (("minidv","30000/1001","720x480","yuv411p"),
                                      ("pal","25","720x576","yuv420p")):
                tape=root/fmt; tape.mkdir()
                src=tape/"capture with spaces.AVI"
                subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",
                     f"testsrc2=size={size}:rate={rate}:duration=1",
                     "-f","lavfi","-i","sine=frequency=400:sample_rate=48000:duration=1",
                     "-c:v","dvvideo","-pix_fmt",pix,"-c:a","pcm_s16le","-shortest",str(src)],check=True)
                orig=v.digest(src)
                args=[str(tape),"--color-profile",fmt,"--jobs","1","--log-dir",str(root)]
                self.assertEqual(t.main(args+["--dry-run"]),0)
                self.assertEqual(list(tape.iterdir()),[src])
                self.assertEqual(t.main(args),0)
                master,proxy=[x[0] for x in t.outputs(src)]
                self.assertTrue(master.exists() and proxy.exists())
                self.assertEqual(t.inspect(master)[0]["codec_name"],"prores")
                self.assertEqual(t.inspect(proxy)[0]["width"],640)
                old=v.digest(master)
                self.assertEqual(t.main(args),0)
                self.assertEqual(v.digest(master),old)
                proxy.unlink()
                self.assertEqual(t.main(args),0)
                self.assertEqual(v.digest(master),old)
                self.assertTrue(proxy.exists())
                self.assertEqual(t.main(args+["--overwrite","--deinterlace","bob"]),0)
                self.assertEqual(v.fraction(t.inspect(master)[0]["avg_frame_rate"]),2*v.fraction(rate))
                self.assertEqual(orig,v.digest(src))


if __name__=="__main__":
    unittest.main()
