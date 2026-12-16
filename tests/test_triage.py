"""Original-only review, using synthetic scan evidence and no media access."""
from copy import deepcopy
import unittest

from tapeshift_review import explain
from tapeshift_triage import triage


def source(name="one.avi", **ranges):
    return dict(path=f"/Offline/{name}", variant="source", rate="25", frames=200,
                issues=["DV marker"] if ranges else [], events={},
                dv=dict(status="review" if ranges else "checked", frames_checked=200, ranges=ranges))


def pair(a,b,**overrides):
    result = dict(type="full overlap",a=a["path"],b=b["path"],a_start=0,b_start=0,frames=200,
                  regions=[dict(a=[0,5],b=[0,5],kind="decoded")], verified=False,
                  recovery_review=[dict(affected="a",inspect="b",frames=[9,10],other_frames=[9,10],
                                        kind="video_sta")])
    result.update(overrides)
    return result


class TriageTests(unittest.TestCase):
    def test_union_repeats_and_source_isolation(self):
        first=source(video_sta=[[10,20],[30,42]],audio_errors=[[18,22]])
        first["events"].update(repeated_frames=[[12,16],[30,34]],repeated_av_frames=[[12,16],[30,34]],
                               repeated_av_basis="Embedded DV audio")
        second=source("two.avi",video_sta=[[40,100]],audio_errors=[[41,42]])
        export=dict(deepcopy(first),path="/Offline/render.mov",variant="interlaced")
        report=dict(clips=[export,second,first],pairs=[pair(first,export)])
        before=deepcopy(report)
        a,b=triage(report)
        self.assertEqual(a["path"],first["path"])
        self.assertEqual(a["priority"],"High")
        self.assertIn("0.32 s total",a["summary"])
        self.assertEqual(a["flagged_frames"],24)
        self.assertEqual(b["flagged_frames"],60)
        self.assertEqual([e["kind"] for e in a["events"]].count("repeated_av_frames"),2)
        self.assertFalse(any(e["kind"]=="repeated_frames" for e in a["events"]))
        self.assertFalse(a["recovery"])
        self.assertEqual(report,before)

    def test_picture_repeats_never_prove_sound_repeats_or_damage(self):
        clip=source()
        clip["events"]["repeated_frames"]=[[51,99]]
        self.assertEqual(triage(dict(clips=[clip])),[])
        clip["dv"]["ranges"]={"video_sta":[[55,57]]}
        row,=triage(dict(clips=[clip]))
        self.assertIn("repeated pictures",row["title"])
        self.assertNotIn("sound",row["summary"])
        self.assertNotIn("sound",row["title"])

    def test_exact_rate_ranges_and_dv_counts_beyond_detail_cap(self):
        clip=source(video_sta=[[4,7],[105,110]],audio_errors=[[106,107]])
        clip["rate"]="30000/1001"
        clip["dv"]["events"]=[dict(kind="video_sta",frame=i,sta={"A":2}) for i in range(4,6)]
        row,=triage(dict(clips=[clip]))
        self.assertEqual(row["flagged_frames"],8)
        a,b,c=row["events"]
        self.assertEqual((a["start"],a["end"],a["count"]),(4,7,3))
        self.assertEqual((a["start_time"],a["end_time"]),("00:00:00.133","00:00:00.234"))
        self.assertIn("4–6",a["span"])
        self.assertEqual(a["detail"],"")
        self.assertEqual((b["start"],c["start"]),(105,106))

    def test_localized_end_audio_only_and_metadata(self):
        end=source(video_sta=[[199,200]])
        end["dv"]["events"]=[dict(kind="video_sta",frame=199,sta={"A":4,"B":5})]
        audio=source("audio.avi",audio_errors=[[45,46]])
        audio["dv"].update(invalid_samples_by_channel=[0,33],
                           events=[dict(frame=45,kind="audio_errors",blocks=1,invalid_samples_by_channel=[0,33])])
        metadata=source("clock.avi")
        metadata["dv"]["ranges"]={"timecode_break":[[123,124]]}
        rows=triage(dict(clips=[metadata,audio,end]))
        self.assertEqual([r["priority"] for r in rows],["Localized","Audio","Metadata"])
        self.assertIn("final frame",rows[0]["title"])
        self.assertIn("9 flagged",rows[0]["events"][0]["detail"])
        self.assertIn("Channel 2",rows[1]["events"][0]["detail"])
        self.assertEqual(rows[-1]["flagged_frames"],0)

    def test_only_local_markers_matter_but_no_automatic_recovery(self):
        a=source(video_sta=[[9,10]])
        b=source("two.avi",video_sta=[[112,113]])
        report=dict(clips=[a,b],pairs=[pair(a,b)])
        def status():
            return next(r for r in triage(report) if r["path"]==a["path"])["recovery"][0]["status"]
        self.assertEqual(status(),"Possible alternative")
        b["dv"]["ranges"]["video_sta"].append([9,10])
        self.assertEqual(status(),"Both flagged")
        b["dv"]["frames_checked"]-=1
        self.assertEqual(status(),"Uncertain")
        b["dv"]["frames_checked"]+=1
        b["dv"]["ranges"]["video_sta"].pop()
        report["pairs"][0]["regions"][0].update(a=[0,20],b=[0,20])
        self.assertEqual(status(),"Uncertain")
        report["pairs"][0]["type"]="byte-identical"
        self.assertEqual(status(),"Identical copy")

    def test_multiple_regions_equal_and_unequal_gaps(self):
        a=source(video_sta=[[10,12]])
        b=source("two.avi",audio_errors=[[24,25]])
        match=pair(a,b,type="multiple matching regions",recovery_review=[],regions=[
            dict(kind="decoded",a=[0,8],b=[2,10]),dict(kind="decoded",a=[14,20],b=[16,22]),
            dict(kind="decoded",a=[22,35],b=[26,39])])
        report=dict(clips=[a,b],pairs=[match])
        explain(report)
        rows={c["path"]:c["recovery"][0] for c in triage(report)}
        first,second=rows[a["path"]],rows[b["path"]]
        self.assertEqual(first["status"],"Possible alternative")
        self.assertIn("12–13",first["counterpart"])
        self.assertIn("20–21",second["counterpart"])
        self.assertEqual(second["status"],"Uncertain")
        self.assertIn("independently",second["reason"])

    def test_unknown_timing_and_incomplete_check(self):
        clip=source(audio_errors=[[42,43]])
        clip.update(rate="0")
        clip["dv"]["status"]="incomplete"
        row,=triage(dict(clips=[clip]))
        self.assertEqual(row["priority"],"Check")
        self.assertEqual(row["events"][0]["span"],"Frame 42")
        self.assertFalse(row["events"][0]["start_time"])

    def test_legacy_high_priority_repeats_overlapping_dv_issues_lead(self):
        long=source("long.avi",video_sta=[[5,150]])
        mixed=source("mixed.avi",video_sta=[[45,56]],audio_errors=[[48,50]])
        mixed["events"]["repeated_frames"]=[[30,32],[44,53]]
        order=triage(dict(clips=[long,mixed]))
        self.assertEqual([row["priority"] for row in order],["High","High"])
        self.assertEqual(order[0]["path"],mixed["path"])
        self.assertEqual(order[0]["repeated_at_flags"],8)
        self.assertIn("00:00:01.760",order[0]["summary"])
        self.assertNotIn("sound",order[0]["title"])
        self.assertNotIn("sound",order[0]["summary"])

    def test_marked_ntsc_final_frame_with_short_audio(self):
        clip=source(video_sta=[[199,200]])
        clip.update(rate="30000/1001",streams=[dict(codec_type="video",start_time="0")],
                    audio=[dict(start="0",rate=48000,samples=318729)])
        row,=triage(dict(clips=[clip]))
        tail,=[e for e in row["events"] if e["kind"]=="audio_tail"]
        self.assertEqual((tail["start"],tail["end"]),(199,200))
        self.assertIn("33.15 ms",row["summary"])
        self.assertNotIn("packet",row["summary"])
        for start,count in [(None,318729),("0",320319),("0.03315",318729)]:
            clip["audio"][0].update(start=start,samples=count)
            row,=triage(dict(clips=[clip]))
            self.assertFalse(any(e["kind"]=="audio_tail" for e in row["events"]))

    def test_different_rates_and_unanchored_frames_do_not_imply_recovery(self):
        a=source(video_sta=[[9,10]])
        b=source("peer.avi")
        match=pair(a,b)
        for change in [dict(rate="50"),dict(rate="25",events={"cadence_break_frames":[8]}),
                       dict(events={},dv={"status":"unsupported"})]:
            report=dict(clips=[a,dict(b,**change)],pairs=[match])
            self.assertEqual(triage(report)[0]["recovery"][0]["status"],"Uncertain")
        match["regions"][0]["kind"]="visual"
        self.assertEqual(triage(dict(clips=[a,b],pairs=[match]))[0]["recovery"][0]["status"],"Uncertain")

    def test_scanner_generated_single_offset_with_partial_overlap(self):
        from fractions import Fraction
        from pathlib import Path
        from tapeshift_verify import Clip, compare
        a=Clip(Path("original.avi"),frames=list(range(60)),rate=Fraction(25),
               dv=dict(ranges={"video_sta":[[26,27]]},frames_checked=60,status="review"))
        a.frames[26]=-1
        b=Clip(Path("alternative.avi"),frames=list(range(15,55)),rate=Fraction(25),
               dv=dict(ranges={},frames_checked=40,status="checked"))
        match=compare(a,b,compare_audio=False)
        match.update(a=a.path.name,b=b.path.name)
        report=dict(clips=[c.summary(Path(".")) for c in (a,b)],pairs=[match])
        row,=triage(report)
        self.assertEqual(row["recovery"][0]["status"],"Possible alternative")
        self.assertIn("Frame 11",row["recovery"][0]["counterpart"])
        self.assertEqual(triage(dict(report,media_changed=True))[0]["recovery"][0]["status"],"Uncertain")

    def test_audio_alternative_requires_completed_peer_checks(self):
        a=source(audio_errors=[[9,10]])
        b=source("two.avi")
        match=pair(a,b)
        match["recovery_review"][0]["kind"]="audio_errors"
        report=dict(clips=[a,b],pairs=[match])
        self.assertEqual(triage(report)[0]["recovery"][0]["status"],"Possible alternative")
        for counts in [dict(no_aaux_source=3),dict(audio_errors=6)]:
            b["dv"]["counts"]=counts
            self.assertEqual(triage(report)[0]["recovery"][0]["status"],"Uncertain")
