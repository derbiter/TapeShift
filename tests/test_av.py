"""Exercise actual FFmpeg files, including independent stereo tracks and field clocks."""
from array import array
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tapeshift_motion as av
from tapeshift_guide import questions
from tapeshift_verify import main as verify
from tapeshift_windows import Window
from test_motion import example


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class PlaybackIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        encoders = subprocess.check_output(["ffmpeg","-hide_banner","-encoders"])
        if b" libx264 " not in encoders or b" aac " not in encoders:
            raise unittest.SkipTest("libx264 and AAC required")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.media = self.root/("originals & été " + "図"*40)
        self.media.mkdir()
        self.audit = self.root/"audit"
        self.audit.mkdir()
        self.paths = [self.media/f"capture {x}_deinterlaced.mov" for x in "AB"]

    def fixture(self,case,duration=4):
        data = example(self.media,duration*25)
        pair = data["pairs"][0]
        pair.update(a=str(self.paths[0]),b=str(self.paths[1]))
        data["recommendations"] = dict.fromkeys(map(str,self.paths),"Keep")
        for side,(path,clip) in enumerate(zip(self.paths,data["clips"])):
            source_length = duration + int(case=="partial" and side==1)
            cmd = ["ffmpeg","-nostdin","-v","error","-f","lavfi","-i",
                   f"testsrc2=s=160x120:r=25:d={source_length}"]
            length = duration-.04 if case=="tail" and side else duration
            audio = ["0.25*sin(440*2*PI*t)|0.1*sin(330*2*PI*t)"]
            if case == "sound":
                # One constant nonzero channel makes the first and last
                # silence samples deterministic, including zero crossings.
                right = "if(between(n,84000,107999),0,0.2)" if side else "0.2"
                audio.append("0.125|"+right)
                pair.update(mismatch_frames=[],audio=dict(status="PCM mismatch or incomplete",
                    tracks=[dict(mismatch_seconds_relative=[]),dict(mismatch_seconds_relative=[[1,2],[2,3]])]))
            for samples in audio:
                cmd += ["-f","lavfi","-i",f"aevalsrc=exprs='{samples}':s=48000:d={length}"]
            if case=="freeze":
                pair.update(mismatch_frames=[[250,1000]])
                if side:
                    cmd += ["-filter_complex","[0:v]split[l][r];[l][r]freezeframes=first=250:last=999:replace=250[v]",
                            "-map","[v]"]
                else:
                    cmd += ["-map","0:v"]
            else:
                cmd += ["-map","0:v"]
                if case=="partial" and side:
                    # B begins one second into A and continues one second later.
                    pair.update(type="partial overlap",a_start=25,frames=75,exact_frames=73,
                                mismatch_frames=[[73,75]])
                    cmd += ["-vf","trim=start_frame=25,setpts=PTS-STARTPTS,"
                            "drawbox=0:0:iw:40:color=red:t=fill:enable='between(n,73,74)'"]
                if case=="tail" and side:
                    cmd += ["-vf","drawbox=0:0:iw:40:color=red:t=fill:enable='gte(n,98)'"]
            for i in range(len(audio)):
                cmd += ["-map",f"{i+1}:a"]
            cmd += ["-threads","1","-c:v","prores_ks","-profile:v","0","-c:a","pcm_s16le",str(path)]
            subprocess.run(cmd,check=True)
            clip.update(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                        bytes=path.stat().st_size,streams=[dict(codec_type="video",start_time="0",
                        codec_name="prores",r_frame_rate="25/1",avg_frame_rate="25/1",nb_frames=duration*25)],
                        audio=[dict(rate=48000,layout="stereo",channels=2,codec="pcm_s16le",
                                    start="0",samples=round(length*48000)) for _ in audio])
        return data

    def test_true_tail_stills_and_separate_sound(self):
        r = self.fixture("tail")
        entry = av.build(r,[self.media],self.audit,1)[0]
        self.assertTrue(entry["samples"],entry.get("notice"))
        s, = entry["samples"]
        self.assertEqual(s["cue"],98)
        stills = s["stills"]
        self.assertEqual([t["frame"] for t in stills],[97,98,99])
        self.assertEqual(*stills[0]["images"])
        self.assertNotEqual(*stills[1]["images"])
        self.assertNotEqual(*stills[2]["images"])
        self.assertIn("40.00 ms",s["notes"][0])
        self.assertEqual(s["tracks"][1]["count"],190080)
        self.assertEqual([v["channels"] for v in s["tracks"]],[2,2])

    def test_partial_overlap_uses_distinct_source_positions(self):
        r = self.fixture("partial")
        entry = av.build(r,[self.media],self.audit,1)[0]
        self.assertTrue(entry["samples"],entry.get("notice"))
        s, = entry["samples"]
        self.assertEqual(s["starts"],(25,0))
        self.assertEqual(s["frames"],75)
        self.assertEqual([start+s["cue"] for start in s["starts"]],[98,73])
        self.assertEqual(*s["stills"][0]["images"])
        self.assertNotEqual(*s["stills"][1]["images"])
        self.assertEqual([t["first"] for t in s["tracks"]],[48000,0])

    def test_half_second_gap_second_stereo_track(self):
        r = self.fixture("sound")
        entry = av.build(r,[self.media],self.audit,1)[0]
        self.assertTrue(entry["samples"],entry.get("notice"))
        sample, = entry["samples"]
        a0,a1,b0,b1 = sample["tracks"]
        self.assertIsNone(a0["pcm"])
        self.assertEqual((a1["pcm"]["first"],a1["pcm"]["end"]),(1.75,2.25))
        self.assertEqual(a1["peaks"][0],b1["peaks"][0])
        self.assertGreater(a1["peaks"][1][180],0)
        self.assertEqual(b1["peaks"][1][180],0)
        self.assertNotEqual(a1["file"],b1["file"])
        # Decode the actual listening assets and check isolation after AAC.
        for track in (a1,b1):
            path = self.audit/av.FOLDER/track["file"]
            raw = subprocess.check_output(["ffmpeg","-v","error","-i",str(path),"-map","0:a",
                                           "-f","s16le","-c:a","pcm_s16le","-"])
            samples = array("h",raw)[180000:200000]
            self.assertGreater(max(samples[::2]),1000)
            if track is b1:
                self.assertLess(max(map(abs,samples[1::2])),100)
            else:
                self.assertGreater(max(samples[1::2]),2000)

    def test_silent_dv_previews_keep_the_last_frame_and_full_duration(self):
        for height,pix,rate in ((576,"yuv420p",Fraction(25)),(480,"yuv411p",Fraction(30000,1001))):
            with self.subTest(rate=rate):
                work = self.audit/str(height)
                work.mkdir()
                paths = [self.media/f"{height}-{side}.avi" for side in "AB"]
                window = Window((0,0),30,rate,((28,30),),28,"Change","Picture",2,0)
                for path,change in zip(paths,("",",drawbox=40:40:16:8:black:t=fill:enable='gte(n,28)'")):
                    subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i",
                                    f"testsrc2=s=720x{height}:r={rate}","-frames:v","30",
                                    "-vf",f"format={pix}{change}","-threads","1","-c:v","dvvideo",
                                    str(path)],check=True)
                clips = [dict(path=str(p),streams=[dict(codec_type="video",width=720,height=height)])
                         for p in paths]
                with paths[0].open("rb") as a, paths[1].open("rb") as b:
                    sample,assets = av.movie(work,(a.fileno(),b.fileno()),clips,window)
                probe = json.loads(subprocess.check_output([
                    "ffprobe","-v","error","-select_streams","v:0","-show_entries",
                    "stream=duration_ts,time_base:frame=best_effort_timestamp","-of","json",
                    str(assets[sample["picture"]])]))
                stream = probe["streams"][0]
                tick = Fraction(stream["time_base"])
                self.assertEqual([f["best_effort_timestamp"]*tick for f in probe["frames"]],
                                 [n/rate for n in range(window.frames)])
                self.assertEqual(stream["duration_ts"]*tick,window.frames/rate)

    def test_30_second_freeze_and_resuming_an_interruption(self):
        r = self.fixture("freeze",44)
        encode = av.movie
        calls = []
        def interrupt(*args):
            calls.append(True)
            if len(calls)==2:
                raise KeyboardInterrupt
            return encode(*args)
        with patch.object(av,"movie",side_effect=interrupt),self.assertRaises(KeyboardInterrupt):
            av.build(r,[self.media],self.audit,3)
        with patch.object(av,"movie",wraps=encode) as renderer:
            entry = av.build(r,[self.media],self.audit,3)[0]
        self.assertEqual(renderer.call_count,2)
        samples = entry["samples"]
        self.assertEqual([s["starts"][0] for s in samples],[200,575,950])
        self.assertTrue(all(s["seek"] for s in samples))
        self.assertEqual(sum(b-a for s in samples for a,b in s["marks"]),200)
        self.assertEqual(samples[0]["total"],750)

    def test_duplicate_and_real_scan_verdict_parity(self):
        self.fixture("tail")
        shutil.copyfile(self.paths[0],self.media/"copy_deinterlaced.mov")
        before = {p:hashlib.sha256(p.read_bytes()).digest() for p in self.media.iterdir()}
        data = []
        for count in (0,2):
            out = self.root/f"output-{count}"
            args = [str(self.media),"--output",str(out),"--previews",str(count),"--av-previews","--no-cache"]
            self.assertEqual(verify(args),0)
            self.assertEqual(any(out.glob("av-*")),bool(count))
            data.append(json.loads((out/"report.json").read_bytes()))
            page = (out/"report.html").read_text()
            self.assertIn("Byte-identical pairs",page)
            self.assertEqual('<template class="excerpt"' in page,bool(count))
        for k in ("pairs","candidates","recommendations","summary"):
            self.assertEqual(data[0][k],data[1][k])
        self.assertEqual([q["pair"] for q in questions(data[0])],[q["pair"] for q in questions(data[1])])
        self.assertEqual(before,{p:hashlib.sha256(p.read_bytes()).digest() for p in self.media.iterdir()})
        self.assertEqual(data[0]["tapeshift"],"2.0.0-dev.1")

    def test_missing_source_and_untrusted_recording_paths(self):
        r = self.fixture("tail")
        self.paths[1].unlink()
        with patch.object(av,"movie",side_effect=AssertionError):
            self.assertFalse(av.build(r,[self.media],self.audit,2)[0]["samples"])
        r["clips"][1]["path"] = r["clips"][0]["path"]
        with self.assertRaises(ValueError):
            av.build(r,[self.media],self.audit,2)
