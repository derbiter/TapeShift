import contextlib
from fractions import Fraction
import io
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import tapeshift_finder as finder
import tapeshift_manifest as manifest
import tapeshift_pilot as pilot
import tapeshift_review as review
import tapeshift_verify as verify
from tapeshift_dv import timecode


def tags(*values):
    return plistlib.dumps(list(values),fmt=plistlib.FMT_BINARY)


class TagTests(unittest.TestCase):
    def test_names_are_not_classifications(self):
        self.assertEqual(finder.parse(tags("Red","Rouge"),None)["status"],"other")
        self.assertEqual(finder.parse(tags("Keep\n6","Rouge\n4"),None)["status"],"red")
        self.assertEqual(finder.parse(tags("赤\n5"),None)["status"],"yellow")
        self.assertEqual(finder.parse(tags("red\n5","yellow\n6"),None)["status"],"conflict")
        self.assertEqual(finder.parse(None,None)["status"],"untagged")

    def test_legacy_and_conflict(self):
        info = bytearray(32)
        info[9] = 6 << 1
        self.assertEqual(finder.parse(None,info)["status"],"red")
        self.assertEqual(finder.parse(tags("red\n5"),info)["status"],"conflict")

    def test_broken_or_unsupported(self):
        for bad in (b"malformed",tags("bad\n9"),plistlib.dumps([42])):
            with patch.object(finder,"attribute",side_effect=[bad,None]):
                self.assertEqual(finder.read(Path("x"))["status"],"malformed")
        with patch.object(finder,"attribute",side_effect=PermissionError):
            self.assertEqual(finder.read(Path("x"))["status"],"inaccessible")

    def test_inaccessible_tags_do_not_abort_report(self):
        clip = dict(path="capture.avi", issues=[], variant="source")
        report = dict(clips=[clip], candidates=[], pairs=[])
        with patch.object(finder, "attribute", side_effect=PermissionError("Denied")):
            result = finder.validate(report, Path("."))
        self.assertEqual(result["counts"], {"inaccessible": 1, "unresolved": 1})
        row = result["rows"][0]
        self.assertEqual(row["reason"], "inaccessible")
        self.assertEqual(row["read_error"], "Denied")

    def test_warning_order_and_escape(self):
        clips = [dict(path=name,issues=issues,variant="source") for name,issues in
                 (("yellow",["STA"]),("red",[]),("other",[]))]
        report = dict(clips=clips,candidates=[],pairs=[dict(a="yellow",b="red",frames=7)])
        with patch.object(finder,"read",side_effect=[dict(status=x) for x in ("yellow","red","conflict")]):
            data = finder.validate(report,Path("."))
        self.assertEqual(data["counts"]["warning"],3)
        self.assertEqual(data["rows"][0]["path"],"red")
        self.assertIn("healthier",data["rows"][0]["reason"])


class EvidenceTests(unittest.TestCase):
    def clip(self, values):
        return verify.Clip(Path("sample.mov"),frames=list(values),rate=Fraction(25),
                           perceptual=[(i*25165843, i%256) for i in values],sha=str(values))

    def test_insert_drop_and_uncovered(self):
        a = self.clip(range(80))
        b = self.clip([113]+list(range(22))+list(range(23,80))+[109])
        p = verify.compare(a,b)
        self.assertEqual(p["type"],"multiple matching regions")
        self.assertEqual(p["uncovered"]["a"],[[22,23]])
        self.assertEqual(p["uncovered"]["b"],[[0,1],[80,81]])
        self.assertFalse(p["verified"])

    def test_static_does_not_seed(self):
        a,b = self.clip([7]*100),self.clip([7]*40)
        self.assertIsNone(verify.compare(a,b))
        a.audio=b.audio=[dict(windows=[None]*100,sha256="a",rate=44100,channels=2,
                              samples=1102500,layout="stereo")]
        self.assertTrue(verify.audio_links(a,b)[0]["silent"])

    def test_recovery_range(self):
        a,b = self.clip(range(30)),self.clip(range(35))
        a.dv = dict(frames_checked=30,ranges={"video_sta":[[10,11]]})
        a.issues.append("STA")
        p = verify.compare(a,b)
        self.assertEqual(p["recovery_review"][0]["other_frames"],[10,11])
        self.assertFalse(p["verified"])

    def test_multi_offset_damage_in_both_directions(self):
        def clip(name, ranges):
            return dict(path=name,variant="source",frames=40,issues=["STA"],
                        dv=dict(status="review",frames_checked=40,ranges=dict(video_sta=ranges)))
        pair=dict(a="left",b="right",type="multiple matching regions",verified=False,
                  recovery_review=[],regions=[
                      dict(a=[0,10],b=[0,10],kind="decoded"),
                      dict(a=[11,20],b=[11,20],kind="decoded"),
                      dict(a=[22,30],b=[23,31],kind="decoded")])
        report=dict(clips=[clip("left",[[10,11]]),clip("right",[[21,22]])],pairs=[pair])
        review.explain(report)
        a,b=pair["recovery_review"]
        self.assertEqual(a["inspect_ranges"],[[10,11]])
        self.assertEqual(a["peer_markers"],[])
        self.assertEqual(b["mapping"],"unequal gaps")
        self.assertEqual(b["inspect_ranges"],[[20,22]])

    def test_sample_offset_change(self):
        from tapeshift_audio import sample_offsets
        with tempfile.TemporaryDirectory() as folder:
            a,b = Path(folder,"a.pcm"),Path(folder,"b.pcm")
            raw = b"".join(i.to_bytes(4,"little") for i in range(12000))
            a.write_bytes(raw)
            b.write_bytes(b"X"*12+raw[:24000]+b"Y"*20+raw[24000:])
            track = dict(a_start_sample=0,b_start_sample=0,samples=12000)
            hits = sample_offsets(dict(pcm=a,channels=1,rate=8000),dict(pcm=b),track)
            self.assertEqual({h["offset_samples"] for h in hits},{3,8})

    def test_identical_audio_with_bob_phase_does_not_need_scratch(self):
        from tapeshift_audio import annotate
        clip = SimpleNamespace(audio=[dict(samples=48000,sha256="same")])
        track = dict(a_start_sample=800,b_start_sample=0,mismatch_seconds_relative=[[0,1]])
        pair = dict(verified=False,audio=dict(tracks=[track]))
        annotate(clip,clip,pair,lambda *args:self.fail("Unnecessary PCM extraction"))
        self.assertEqual(track["whole_track_match"]["delta_from_video"],800)
        self.assertFalse(pair["verified"])
        self.assertTrue(track["mismatch_seconds_relative"])

    def test_adjusted_samples_do_not_promote_verification(self):
        from tapeshift_audio import annotate
        from hashlib import sha256
        with tempfile.TemporaryDirectory() as folder:
            raw = b"".join(i.to_bytes(4,"little") for i in range(12000))
            def audio(name, data):
                path = Path(folder,name)
                path.write_bytes(data)
                return dict(pcm=path,channels=1,rate=8000,sha256=sha256(data).hexdigest(),
                            samples=len(data)//4)

            a = SimpleNamespace(audio=[audio("left",raw)])
            for shift in (0,3):
                b = SimpleNamespace(audio=[audio("right",bytes(shift*4)+raw+bytes(12))])
                track = dict(samples=11996,a_start_sample=0,b_start_sample=0,
                             mismatch_seconds_relative=[[0,1]] if shift else [])
                pair = dict(verified=False,audio=dict(tracks=[track]))
                annotate(a,b,pair,lambda *args:None)
                self.assertEqual(track["additional_exact_interval"]["b_samples"],[shift,12000+shift])
                self.assertTrue(track["additional_exact_interval"]["full_a"])
                self.assertFalse(pair["verified"])

    def test_drop_frame_clock(self):
        block=bytearray(12000)
        block[110:115]=bytes.fromhex("13 69 59 00 00")
        before=timecode(block,True)
        block[110:115]=bytes.fromhex("13 42 00 01 00")
        self.assertEqual(timecode(block,True)[0],before[0]+1)
        block[111]=0x40
        self.assertIsNone(timecode(block,True))

    def test_sony_unset_date_and_shared_index(self):
        self.assertIsNone(review.sony_name(Path("11_0123_0000-00-00_000000.avi"))["clock"])
        self.assertIsNone(review.sony_name(Path("11_0123_2023-02-29_013001.avi"))["clock"])
        with tempfile.TemporaryDirectory() as folder:
            idx=Path(folder,"test.IDX")
            block=b"DT"+bytes([23,2,28,1,30,1])+bytes(4)
            idx.write_bytes(b"INDXV200"+bytes(4)+b"0002"+block+(5).to_bytes(4,"big")+
                            block+(6).to_bytes(4,"big"))
            hints=review.index_hints(idx)
            self.assertEqual(len(hints["entries"]),2)
            clips = [dict(path=f"clip-{i}.avi",frames=i,variant="source",bytes=4250000000)
                     for i in (5,6)]
            data = review.sony(dict(clips=clips,sidecars=[dict(path=idx.name,index=hints)]))
            self.assertTrue(all(r["near_split_limit"] and len(r["entry_hints"])==1
                                for r in data["recordings"]))
            idx.write_bytes(b"unrecognized")
            self.assertEqual(review.index_hints(idx)["format"],"unknown")

    def test_size_is_only_a_scheduling_hint(self):
        paths = list(map(Path,("a.avi","b.avi","c.avi","d.avi")))
        stamps = dict(zip(paths,[(9,),(9,),(1,),(9,)]))
        self.assertEqual(verify.scan_order(paths,stamps),[0,2,1,3])

    def test_scope_and_relocation(self):
        old=dict(root="root",scope=dict(roots=["a"]),clips=[dict(path="one",sha256="abc")],
                 sidecars=[],skipped=[])
        new=dict(old,clips=[])
        self.assertIn("missing at previous",review.changes(old,new)[0]["status"])
        new["scope"]=dict(roots=["b"])
        self.assertIn("outside",review.changes(old,new)[0]["status"])
        new["clips"]=[dict(path="two",sha256="abc")]
        self.assertEqual(review.changes(old,new)[0]["matches"],["two"])

    def test_no_room(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/"source.avi"
            path.touch()
            with patch.object(pilot,"probe_budget",return_value=(123,100,[])), \
                    patch("shutil.disk_usage",return_value=SimpleNamespace(free=1)):
                with self.assertRaisesRegex(ValueError,"Insufficient"):
                    pilot.preflight([root],[path],root,{".avi"})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class ArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.a,self.b,self.output=[self.base/d for d in ("one","two","report")]
        self.a.mkdir()
        self.b.mkdir()
        self.nested=self.a/"子 folder"
        self.nested.mkdir()
        self.clip=self.nested/"<scene>.mov"
        self.copy=self.b/"<scene>.mov"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=128x96:r=25:d=1",
                        "-f","lavfi","-i","sine=frequency=400:duration=1","-f","lavfi","-i",
                        "anullsrc=channel_layout=stereo:sample_rate=48000:d=1","-map","0:v",
                        "-map","1:a","-map","2:a","-c:v","png","-c:a","pcm_s16le",str(self.clip)],
                       check=True)
        shutil.copyfile(self.clip,self.copy)
        self.args=[str(self.a),str(self.nested),str(self.b),str(self.a),"--output",str(self.output),
                   "--finder-tags","--previews","0"]

    def run_scan(self,*extra):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(verify.main(self.args+list(extra),pilot=True),0)
        page=Path(out.getvalue().strip())
        self.assertIn("&lt;scene&gt;",page.read_text())
        self.assertNotIn("<scene>",page.read_text())
        return json.loads(page.with_suffix(".json").read_text())

    def test_multiple_roots_audio_and_tag_refresh(self):
        snapshot = {p:(verify.snapshot(p),verify.digest(p)) for p in (self.clip,self.copy)}
        with patch.object(finder,"read",side_effect=[dict(status=x) for x in ("yellow","red")]):
            first=self.run_scan()
        self.assertEqual(len(first["scope"]["roots"]),2)
        paths = {str(self.clip),str(self.copy)}
        self.assertEqual(set(first["recommendations"]),paths)
        self.assertEqual({r["path"] for r in first["finder"]["rows"]},paths)
        self.assertEqual({p["path"] for r in first["finder"]["rows"] for p in r["peers"]},paths)
        self.assertEqual(len(first["clips"]),2)
        self.assertEqual(len(first["clips"][0]["audio"]),2)
        self.assertTrue(first["clips"][0]["audio"][1]["digital_silence_samples"])
        self.assertEqual(first["finder"]["counts"]["agreement"],2)
        with patch.object(finder,"read",side_effect=[dict(status=x) for x in ("red","yellow")]):
            second=self.run_scan("--resume")
        self.assertEqual(second["cache"]["hits"],2)
        self.assertEqual(second["finder"]["counts"]["warning"],2)
        for k in ("pairs","candidates","recommendations","audio_matches"):
            self.assertEqual(first[k],second[k])
        self.assertEqual(snapshot,{p:(verify.snapshot(p),verify.digest(p)) for p in snapshot})

    def test_selected_extensions_and_historical_links(self):
        first=self.run_scan()
        (self.a/"not-a-video.avi").write_bytes(b"unselected")
        self.args.extend(["--media-extension","mov","--compare-report",str(self.output/"report.json")])
        second=self.run_scan("--resume")
        self.assertEqual(first["candidates"],second["candidates"])
        self.assertEqual(len(second["clips"]),2)
        self.assertEqual({r["hash_type"] for r in second["prior_content_links"]},{"file","PCM"})
        for row in second["prior_content_links"]:
            self.assertEqual({row["previous"],row["current"]},{str(self.clip),str(self.copy)})

    def test_compare_legacy_report_uses_its_disconnected_root(self):
        old = self.base/"offline"
        prior = self.base/"old.json"
        saved = dict(schema=3, root=str(old), sidecars=[], clips=[
            dict(path=self.clip.name, sha256=verify.digest(self.clip), bytes=self.clip.stat().st_size)])
        prior.write_text(json.dumps(saved))
        result = self.run_scan("--compare-report", str(prior))
        previous = str(old/self.clip.name)
        self.assertEqual({r["previous"] for r in result["prior_content_links"]}, {previous})
        change, = result["inventory_changes"]
        self.assertEqual(change["previous"], previous)
        self.assertEqual(set(change["matches"]), {str(self.clip), str(self.copy)})
        self.assertFalse(old.exists())

    def test_output_under_second_root_and_root_link(self):
        with self.assertRaises(SystemExit):
            verify.main([str(self.a),str(self.b),"--output",str(self.b/"unsafe")])
        link=self.base/"alias"
        link.symlink_to(self.a,target_is_directory=True)
        with self.assertRaises(SystemExit):
            verify.main([str(link),"--output",str(self.output)])
        self.assertFalse(self.output.exists())

    def test_relocated_manifest(self):
        src=self.a/"old.avi"
        src.write_bytes(b"fixture source")
        meta=dict(schema=manifest.LEGACY,source=dict(path=src.name,bytes=src.stat().st_size,
                  sha256=verify.digest(src)),derivative=dict(path="PRORES/old.mov",
                  bytes=self.copy.stat().st_size,sha256=verify.digest(self.copy)),
                  created_utc="",ffmpeg="",settings={},checks={})
        src.rename(self.a/"new.avi")
        manifest.sidecar(self.copy).write_text(json.dumps(meta))
        with patch.object(finder,"read",return_value=dict(status="untagged")):
            result=self.run_scan()
        record=next(c["manifest"] for c in result["clips"] if c["path"]==str(self.copy))
        self.assertTrue(record["relocated"])
        self.assertEqual(record["record"]["source"]["path"],str(self.a/"new.avi"))
        self.assertEqual(record["record"]["derivative"]["path"],str(self.copy))
        self.assertEqual(json.loads(manifest.sidecar(self.copy).read_text()),meta)
        self.assertEqual(record["status"],"verified")

    def test_mutation_blocks_recommendations(self):
        def change(a,b,cache):
            self.copy.touch()
            return verify.compare(a,b)
        with patch.object(verify,"cached_comparison",side_effect=change):
            result=verify.audit(self.base,self.base)
        self.assertFalse(result["candidates"])
        self.assertTrue(result["skipped"])
