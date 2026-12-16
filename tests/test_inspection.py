"""Review the same inventory before and after adding offline playback."""
from copy import deepcopy
from html import escape
from pathlib import Path
import re
import unittest

from tapeshift_guide import brief, questions
from tapeshift_inspection import comparison_hint, export_evidence, inspections
from tapeshift_qc import report_html
from tapeshift_review import summary
from test_guide import scan
from test_motion import example, windows


def inventory(count=6):
    data = dict(scan(),pairs=[],candidates=[],clips=[],recommendations={},potential_logical_bytes=0)
    for i in range(count):
        source = f'/Media/Untitled & <test>/{i}.AVI'
        track = dict(sha256='f'*64, samples=192000, rate=48000, channels=2)
        dv = dict(status="review",frames_checked=100,ranges=dict(audio_errors=[[40,41]]))
        clip = dict(variant="source",path=source,frames=100,duration=4,rate="25",
                    audio=[track],dv=dv,issues=["DV marker"],notes=[],bytes=200)
        data["clips"].append(clip)
        for n in range(3):
            name = f'/Media/Renders/{i}-{n}.mov'
            data["clips"].append(dict(clip,variant="interlaced",path=name,issues=[],dv={},
                                     sha256=f'{2*i+min(n,1):064x}'))
            data["provenance"].append(dict(derivative=name,candidates=[source],
                status="video overlap and full PCM hash",basis="video overlap and full PCM hash"))
    data["summary"] = summary(data)
    return data


class InspectionTests(unittest.TestCase):
    def test_sort_and_group_originals_without_inflating_warnings(self):
        data = inventory()
        before = deepcopy(data)
        report = report_html(data)
        self.assertEqual(data,before)
        self.assertIn("Originals to inspect · 6", report)
        self.assertIn("18 linked exports · 12 distinct by SHA-256",report)
        self.assertNotIn("18 warnings",report)
        self.assertNotIn('class="help exports"',report)
        self.assertEqual(report.count("Full decoded audio matches"),18)
        self.assertEqual(report.count('data-kind="audio_errors"'),6)
        self.assertIn("6 captures and 18 linked exports", brief(data))
        self.assertIn("Download events CSV",report)
        self.assertEqual(report.count("<script>"),1)
        for clip in data["clips"]:
            self.assertIn(escape(clip["path"]),report)

    def test_link_confidence_length_audio_and_export_warnings_are_independent(self):
        data = inventory(2)
        source, out = data["clips"][:2]
        out.update(rate="50",frames=200)
        link = data["provenance"][0]
        link["basis"] = "filename-associated (not proven)"
        facts = export_evidence(source,out,link)
        self.assertIn("Unconfirmed",facts["link"])
        self.assertIn("Duration matches",facts["video"])
        out.update(frames=175, audio=[],issues=["Broken <track>"])
        link.update(source_minus_output_seconds=.5,status="possible truncated derivative")
        facts = export_evidence(source,out,link)
        self.assertEqual(facts["video"],"Length differs")
        self.assertEqual(facts["audio"],"Audio unconfirmed")
        self.assertIn("0.50 seconds shorter",report_html(data))
        self.assertIn("Broken &lt;track&gt;",report_html(data))
        link["candidates"].append(data["clips"][4]["path"])
        self.assertEqual(sum(len(r["exports"]) for r in inspections(data)),5)

    def test_single_capture_wav_and_offline_omissions_leave_decisions_stable(self):
        data = inventory(1)
        wav = "f"*64+".wav"
        sample = dict(solo=wav, starts=[15],cue=25,rate=25,kind="DV audio marker",notes=["<track>"])
        motion = {0:dict(samples=[sample],folder="tapeshift-av",omitted=1,bytes=123456,planned=2)}
        fresh = report_html(data,motion=motion,report_path=Path("/Reports/Pilot/report.json"))
        self.assertIn('src="./tapeshift-av/'+wav+'"',fresh)
        self.assertNotIn('id="player"',fresh)
        self.assertNotIn('class="player-slot"',fresh)
        self.assertIn("00:00:01.600",fresh)
        self.assertIn("1 audio only",fresh)
        self.assertIn("1 omitted",fresh)
        self.assertIn("&lt;track&gt;",fresh)
        self.assertIn("--item 1 --open",fresh)
        for field in ('name="tapeshift-report" content','data-key'):
            def key(page):
                return re.search(field+'="([a-f0-9]+)"',page)[1]
            self.assertEqual(key(fresh),key(report_html(data)))
        sample["solo"] = "../outside.wav"
        self.assertNotIn("../outside",report_html(data,motion=motion))

    def test_recovery_respects_presentation_order(self):
        item = dict(pair=1,files=[dict(path="A"),dict(path="B")])
        match = dict(pair=1,status="Possible alternative",affected="Frame 14",counterpart="Frame 5")
        rows = {"B":dict(recovery=[match])}
        self.assertIn("Compare A · Frame 5",comparison_hint(item,rows)[1])
        item["files"].reverse()
        self.assertIn("Compare B · Frame 5",comparison_hint(item,rows)[1])
        match.update(status="Both flagged")
        self.assertIn("Both captures",comparison_hint(item,rows)[0])

    def test_repeat_sample_uses_existing_alignment_only(self):
        data = example(Path('/example'),length=400)
        for c in data["clips"]:
            c.update(variant="source",dv=dict(status="checked",frames_checked=400))
        data["clips"][0]["events"] = dict(repeated_av_frames=[[175,189]])
        p = data["pairs"][0]
        p.update(regions=[dict(a=[0,120],b=[0,120],kind="decoded")])
        first = windows(data,True)[0]
        self.assertEqual(first.kind, "DV repetition in B")
        self.assertEqual(first.starts[1]+first.cue,175)
        p.update(type="multiple matching regions",regions=[
            dict(a=[0,120],b=[0,120],kind="decoded"),dict(a=[200,300],b=[202,302],kind="decoded")])
        self.assertFalse(windows(data))
        p["regions"][1]["b"] = [200,300]
        self.assertEqual(windows(data)[0].kind,"DV repetition in A")

    def test_open_the_excerpt_at_both_listed_positions(self):
        item = dict(pair=1,files=[dict(path="A"),dict(path="B")])
        match = dict(pair=1,status="Possible alternative",affected="Frame 74",counterpart="Frame 54",
                     intervals=[([74,76],[54,56])])
        rows = {"B":dict(recovery=[match])}
        samples = [dict(kind="DV picture marker",starts=s,cue=4) for s in ([0,20],[50,70])]
        self.assertEqual(comparison_hint(item,rows,samples)[2],1)
        samples[1]["starts"] = [51,70]
        _,reason,index = comparison_hint(item,rows,samples)
        self.assertIsNone(index)
        self.assertIn("cued elsewhere",reason)

    def test_opening_cue_and_file_cards_agree_without_changing_saved_data(self):
        data = example(Path('/example'))
        for c in data["clips"]:
            c.update(variant="source",dv=dict(status="checked",frames_checked=100))
        data["clips"][0]["dv"].update(status="review",ranges={"video_sta":[[54,56]]})
        data["pairs"][0].update(regions=[dict(a=[0,10],b=[0,10],kind="decoded")],
            recovery_review=[dict(affected="a",inspect="b",kind="video_sta",frames=[54,56],other_frames=[54,56])])
        samples = [dict(kind="DV picture marker",starts=[s,s],cue=4,frames=25) for s in (0,50)]
        motion = {0:dict(samples=samples,folder="tapeshift-av",planned=2)}
        before = deepcopy(motion)
        page = report_html(data,motion=motion)
        self.assertEqual(page.count("Opening cue · Frame 54"),2)
        self.assertLess(page.index("starts&quot;:[50,50]"),page.index("starts&quot;:[0,0]"))
        self.assertEqual(motion,before)

    def test_repeated_av_without_tape_errors_is_a_check_not_a_replacement(self):
        data = inventory(1)
        c = data["clips"][0]
        c.update(issues=[],dv=dict(status="checked",frames_checked=100),
                 events=dict(repeated_av_frames=[[2,5]]))
        item, = questions(data)
        self.assertEqual(item["label"], "Repeated footage")
        self.assertEqual(item["suggestion"], "Keep this file")
        self.assertEqual(inspections(data)[0]["priority"],"Check")
