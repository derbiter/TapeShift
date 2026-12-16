import base64
from copy import deepcopy
import hashlib
from html import escape
from pathlib import Path
import re
import unittest

from tapeshift_guide import brief, questions, export_checks
from tapeshift_qc import report_html
from tapeshift_review import summary


def scan():
    paths = ["/Media/Volume " + "x"*95 + f"/{n}/take & <script>_deinterlaced.mov" for n in "ABC"]
    a, b, c = paths
    clips = [dict(path=path, frames=100, rate="25", duration=4, variant="deinterlaced",
                  issues=[], notes=[], bytes=1200) for path in paths]
    pair = dict(a=a, b=b, a_start=0, b_start=0, audio=dict(status="identical file bytes", tracks=[]),
                verified=True, full_a=True, full_b=True, type="byte-identical", frames=100, exact_frames=100)
    partial = dict(pair, a=b, b=c, b_start=50, type="partial overlap", full_a=False,
                   full_b=False, frames=50, exact_frames=48, mismatch_frames=[[48,50]],
                   audio=dict(status="exact PCM"), verified=False)
    data = dict(schema=4, root="/Media", clips=clips, pairs=[pair, partial],
                candidates=[dict(candidate=a, keeper=b, evidence="byte-identical", bytes=1200)],
                provenance=[], sidecars=[], recommendations=dict.fromkeys(paths, "Check"),
                skipped=[], cache=dict(hits=0), elapsed_seconds=1, potential_logical_bytes=1200)
    data["summary"] = summary(data)
    return data


class GuideTests(unittest.TestCase):
    def test_last_two_frames_and_escaped_absolute_paths(self):
        data = scan()
        before = deepcopy(data)
        first, second = questions(data)
        self.assertIn("last 2 frames", first["reason"])
        self.assertIn("00:00:03.920", first["files"][1]["cue"])
        self.assertEqual(first["suggestion"], "Keep both")
        self.assertEqual(second["suggestion"], "Flag A as a duplicate")
        page = report_html(data)
        self.assertIn("No paired preview saved", page)
        self.assertIn("Decide later", brief(data))
        self.assertEqual(page.count("<script>"), 1)
        for clip in data["clips"]:
            self.assertIn(escape(clip["path"]), page)
        script = re.search("<script>(.*)</script>", page, re.S)[1]
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn("script-src 'sha256-" + digest + "'", page)
        self.assertEqual(data, before)

    def test_coverage_is_distinct_from_identical_bytes(self):
        data = scan()
        data["pairs"][0].update(type="contained overlap", full_b=False)
        data["candidates"][0]["evidence"] = "contained overlap"
        item = questions(data)[-1]
        self.assertEqual(item["suggestion"], "Flag A as covered")
        self.assertNotIn("identical", item["title"])

    def test_actions_and_retry_are_specific_to_the_card(self):
        data = scan()
        page = report_html(data, saved=True, report_path=Path("/Reports/Test & Copy/report.json"))
        self.assertIn("Flag A as a duplicate", page)
        self.assertIn('data-alternative="Keep both"', page)
        self.assertIn('data-alternative="Flag for inspection"', page)
        self.assertIn("Test &amp; Copy/report.json", page)
        self.assertIn("--choose --item 1 --open", page)
        self.assertNotIn("--choose --item 2", page)
        self.assertNotIn('id="agree"', page)
        self.assertNotIn('id="disagree"', page)
        self.assertIn("tapeshift.review/2", page)

    def test_a_sound_tail_names_the_file_and_duration(self):
        data = scan()
        pair = data["pairs"][1]
        pair.update(mismatch_frames=[], frames=50, exact_frames=50, audio=dict(
            status="PCM mismatch or incomplete", tracks=[dict(a_start_sample=0, b_start_sample=96000,
                   samples=94409, exact=False, mismatch_seconds_relative=[])]))
        data["clips"][1]["audio"] = [dict(rate=48000, samples=94409)]
        data["clips"][2]["audio"] = [dict(rate=48000, samples=192000)]
        reason = questions(data)[0]["reason"]
        self.assertIn("A ends 33.15 ms early",reason)
        self.assertIn("aligned pictures match",reason)
        pair["audio"]["tracks"][0].update(mismatch_seconds_relative=[[1,2]],differing_channels=[1])
        self.assertIn("channel 2", questions(data)[0]["reason"])

    def test_originals_and_separate_variants_protected(self):
        for variant in ["source", "interlaced"]:
            data = scan()
            data["clips"][0]["variant"] = variant
            if variant == "source":
                data["clips"][1]["variant"] = variant
            self.assertFalse(any(x["kind"] == "copy" for x in questions(data)))

    def test_incomplete_scan(self):
        data = scan()
        for field, value in [("skipped", ["Unstable inventory"]), ("media_changed", None)]:
            current = dict(data, **{field:value})
            self.assertFalse(any(x["kind"] == "copy" for x in questions(current)))
            self.assertIn("Keep everything", report_html(current))
            self.assertIn("Scan incomplete", brief(current))

    def test_no_conflicting_advice_for_already_covered_export(self):
        data = scan()
        data["pairs"][1]["a"] = data["pairs"][0]["a"]
        self.assertEqual([q["kind"] for q in questions(data)], ["copy"])
        a = data["clips"][0]["path"]
        data["provenance"] = [dict(derivative=a, status="possible truncated derivative",
                                   source_minus_output_seconds=3.2)]
        cards = questions(data)
        self.assertIn("3.20 seconds", export_checks(data)[0][2])
        self.assertFalse(any(q["kind"] == "copy" for q in cards))

    def test_red_flag_ranks_first_and_shows_both_issues(self):
        data = scan()
        a,b,c = data["clips"]
        a["issues"].append("audio gap")
        b["issues"].append("manifest invalid")
        c["issues"].append("audio timing")
        data["finder"] = dict(rows=[dict(path=c["path"], outcome="warning", status="red")])
        first = questions(data)[0]
        self.assertTrue(first["warning"])
        self.assertIn("transcode", first["files"][0]["note"])
        self.assertIn("sound", first["files"][1]["note"])

    def test_damaged_source_and_missing_expected_exports(self):
        data = scan()
        a,b,c = data["clips"]
        a.update(variant="source", issues=["DV damage"], dv=dict(status="review", events=[dict(frame=41)]))
        data["provenance"] = [dict(derivative=c["path"], candidates=[a["path"]], status="content overlap only"),
                              dict(source=a["path"], missing_expected_variants=["proxy"], status="source inventory")]
        cards = questions(data)
        self.assertIn("proxy", export_checks(data)[1][2])
        self.assertIn(a["path"], export_checks(data)[0])
        self.assertFalse(any(a["path"] in f["note"] for card in cards for f in card["files"]))
        self.assertFalse(any("proxy" in card["reason"] for card in cards))

    def test_audio_only_cue_and_multiple_region_recovery(self):
        data = scan()
        p = data["pairs"][1]
        p.update(mismatch_frames=[], b_seconds=[2,4], audio=dict(status="PCM mismatch or incomplete",
                 tracks=[dict(mismatch_seconds_relative=[[1,2]])]))
        first = questions(data)[0]
        self.assertIn("Listen", first["reason"])
        self.assertIn("3.00 seconds", first["files"][1]["cue"])
        for clip in data["clips"]:
            clip["variant"] = "source"
        p.update(type="multiple matching regions", recovery_review=[dict(affected="b", inspect="a",
                 affected_ranges=[[6,8]], inspect_ranges=[[9,11]])])
        first = questions(data)[0]
        self.assertIn("Frame 9", first["files"][0]["cue"])
        self.assertIn("Frame 6", first["files"][1]["cue"])

    def test_no_findings_and_empty_scan(self):
        data = dict(scan(), pairs=[], candidates=[])
        self.assertIn("No duplicate exports to confirm", report_html(data))
        self.assertNotIn('id="primary"', report_html(data))
        self.assertIn("Check the selected folders", report_html(dict(data, clips=[])))

    def test_independent_audio_does_not_establish_video_coverage(self):
        data = dict(scan(), pairs=[], candidates=[])
        a,b,_ = data["clips"]
        track = dict(type="same decoded PCM", silent=True)
        data["audio_matches"] = [dict(a=a["path"], b=b["path"], tracks=[track])]
        self.assertEqual(questions(data), [])
        track.update(silent=False)
        item, = questions(data)
        self.assertEqual(item["suggestion"], "Keep both")
        self.assertIn("Shared sound", report_html(data))

    def test_finder_conflict_never_prompts_to_flag_a(self):
        data = scan()
        data["finder"] = dict(rows=[dict(path=data["clips"][0]["path"], outcome="warning", status="yellow")])
        first = questions(data)[0]
        self.assertEqual(first["suggestion"], "Keep both")
        self.assertIn("tags", first["reason"])
