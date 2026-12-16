"""Single-capture listening must preserve the exposed track and the DV marker position."""
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

import tapeshift_motion as motion
import tapeshift_solo as solo
from tapeshift_verify import scan


class MarkerTests(unittest.TestCase):
    def setUp(self):
        self.clip = dict(path="/card/solo.avi", variant="source", frames=500, rate="25",
                         streams=[dict(codec_type="video", codec_name="dvvideo", start_time="0")],
                         events={}, dv=dict(status="review", frames_checked=500,
                                             ranges=dict(audio_errors=[[230,231]])),
                         audio=[dict(codec="pcm_s16le", channels=1, layout="mono", start="0",
                                     rate=48000, samples=960000)])
        self.clips = {self.clip["path"]: self.clip}
        self.item = dict(files=[dict(path=self.clip["path"])], pair=None)

    def test_single_original_and_audio_marker_required(self):
        self.assertTrue(solo.is_solo(self.item,self.clips))
        self.assertFalse(solo.is_solo(dict(self.item, pair=0),self.clips))
        self.assertFalse(solo.is_solo(dict(self.item, files=self.item["files"]*2),self.clips))
        self.clip["variant"] = "interlaced"
        self.assertFalse(solo.is_solo(self.item,self.clips))
        self.clip["variant"] = "source"
        self.clip["dv"]["ranges"] = dict(video_sta=[[230,231]])
        self.assertEqual(solo.solo_plan(self.item,self.clips), [])
        self.clip["dv"]["events"] = [dict(kind="audio_errors",frame=230)]
        w, = solo.solo_plan(self.item,self.clips)
        self.assertEqual((w.starts,w.cue,w.marks), ((180,),50,((50,51),)))

    def test_edge_and_many_markers(self):
        self.clip["frames"] = self.clip["dv"]["frames_checked"] = 1300
        self.clip["dv"]["ranges"]["audio_errors"] = [[i,i+1] for i in range(0,1300,150)] + [[1299,1300]]
        windows = solo.solo_plan(self.item,self.clips)
        self.assertEqual(len(windows),6)
        self.assertEqual(windows[0].starts,(0,))
        self.assertEqual(windows[-1].starts[0]+windows[-1].frames,1300)
        self.assertTrue(all(w.starts[0]+w.cue < 1300 and w.marks for w in windows))

    def test_long_marker_cues_stay_inside_flagged_interval(self):
        self.clip["dv"]["ranges"]["audio_errors"] = [[75,425]]
        windows = solo.solo_plan(self.item,self.clips)
        self.assertEqual([w.starts[0]+w.cue for w in windows], [75,250,424])

    def test_incomplete_check_or_unreliable_timing_omits_playback(self):
        c = self.clip
        for change in (dict(rate="0"), dict(streams=[]), dict(events=dict(cadence_break_frames=[90])),
                       dict(dv=dict(c["dv"],status="incomplete")), dict(frames=499), dict(audio=[])):
            clips = {c["path"]:dict(c,**change)}
            self.assertTrue(solo.solo_unavailable(self.item,clips))
            self.assertEqual(solo.solo_plan(self.item,clips), [])
        for change in (dict(rate=None), dict(start=None), dict(start="N/A"), dict(samples=0),
                       dict(layout="stereo"), dict(channels=6), dict(codec="aac")):
            clips = {c["path"]:dict(c,audio=[dict(c["audio"][0],**change)])}
            self.assertTrue(solo.solo_unavailable(self.item,clips))
        w, = solo.solo_plan(self.item,self.clips)
        c["audio"][0]["samples"] = 400000
        with self.assertRaisesRegex(ValueError, "does not cover"):
            solo.solo_movie(None,[0],[c],w)

    @patch("tapeshift_solo.subprocess.run")
    def test_lost_clock_or_short_audio_must_not_be_padded(self, run):
        track = self.clip["audio"][0]
        proc = run.return_value
        proc.stdout = bytes(6)
        proc.stderr = (b"[ashowinfo@solo] pts:0 fmt:s16 channels:1 chlayout:mono rate:48000 nb_samples:1\n"
                       b"[ashowinfo@solo] pts:2 fmt:s16 channels:1 chlayout:mono rate:48000 nb_samples:2")
        with self.assertRaisesRegex(ValueError,"timing"):
            solo._decode(0,"avi",track,0,3)
        proc.stdout = bytes(4)
        with self.assertRaisesRegex(ValueError,"sample count"):
            solo._decode(0,"avi",track,0,3)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class SoloIntegration(unittest.TestCase):
    def test_avi_invalid_dif_and_distinct_stereo_pcm_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, output = base/"card", base/"results"
            root.mkdir()
            output.mkdir()
            path = root/"Take & audio.AVI"
            cmd = ["ffmpeg","-nostdin","-v","error"]
            subprocess.run(cmd+["-f","lavfi","-i","testsrc2=s=720x480:r=30000/1001:d=5",
                "-f","lavfi","-i","aevalsrc=0.1*sin(2*PI*440*t)|0.2*sin(2*PI*100*t):s=48000:d=5",
                "-map","0:v","-map","1:a","-c:v","dvvideo","-pix_fmt","yuv411p","-threads:v","1",
                "-c:a","pcm_s16le","-shortest",str(path)], check=True)
            # Introduce one invalid DV audio block into the synthetic video packet.
            # The independent AVI PCM stream is still available for listening.
            packets = json.loads(subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0",
                                  "-show_entries","packet=pos","-of","json",str(path)]))["packets"]
            with path.open("r+b") as f:
                f.seek(int(packets[76]["pos"])+6*80+3)
                f.write(bytes([0x50,0,0,0,0])+b"\x80\x00"*36)
            clip = scan(path,base,0).summary(root)
            clip["path"] = str(path)
            self.assertEqual(clip["dv"]["ranges"]["audio_errors"], [[76,77]])
            report = dict(schema=4,root=str(root),clips=[clip],pairs=[],candidates=[],skipped=[],provenance=[])
            before = deepcopy(report)
            entry = motion.build(report,[root],output)[0]
            sample, = entry["samples"]
            self.assertEqual(sample["starts"][0]+sample["cue"],76)
            self.assertEqual(sample["first_sample"],round(Fraction(16*48000*1001,30000)))
            self.assertNotIn("picture",sample)
            self.assertIn("separate",sample["notes"][0])
            if not clip["audio"][0]["layout"]:
                self.assertIn("unconfirmed",sample["notes"][1])
            wav = output/entry["folder"]/sample["solo"]
            self.assertEqual(wav.name,hashlib.sha256(wav.read_bytes()).hexdigest()+".wav")
            audio = subprocess.check_output(cmd+["-i",str(path),"-map","0:a:0","-c:a","copy","-f","s16le","-"])
            with wave.open(str(wav),"rb") as w:
                self.assertEqual((w.getframerate(),w.getnchannels(),w.getsampwidth()), (48000,2,2))
                start = sample["first_sample"]*4
                self.assertEqual(w.readframes(w.getnframes()),audio[start:start+sample["samples"]*4])
            with patch("tapeshift_motion.solo_movie",side_effect=AssertionError("cache missed")):
                self.assertEqual(motion.build(report,[root],output)[0]["samples"][0]["solo"],wav.name)
                with patch("tapeshift_motion._recording",side_effect=AssertionError("read on restore")):
                    self.assertEqual(motion.restore(report,output)[0]["samples"][0]["solo"],wav.name)
            self.assertEqual(report,before)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),clip["sha256"])
            with path.open("r+b") as f:
                f.write(b"bad!")
            self.assertFalse(motion.build(report,[root],output)[0]["samples"])
