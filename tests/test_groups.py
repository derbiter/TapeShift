"""Reopen saved scans without treating a different rendition as a substitute."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tapeshift_groups import review_scope
from tapeshift_guide import brief, export_checks, questions
from tapeshift_qc import report_html
from tapeshift_rerender import _reuse
from tapeshift_review import links, summary
from test_guide import scan
from test_rerender import page as saved_page


def legacy_pair(first="a.mov", second="b.mov"):
    data = scan()
    a, b = "/Media/" + first, "/Media/" + second
    data["clips"].pop()
    for clip, name in zip(data["clips"], (a, b)):
        video = dict(codec_type="video", codec_name="prores", profile="HQ")
        clip.update(path=name, streams=[dict(codec_type="audio"), video], comparisons=[0])
    data["pairs"].pop()
    data["pairs"][0].update(a=a, b=b)
    data["candidates"][0].update(candidate=a, keeper=b)
    data["recommendations"] = {a: "Redundant copy", b: "Retain"}
    data["audio_matches"] = [dict(a=a, b=b, tracks=[dict(type="same decoded PCM", silent=False)])]
    data["finder"] = dict(rows=[
        dict(path=a, status="red", outcome="agreement", keeper=b, peers=[dict(path=b, pair=0)]),
        dict(path=b, status="yellow", outcome="agreement", peers=[dict(path=a, pair=0)])])
    return data


class GroupTests(unittest.TestCase):
    def test_previous_hash_hints_cannot_pair_a_render_with_an_original(self):
        report = legacy_pair("capture.avi", "render.mov")
        original, render = report["clips"]
        original["variant"] = "source"
        for clip in report["clips"]:
            clip.update(sha256="a"*64, audio=[dict(sha256="b"*64, rate=48000, channels=2,
                                                  layout="stereo", samples=48000)])
        prior = dict(root="/Media", clips=[original])
        self.assertEqual(links(prior,report), [])
        report["prior_content_links"] = [dict(previous=original["path"], current=render["path"], hash_type="PCM")]
        self.assertEqual(review_scope(report)["prior_content_links"], [])

    def test_identical_originals_stay_visible_but_never_count_as_savings(self):
        data = legacy_pair("card.AVI", "copy.avi")
        for clip in data["clips"]:
            clip.update(variant="source", sha256="a"*64)
        data["summary"] = summary(data)
        before = deepcopy(data)
        view = review_scope(data)
        self.assertFalse(view["candidates"])
        self.assertEqual(view["potential_logical_bytes"], 0)
        self.assertEqual(view["summary"]["potential_logical_bytes"], 0)
        self.assertEqual(view["summary"]["pairs"], {"byte-identical": 1})
        self.assertFalse(view["summary"]["candidates"])
        self.assertTrue(all(row["keeper"] is None for row in view["finder"]["rows"]))
        card, = questions(data)
        self.assertEqual(card["suggestion"], "Keep both originals")
        self.assertEqual(card["alternative"], "Flag for inspection")
        page = report_html(data, saved=True)
        self.assertIn("a"*64, page)
        self.assertNotIn("Redundant copy", page)
        self.assertEqual(data, before)

    def test_cross_group_links_leave_no_duplicate_audio_or_finder_evidence(self):
        for name, variant, video in [
            ("original.AVI", "source", {}),
            ("original.mov", "source", {}),
            ("master.mov", "interlaced", {}),
            ("edit.mov", "proxy", {}),
            ("export.mov", "derivative", {}),
            ("container.mp4", "deinterlaced", {}),
            ("codec.mov", "deinterlaced", {"codec_name": "h264"}),
            ("quality.mov", "deinterlaced", {"profile": "LT"}),
        ]:
            with self.subTest(name=name):
                data = legacy_pair(name)
                first = data["clips"][0]
                first["variant"] = variant
                first["streams"][1].update(video)
                data["summary"] = summary(data)
                view = review_scope(data)
                self.assertFalse(view["candidates"])
                self.assertFalse(view["audio_matches"])
                self.assertFalse(view["summary"]["pairs"])
                self.assertFalse(any(c["comparisons"] for c in view["clips"]))
                for row in view["finder"]["rows"]:
                    self.assertNotEqual(row["outcome"], "agreement")
                    self.assertFalse(row["peers"])
                    self.assertIsNone(row["keeper"])
                self.assertFalse(any(len(q["files"]) > 1 for q in questions(data)))
                page = report_html(data, saved=True)
                self.assertNotIn('id="pair-0"', page)
                self.assertNotIn("Byte-identical pairs", page)
                self.assertNotIn("Independent audio matches", page)

    def test_audio_only_cross_profile_match_cannot_create_a_question(self):
        data = legacy_pair()
        del data["finder"]
        data.update(pairs=[], candidates=[], potential_logical_bytes=0)
        self.assertEqual(questions(data)[0]["label"], "Shared sound")
        data["clips"][1]["streams"][1]["profile"] = "LT"
        self.assertEqual(questions(data), [])

    def test_saved_jpegs_do_not_recreate_original_export_comparisons(self):
        with TemporaryDirectory() as audit:
            report = Path(audit) / "report.json"
            for modern in (False, True):
                data = legacy_pair()
                data["pairs"][0].update(type="partial overlap", mismatch_frames=[[3, 4]], verified=False)
                for role in ("deinterlaced", "source", "interlaced"):
                    data["clips"][0]["variant"] = role
                    report.with_suffix(".html").write_text(saved_page(data, modern), encoding="utf-8")
                    self.assertEqual(bool(_reuse(report, data)), role == "deinterlaced")

    def test_legacy_previews_must_match_both_pair_number_and_paths(self):
        data = scan()
        a, b, c = data["clips"]
        a["variant"] = "source"

        def preview(i, label, left, right):
            return dict(pair=i, reason=label, views=[dict(path=v["path"], frame=2, seconds=.08)
                                                    for v in (left, right)])

        good = preview(1, "Valid comparison", b, c)
        data["previews"] = [preview(0, "Cross comparison", a, b),
                            preview(1, "Misassigned comparison", a, b), good]
        self.assertEqual(review_scope(data)["previews"], [good])
        card, = questions(data)
        self.assertEqual((card["pair"], card["samples"]), (1, [0]))
        page = report_html(data, saved=True)
        self.assertIn('id="pair-1"', page)
        self.assertIn("Valid comparison", page)
        self.assertNotIn("Cross comparison", page)
        self.assertNotIn("Misassigned comparison", page)

    def test_damaged_original_warning_is_separate_from_identical_exports(self):
        data = scan()
        a, b, original = data["clips"]
        original.update(variant="source", issues=["DV damage"])
        data["provenance"] = [dict(derivative=a["path"], candidates=[original["path"]],
                                   status="content overlap only")]
        checks, = export_checks(data)
        self.assertIn(original["path"], checks)
        copy, = [q for q in questions(data) if q["kind"] == "copy"]
        self.assertEqual([f["path"] for f in copy["files"]], [a["path"], b["path"]])
        self.assertEqual(copy["suggestion"], "Flag A as a duplicate")
        self.assertEqual(copy["alternative"], "Keep both")
        self.assertFalse(any(f["note"] for f in copy["files"]))

    def test_missing_and_mistimed_exports_are_reported_without_a_duplicate_vote(self):
        for delta, status, direction in [(3.2, "possible truncated derivative", "shorter"),
                                         (-3.2, "derivative longer than source", "longer")]:
            with self.subTest(status=status):
                data = legacy_pair("original.AVI")
                del data["finder"]
                original, export = data["clips"]
                original["variant"] = "source"
                data["provenance"] = [
                    dict(source=original["path"], missing_expected_variants=["proxy"], status="source inventory"),
                    dict(derivative=export["path"], candidates=[original["path"]], status=status,
                         source_minus_output_seconds=delta)]
                data["summary"] = summary(data)
                self.assertEqual(questions(data), [])
                self.assertIn("Export checks", brief(data))
                page = report_html(data, saved=True).split('<details id="technical">')[0]
                self.assertIn("Export checks", page)
                self.assertIn("proxy", page)
                self.assertIn(f"3.20 seconds {direction}", page)
                self.assertIn(original["path"], page)
                self.assertIn(export["path"], page)
