import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import tapeshift_verify as v


class UnitTests(unittest.TestCase):
    def test_identity(self):
        path=Path("2025-05-31_182253_1d9d37e4_deinterlaced.mov")
        self.assertEqual(v.identity(path),("2025-05-31_182253_1d9d37e4",
                         "2025-05-31_182253","1d9d37e4","deinterlaced"))
        self.assertEqual(v.identity(Path("2025-05-31_182253.avi"))[-1],"source")
        self.assertEqual(v.identity(Path("PROXIES/a.mov"))[-1],"proxy")

    def test_ranges(self):
        self.assertEqual(v.matching_runs([False,True,True,False,True]),[[1,3],[4,5]])

    def test_unsafe_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                v.main([tmp,"--output",tmp+"/report"])
            self.assertFalse(Path(tmp,"report").exists())

    def test_html_escape(self):
        r=dict(clips=[],pairs=[],candidates=[],potential_logical_bytes=0,
               recommendations={"<script>":"<bad>"},provenance=[],sidecars=[],skipped=[])
        self.assertNotIn("<script>",v.report_html(r))
        self.assertIn("&lt;script&gt;",v.report_html(r))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class MediaTests(unittest.TestCase):
    def test_real_decodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); root=base/"media"; root.mkdir(); report_dir=base/"report"
            original=root/"2025-05-31_182253_12345678_interlaced.mov"
            contained=root/"2025-05-31_182253_87654321_interlaced.mov"
            duplicate=root/"copy_interlaced.mov"
            partial=root/"partial_interlaced.mov"
            source=root/"2025-06-01_210450.avi"
            derivative=root/"2025-06-01_210450_deinterlaced.mov"
            broken=root/"corrupt.mov"
            changed=root/"changed_interlaced.mov"
            changed_audio=root/"changed_audio_interlaced.mov"
            bob=root/"2025-06-01_210450_bob_deinterlaced.mov"
            def ff(*args):
                subprocess.run(["ffmpeg","-nostdin","-v","error",*map(str,args)],
                               check=True,capture_output=True)
            # Lossless moving pattern plus non-silent PCM. Same-rate intra frames.
            master=base/"master.mov"
            ff("-f","lavfi","-i","testsrc2=size=160x120:rate=25:duration=8",
               "-f","lavfi","-i","sine=frequency=431:sample_rate=48000:duration=8",
               "-c:v","png","-c:a","pcm_s16le",master)
            def cut(start,duration,name):
                ff("-ss",start,"-i",master,"-t",duration,"-c:v","png","-c:a","pcm_s16le",name)
            cut(0,5,original); cut(1,2,contained); cut(4,4,partial)
            shutil.copyfile(original,duplicate)
            ff("-i",original,"-vf","drawbox=x=0:y=0:w=160:h=120:color=black:t=fill:enable='eq(n,40)'",
               "-c:v","png","-c:a","copy",changed)
            ff("-i",original,"-f","lavfi","-i","sine=frequency=800:sample_rate=48000:duration=5",
               "-map","0:v:0","-map","1:a:0","-c:v","copy","-c:a","pcm_s16le",changed_audio)
            ff("-f","lavfi","-i","testsrc2=size=720x480:rate=30000/1001:duration=2",
               "-f","lavfi","-i","sine=frequency=773:sample_rate=48000:duration=2",
               "-pix_fmt","yuv411p","-c:v","dvvideo","-c:a","pcm_s16le","-shortest",source)
            source.with_suffix(".IDX").write_bytes(b"sidecar")
            ff("-i",source,"-t","0.8","-vf","yadif","-c:v","prores_ks","-c:a","pcm_s16le",derivative)
            ff("-i",source,"-vf","yadif=mode=1","-c:v","prores_ks","-c:a","pcm_s16le",bob)
            broken.write_bytes(b"not a movie")
            before={p.name:v.digest(p) for p in root.iterdir()}
            self.assertEqual(v.main([str(root),"--output",str(report_dir)]),0)
            self.assertEqual(before,{p.name:v.digest(p) for p in root.iterdir()})
            data=json.loads((report_dir/"report.json").read_text())
            self.assertTrue((report_dir/"report.html").exists())
            pairs=data["pairs"]
            self.assertTrue(any(p["type"]=="byte-identical" for p in pairs))
            bad=next(p for p in pairs if {p["a"],p["b"]}=={original.name,changed.name})
            self.assertFalse(bad["verified"])
            self.assertIn([40,41],bad["mismatch_frames"])
            bad_audio=next(p for p in pairs if {p["a"],p["b"]}=={original.name,changed_audio.name})
            self.assertFalse(bad_audio["verified"])
            self.assertEqual(bad_audio["audio"]["status"],"PCM mismatch or incomplete")
            self.assertFalse(any(c["candidate"] in (changed.name,changed_audio.name) for c in data["candidates"]))
            self.assertTrue(any(p["type"]=="2x-rate approximate overlap" and
                                {p["a"],p["b"]}=={source.name,bob.name} for p in pairs))
            pair=next(p for p in pairs if {p["a"],p["b"]}=={original.name,contained.name})
            self.assertEqual(pair["type"],"contained overlap")
            self.assertEqual(pair["exact_frames"],50)
            self.assertEqual(pair["audio"]["status"],"exact PCM")
            self.assertTrue(any(p["type"]=="partial overlap" and {p["a"],p["b"]}=={original.name,partial.name} for p in pairs))
            self.assertTrue(any(c["candidate"]==contained.name for c in data["candidates"]))
            self.assertFalse(any(c["candidate"]==partial.name for c in data["candidates"]))
            self.assertTrue(any(p["status"]=="possible truncated derivative" for p in data["provenance"]))
            self.assertTrue(any(c["path"]==broken.name and c["issues"] for c in data["clips"]))
            self.assertEqual(data["sidecars"][0]["path"],source.with_suffix(".IDX").name)
            self.assertTrue(all(c["keeper"] not in {x["candidate"] for x in data["candidates"]} for c in data["candidates"]))


if __name__=="__main__":
    unittest.main()
