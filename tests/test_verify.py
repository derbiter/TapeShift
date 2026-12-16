import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import tapeshift_verify as v


class UnitTests(unittest.TestCase):
    def test_identity(self):
        path=Path("2001-02-03_040506_abcdef01_deinterlaced.mov")
        self.assertEqual(v.identity(path),("2001-02-03_040506_abcdef01",
                         "2001-02-03_040506","abcdef01","deinterlaced"))
        self.assertEqual(v.identity(Path("2001-02-03_040506.avi"))[-1],"source")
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
    def test_original_and_export_copies_have_independent_verdicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            root=base/"recordings"
            root.mkdir()
            original=root/"01_0001_2001-02-03_040506.AVI"
            render=root/"01_0001_2001-02-03_040506_12345678_interlaced.mov"
            subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i",
                            "testsrc2=size=160x120:duration=2:rate=25","-f","lavfi","-i",
                            "sine=frequency=650:sample_rate=48000:duration=2",
                            "-c:v","png","-c:a","pcm_s16le",str(original)],check=True)
            subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(original),
                            "-c","copy",str(render)],check=True)
            shutil.copyfile(original,root/"backup.avi")
            shutil.copyfile(render,root/"copy_interlaced.mov")
            shutil.copyfile(render,root/"copy_deinterlaced.mov")
            out=base/"audit"
            self.assertEqual(v.main([str(root),"--output",str(out)]),0)
            scan=json.loads((out/"report.json").read_text())
            self.assertEqual(len(scan["pairs"]),2)
            self.assertTrue(all(p["type"]=="byte-identical" for p in scan["pairs"]))
            self.assertEqual(scan["potential_logical_bytes"], render.stat().st_size)
            candidate, = scan["candidates"]
            self.assertEqual({candidate["keeper"],candidate["candidate"]},
                             {str(render),str(root/"copy_interlaced.mov")})
            self.assertIn("Keep both originals",(out/"report.html").read_text())

    def test_real_decodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve(); root=base/"media"; root.mkdir(); report_dir=base/"report"
            original=root/"2001-02-03_040506_12345678_interlaced.mov"
            contained=root/"2001-02-03_040506_87654321_interlaced.mov"
            duplicate=root/"copy_interlaced.mov"
            partial=root/"partial_interlaced.mov"
            source=root/"2001-02-04_040506.avi"
            derivative=root/"2001-02-04_040506_deinterlaced.mov"
            broken=root/"corrupt.mov"
            changed=root/"changed_interlaced.mov"
            changed_audio=root/"changed_audio_interlaced.mov"
            bob=root/"2001-02-04_040506_bob_deinterlaced.mov"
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
            # A mostly static test pattern can collapse to one 9x8 signature
            # after bob deinterlacing. Keep motion visible at fingerprint scale.
            ff("-f","lavfi","-i","testsrc2=size=720x480:rate=30000/1001:duration=2,"
               "scroll=horizontal=0.01",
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
            self.assertEqual(data["schema"],4)
            self.assertIn(str(original),(report_dir/"report.html").read_text())
            pairs=data["pairs"]
            self.assertTrue(any(p["type"]=="byte-identical" for p in pairs))
            bad=next(p for p in pairs if {p["a"],p["b"]}=={str(original),str(changed)})
            self.assertFalse(bad["verified"])
            self.assertIn([40,41],bad["mismatch_frames"])
            bad_audio=next(p for p in pairs if {p["a"],p["b"]}=={str(original),str(changed_audio)})
            self.assertFalse(bad_audio["verified"])
            self.assertEqual(bad_audio["audio"]["status"],"PCM mismatch or incomplete")
            self.assertFalse(any(c["candidate"] in (str(changed),str(changed_audio)) for c in data["candidates"]))
            row=next(r for r in data["provenance"] if r.get("derivative")==str(bob))
            self.assertTrue(any(e["type"]=="2x-rate approximate overlap" and not e["verified"] and
                                e["source"]==str(source) for e in row["content_evidence"]))
            variants = {c["path"]:c["variant"] for c in data["clips"]}
            for p in pairs+data["audio_matches"]:
                self.assertEqual(variants[p["a"]],variants[p["b"]])
            pair=next(p for p in pairs if {p["a"],p["b"]}=={str(original),str(contained)})
            self.assertEqual(pair["type"],"contained overlap")
            self.assertEqual(pair["exact_frames"],50)
            self.assertEqual(pair["audio"]["status"],"exact PCM")
            self.assertTrue(any(p["type"]=="partial overlap" and {p["a"],p["b"]}=={str(original),str(partial)} for p in pairs))
            self.assertTrue(any(c["candidate"]==str(contained) for c in data["candidates"]))
            self.assertFalse(any(c["candidate"]==str(partial) for c in data["candidates"]))
            self.assertTrue(any(p["status"]=="possible truncated derivative" for p in data["provenance"]))
            self.assertTrue(any(c["path"]==str(broken) and c["issues"] for c in data["clips"]))
            self.assertEqual(data["sidecars"][0]["path"],str(source.with_suffix(".IDX")))
            self.assertTrue(all(c["keeper"] not in {x["candidate"] for x in data["candidates"]} for c in data["candidates"]))


if __name__=="__main__":
    unittest.main()
