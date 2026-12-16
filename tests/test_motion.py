"""Synthetic A/B playback and read boundaries. No archive fixtures are needed."""
from contextlib import redirect_stdout
from copy import deepcopy
from fractions import Fraction
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tapeshift_guide import questions
import tapeshift_av as av
import tapeshift_motion as motion
from tapeshift_qc import report_html
import tapeshift_rerender as render
from tapeshift_windows import plan
from test_rerender import fixture


def example(root, length=100, changes=((98,100),)):
    report = fixture(root,4)
    for side,c in zip("ab",report["clips"]):
        name = str(root/f"take {side}.mov")
        report["recommendations"][name] = report["recommendations"].pop(c["path"])
        report["pairs"][0][side] = name
        c.update(path=name,variant="deinterlaced",frames=length,duration=length/25)
    report["pairs"][0].update(a_start=0,b_start=0,frames=length,exact_frames=length-2,
                              mismatch_frames=changes,audio={"status":"exact PCM"})
    return report


def windows(r, flip=False):
    item = questions(r)[0]
    if flip:
        item["files"].reverse()
    return plan(item,r,{c["path"]:c for c in r["clips"]})


class WindowTests(unittest.TestCase):
    def test_exact_tail_and_reversed_screen_order(self):
        r = example(Path("/example"))
        r["pairs"][0].update(b_start=30)
        r["clips"][1]["frames"] += 30
        before = deepcopy(r)
        w, = windows(r,True)
        self.assertEqual((w.starts,w.frames,w.cue),((30,0),100,98))
        self.assertEqual(w.marks,((98,100),))
        self.assertEqual(r,before)

    def test_short_clip_and_multiple_changes(self):
        w, = windows(example(Path("/example"),12,[(0,1),(10,12)]))
        self.assertEqual((w.frames,w.cue,w.total),(12,0,3))
        self.assertEqual(w.marks,((0,1),(10,12)))

    def test_long_change_sampled_duration(self):
        w = windows(example(Path("/example"),1100,[(250,1000)]))
        self.assertEqual([x.label for x in w],["Start","Middle","End"])
        self.assertEqual([x.starts[0] for x in w],[200,575,950])
        self.assertEqual(sum(y-x for s in w for x,y in s.marks),200)
        self.assertEqual(w[0].total,750)

    def test_unknown_offsets_and_different_frame_rates_withheld(self):
        r = example(Path("/example"))
        r["clips"][0]["rate"] = "50"
        self.assertEqual(windows(r),[])
        r["clips"][0]["rate"] = "25"
        p = r["pairs"][0]
        p.update(type="multiple matching regions",regions=[
            dict(a=[0,98],b=[0,98],kind="decoded"),
            dict(a=[100,101],b=[99,100],kind="decoded")])
        self.assertEqual(windows(r),[])
        p.update(type="contained overlap",mismatch_frames=[[99,101]])
        with self.assertRaises(ValueError):
            windows(r)

    def test_flanking_runs_bound_recovery_context(self):
        r = example(Path("/example"),300)
        for c in r["clips"]:
            c["variant"] = "source"
        p = r["pairs"][0]
        p.update(type="multiple matching regions",regions=[
            dict(a=[92,98],b=[102,108],kind="decoded"),
            dict(a=[100,104],b=[110,114],kind="decoded")],
            recovery_review=[dict(affected="a", inspect="b",kind="video_sta",
                                  mapping="flanking offset",affected_ranges=[[98,100]],
                                  inspect_ranges=[[108,110]])])
        w, = windows(r)
        self.assertEqual((w.starts,w.frames,w.cue),((92,102),12,6))
        p["regions"][1]["b"] = [111,115]
        self.assertFalse(windows(r))

    def test_audio_time_is_a_block_and_not_an_exact_gap(self):
        r = example(Path("/example"),100,[])
        r["pairs"][0].update(audio=dict(status="PCM mismatch or incomplete",
            tracks=[dict(mismatch_seconds_relative=[[1.75,2],[2,2.25]])]))
        w, = windows(r)
        self.assertEqual((w.kind,w.marks),("Sound block",((43,57),)))
        for c in r["clips"]:
            c["rate"]="30000/1001"
        w, = windows(r)
        self.assertEqual((w.rate,w.marks),(Fraction(30000,1001),((52,68),)))

    def test_six_second_change_includes_both_contexts(self):
        w, = windows(example(Path("/example"),400,[(75,225)]))
        self.assertEqual((w.starts,w.frames,w.cue),((25,25),250,50))
        self.assertEqual(w.marks,((50,200),))

    def test_tail_and_unknown_timing_never_filled(self):
        w, = windows(example(Path("/example")))
        clip = dict(streams=[dict(codec_type="video",start_time="0")],
                    audio=[dict(start="0",rate=48000,samples=190400,layout="stereo",channels=2)])
        notes = []
        track = av._audio(clip,0,w,1,0,notes)
        self.assertEqual(track["count"],190400)
        self.assertIn("33.33 ms",notes[0])
        clip["audio"][0]["start"] = None
        self.assertIsNone(av._audio(clip,0,w,1,0,notes))
        clip["audio"][0]["layout"] = "unknown"
        self.assertIsNone(av._audio(clip,0,w,1,0,notes))

    def test_audio_channels_and_relative_levels(self):
        w, = windows(example(Path("/example")))
        track = dict(rate=48000,channels=2,delay=0)
        left,right = av._peaks(bytes.fromhex("0000008000000020")*192000,track,w)
        self.assertEqual(set(left),{100})
        self.assertEqual(set(right),{25})

    def test_no_alignment_over_cadence_break(self):
        r = example(Path("/example"))
        r["clips"][0]["events"] = {"cadence_break_frames":[22]}
        self.assertFalse(windows(r))

    def test_audio_end_only_and_one_sample_rounding(self):
        r = example(Path("/example"),300,[])
        for c in r["clips"]:
            c["audio"] = [dict(rate=48000)]
        track = dict(exact=False,samples=300*1920-1600,mismatch_seconds_relative=[])
        r["pairs"][0].update(exact_frames=300,audio=dict(status="PCM mismatch or incomplete",tracks=[track]))
        w, = windows(r)
        self.assertEqual((w.kind,w.starts,w.marks),("Sound tail",(200,200),((99,100),)))
        track["samples"] = 300*1920-1
        self.assertTrue(all(w.kind != "Sound tail" for w in windows(r)))

    def test_context_only_for_verified_picture_coverage(self):
        r = example(Path("/example"),300,[])
        r["clips"][1]["frames"] += 60
        r["pairs"][0].update(b_start=60,exact_frames=300,verified=True)
        item = dict(pair=0,kind="copy",files=r["clips"])
        clips = {c["path"]:c for c in r["clips"]}
        excerpts = plan(item,r,clips)
        self.assertEqual([s.starts for s in excerpts],[(0,60),(200,260)])
        self.assertTrue(all(s.kind=="Shared footage" and s.total==0 and not s.marks for s in excerpts))
        r["pairs"][0].update(type="byte-identical")
        self.assertFalse(plan(item,r,clips))

    def test_cross_variant_or_codec_is_never_rendered(self):
        r = example(Path("/example"))
        item = dict(pair=0,kind="compare",files=r["clips"])
        clips = {c["path"]:c for c in r["clips"]}
        for variant in ("interlaced","source"):
            r["clips"][1]["variant"] = variant
            self.assertFalse(plan(item,r,clips))
        r["clips"][1].update(variant="deinterlaced",streams=[dict(codec_type="video",codec_name="prores")])
        r["clips"][0].update(streams=[dict(codec_type="video",codec_name="h264")])
        self.assertFalse(plan(item,r,clips))


class MediaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.media = self.work/"été & copies"
        self.media.mkdir()
        self.audit = self.work/"review"
        self.audit.mkdir()
        self.r = example(self.media)
        self.paths = [Path(c["path"]) for c in self.r["clips"]]

    def populate(self):
        for path,c in zip(self.paths,self.r["clips"]):
            path.write_bytes(b"placeholder")
            c.update(bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    def build(self):
        return motion.build(self.r,[self.media],self.audit,3)[0]

    @patch("tapeshift_motion.movie")
    def test_content_change_without_size_change(self,encode):
        self.populate()
        self.paths[0].write_bytes(b"replacement")
        self.assertIn("no longer matches",self.build()["notice"])
        encode.assert_not_called()

    @patch("tapeshift_motion.movie")
    def test_no_source_escape_or_symlink(self,encode):
        self.populate()
        outside = self.work/"elsewhere.avi"
        outside.write_bytes(b"placeholder")
        with self.assertRaises(ValueError),motion._recording(outside,[self.media]):
            self.fail()
        self.paths[0].unlink()
        self.paths[0].symlink_to(outside)
        self.assertFalse(self.build()["samples"])
        alias = self.media/"alias"
        alias.symlink_to(self.work,target_is_directory=True)
        with self.assertRaises(OSError),motion._recording(alias/outside.name,[self.media]):
            self.fail()
        encode.assert_not_called()

    def test_change_after_encode_blocks_publication(self):
        self.populate()
        def change(*args):
            self.paths[1].write_bytes(b"changed")
            return {},{}
        with patch.object(motion,"movie",side_effect=change), self.assertRaises(ValueError):
            self.build()
        self.assertFalse(list(self.audit.rglob("*.mp4")))

    def test_space_guard_and_explicit_authorization(self):
        self.populate()
        with patch.object(motion.shutil,"disk_usage") as space:
            space.return_value.free = 2
            with self.assertRaises(ValueError):
                self.build()
        with self.assertRaises(SystemExit):
            render.main(["--av-previews"])
        saved = self.audit/"report.json"
        saved.write_text(json.dumps(self.r))
        with self.assertRaises(SystemExit):
            render.main([str(saved),"--av-previews","--media-root",str(self.media),"--output",str(self.media/"page.html")])
        self.assertFalse((self.media/"page.html").exists())

    def test_reject_traversal_and_untrusted_asset(self):
        with self.assertRaises(ValueError):
            motion._asset(self.audit,"../private.mp4")
        fake = self.audit/("a"*64+".mp4")
        fake.write_bytes(b"not this digest")
        with self.assertRaises(ValueError):
            motion._asset(self.audit,fake.name)
        with self.assertRaises(ValueError),motion._recording(self.media/".."/"private.avi",[self.media]):
            self.fail()

    def test_recovery_after_interrupted_render(self):
        self.populate()
        with patch.object(motion,"movie",side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):
            self.build()
        self.assertFalse(list(self.audit.glob("motion-*")))
        self.assertEqual(motion.restore(self.r,self.audit),{})

    def test_reordered_queue_reopens_matching_pairs_only_and_shares_limit(self):
        self.populate()
        third = dict(self.r["clips"][1],path=str(self.media/"third.mov"))
        Path(third["path"]).write_bytes(b"placeholder")
        self.r["clips"].append(third)
        self.r["pairs"].append(dict(self.r["pairs"][0],b=third["path"]))
        cards = [dict(pair=i,files=[self.r["clips"][0],self.r["clips"][i+1]]) for i in range(2)]
        folder = motion._private(self.audit/motion.FOLDER)
        def entry(n):
            data = bytes([n])
            name = hashlib.sha256(data).hexdigest()+".mp4"
            (folder/name).write_bytes(data)
            return dict(samples=[dict(picture=name,tracks=[],stills=[],cue=n)]*2)
        first,second = entry(1),entry(2)
        with patch.object(motion,"questions",return_value=cards):
            motion._receipt(folder,motion._identity(self.r),{0:first})
            old = motion.restore(self.r,self.audit)[0]
            self.assertEqual(old["samples"][0]["cue"],1)
            self.assertEqual((old["saved"],old["omitted"]),(2,0))
            self.assertNotIn("planned",old)
            cards.reverse()
            self.assertEqual(motion.restore(self.r,self.audit),{})
            keys = motion._keys(self.r,cards)
            motion._receipt(folder,keys[0],second)
            motion._receipt(folder,keys[1],first)
            cards.reverse()
            restored = motion.restore(self.r,self.audit,limit=2)
            self.assertEqual([[s["cue"] for s in restored[i]["samples"]] for i in (0,1)],[[1],[2]])
            self.assertIn("limit",restored[0]["notice"])
            cards[0]["files"].reverse()
            self.assertEqual(list(motion.restore(self.r,self.audit)),[1])
            self.r["clips"][0]["sha256"] = "a"*64
            self.assertFalse(motion.restore(self.r,self.audit))

    def test_explicit_item_failure_and_disabled_preview_reasons(self):
        self.populate()
        with patch.object(motion,"_recording",side_effect=AssertionError):
            entry = motion.build(self.r,[self.media],self.audit,3,items=[2])[0]
            self.assertIn("--item 1",entry["notice"])
            self.assertIn("disabled",motion.prepare(self.r,[],self.audit,unittest.mock.Mock(previews=0))[0]["notice"])
        with patch.object(motion,"movie",side_effect=subprocess.TimeoutExpired("ffmpeg",1)):
            self.assertIn("ran out of time",self.build()["notice"])
        self.paths[1].unlink()
        self.assertIn("Reconnect",self.build()["notice"])

    def test_size_limit_and_no_cache(self):
        self.populate()
        def large(work,*args):
            path = work/"preview.mp4"
            path.write_bytes(bytes((1<<20)+1))
            name = av._name(path)
            return dict(picture=name,tracks=[],stills=[]),{name:path}
        with patch.object(motion,"movie",side_effect=large):
            entry = motion.build(self.r,[self.media],self.audit,2,budget=1,cache=False)[0]
        self.assertIn("budget",entry["notice"])
        self.assertFalse(list(self.audit.rglob("*.mp4")))
        self.assertFalse((self.audit/motion.FOLDER).exists())

    def test_json_cannot_inject_playback(self):
        self.r["motion"] = {"0":{"samples":[{"movie":"</template><script>bad()</script>"}]}}
        page = report_html(self.r)
        self.assertNotIn('<template class="excerpt"',page)
        self.assertNotIn("<script>bad()",page)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
    def test_real_cfr_encode_and_private_cli(self):
        if b" libx264 " not in subprocess.check_output(["ffmpeg","-hide_banner","-encoders"]):
            self.skipTest("libx264 unavailable")
        for i,(c,path) in enumerate(zip(self.r["clips"],self.paths)):
            source = "anullsrc=r=48000:cl=mono" if i else "sine=frequency=330:sample_rate=48000"
            subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","testsrc2=s=160x120:r=25",
                            "-f","lavfi","-i",source,"-t","4","-c:v","mpeg4","-threads","1",
                            "-c:a","pcm_s16le",str(path)],check=True)
            c.update(sha256=hashlib.sha256(path.read_bytes()).hexdigest(),bytes=path.stat().st_size,
                     streams=[dict(codec_type="video",start_time="0")],
                     audio=[dict(start="0",rate=48000,samples=192000,channels=1,layout="mono")])
        before = [p.stat().st_mtime_ns for p in self.paths]
        entry = self.build()
        self.assertTrue(entry["samples"],entry.get("notice"))
        sample, = entry["samples"]
        self.assertGreater(max(sample["tracks"][0]["peaks"][0]),0)
        self.assertEqual(max(sample["tracks"][1]["peaks"][0]),0)
        self.assertEqual([x["frame"] for x in sample["stills"]],[97,98,99])
        self.assertEqual(sample["cue"],98)
        saved = self.audit/"report.json"
        saved.write_text(json.dumps(self.r))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(render.main([str(saved),"--av-previews","--media-root",str(self.media)]),0)
        path = Path(out.getvalue().strip())
        page = path.read_text()
        self.assertIn('<template class="excerpt"',page)
        self.assertIn("media-src file:",page)
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.assertEqual(before,[p.stat().st_mtime_ns for p in self.paths])
        self.assertEqual([hashlib.sha256(p.read_bytes()).hexdigest() for p in self.paths],
                         [c["sha256"] for c in self.r["clips"]])
        self.assertEqual(set(self.media.iterdir()),set(self.paths))
        self.assertEqual(set(self.audit.iterdir()),{saved,path,self.audit/motion.FOLDER})
        with patch.object(motion,"movie",side_effect=AssertionError):
            self.assertTrue(self.build()["samples"])
        with patch("subprocess.run",side_effect=AssertionError),patch.object(motion,"_recording",side_effect=AssertionError):
            self.assertTrue(motion.restore(self.r,self.audit)[0]["samples"])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(render.main([str(saved)]),0)
        with patch.object(motion,"movie",side_effect=ValueError("cache miss")):
            self.r["pairs"][0]["mismatch_frames"] = [[96,98]]
            self.assertIn("cache miss",self.build()["notice"])
        self.r["pairs"][0]["mismatch_frames"] = [[98,100]]
        (self.audit/motion.FOLDER/sample["tracks"][0]["file"]).write_bytes(b"damaged")
        self.assertFalse(motion.restore(self.r,self.audit)[0]["samples"])
