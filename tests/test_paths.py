from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import tapeshift_review as review
from tapeshift_paths import absolute_report


class ReportPathTests(TestCase):
    def test_saved_paths_use_the_scan_root_without_file_access(self):
        root = "/Volumes/Offline & 子"
        a, b, index = "Card 1/<take>.avi", "Card 2/<take>.avi", "Card 1/<take>.IDX"
        aa, bb, idx = (root + "/" + name for name in (a, b, index))
        saved = dict(schema=3, root=root, scope=dict(roots=[root], unknown_duration=[a]),
                     clips=[dict(path=a, capture_key="<take>"), dict(path=b)],
                     pairs=[dict(a=a, b=b, regions=[dict(a=[1, 8], b=[2, 9])])],
                     audio_matches=[dict(a=a, b=b)], sidecars=[dict(path=index)],
                     candidates=[dict(candidate=b, keeper=a)],
                     recommendations={a:"Keep", b:f"Review against {a}."},
                     provenance=[dict(source=a, derivatives=[b], sidecars=[index]),
                                 dict(derivative=b, candidates=[a], other_overlaps=[b],
                                      content_evidence=[dict(source=a)])],
                     finder=dict(rows=[dict(path=b, keeper=a, peers=[dict(path=a, pair=0)])]),
                     sony=dict(recordings=[dict(path=a, same_stem_indexes=[index],
                                                entry_hints=[dict(index=index)])]),
                     previews=[dict(pair=0, views=[dict(path=b, frame=9, jpeg="abc")])])
        copy = deepcopy(saved)
        with patch("os.stat", side_effect=AssertionError), patch("builtins.open", side_effect=AssertionError):
            result = absolute_report(saved)
        self.assertEqual(result["schema"], 4)
        self.assertEqual(saved, copy)
        self.assertEqual(absolute_report(result), result)
        self.assertEqual(result["scope"]["unknown_duration"], [aa])
        self.assertEqual(result["clips"][0], dict(path=aa, capture_key="<take>"))
        self.assertEqual(result["pairs"][0], dict(a=aa, b=bb, regions=[dict(a=[1, 8], b=[2, 9])]))
        self.assertEqual(result["audio_matches"], [dict(a=aa, b=bb)])
        self.assertEqual(result["sidecars"], [dict(path=idx)])
        self.assertEqual(result["candidates"], [dict(candidate=bb, keeper=aa)])
        self.assertEqual(result["recommendations"], {aa:"Keep", bb:f"Review against {aa}."})
        self.assertEqual(result["provenance"], [dict(source=aa, derivatives=[bb], sidecars=[idx]),
                         dict(derivative=bb, candidates=[aa], other_overlaps=[bb],
                              content_evidence=[dict(source=aa)])])
        self.assertEqual(result["finder"]["rows"], [dict(path=bb, keeper=aa, peers=[dict(path=aa, pair=0)])])
        self.assertEqual(result["sony"]["recordings"], [dict(path=aa, same_stem_indexes=[idx],
                                                           entry_hints=[dict(index=idx)])])
        self.assertEqual(result["previews"], [dict(pair=0, views=[dict(path=bb, frame=9, jpeg="abc")])])

    def test_manifest_no_unique_source_and_invalid_record(self):
        record = dict(source=dict(path="old.avi"), derivative=dict(path="PRORES/old.mov"))
        issue = "invalid manifest bad.mov.tapeshift.json: bad data"
        for matches in ([], ["A/a.avi", "B/a.avi"]):
            manifest = dict(derivative="new.mov", source_matches=matches, record=record)
            bad = dict(path="bad.mov", manifest=dict(status="invalid", detail=issue), issues=[issue])
            result = absolute_report(dict(schema=3, root="/nas", clips=[
                dict(path="new.mov", manifest=manifest), bad]))
            data = result["clips"][0]["manifest"]
            self.assertEqual(data["source_matches"], ["/nas/"+m for m in matches])
            self.assertEqual(data["record"]["derivative"]["path"], "/nas/new.mov")
            self.assertIsNone(data["record"]["source"]["path"])
            self.assertIn("/nas/bad.mov.tapeshift.json", result["clips"][1]["issues"][0])
            self.assertEqual(record["source"]["path"], "old.avi")

    def test_history_uses_its_own_root_or_reports_unavailable(self):
        def scan(root):
            return absolute_report(dict(schema=3, root=root, scope=dict(roots=[root]), skipped=[],
                                        clips=[dict(path="take.avi", bytes=7, sha256="abc")], sidecars=[]))
        old, new = scan("/source"), scan("/backup")
        self.assertEqual(review.links(old, new), [dict(previous="/source/take.avi",
                         current="/backup/take.avi", hash_type="file")])
        self.assertEqual(review.changes(old, new)[0]["matches"], ["/backup/take.avi"])
        legacy = dict(schema=3, root="/backup", inventory_changes=[
            dict(previous="old.avi", matches=["take.avi"])], prior_content_links=[
            dict(previous="/source/take.avi", current="take.avi")])
        data = absolute_report(legacy)
        change = data["inventory_changes"][0]
        self.assertIsNone(change["previous"])
        self.assertIn("absolute path", change["previous_note"])
        self.assertEqual(change["matches"], ["/backup/take.avi"])
        self.assertEqual(data["prior_content_links"], [dict(previous="/source/take.avi",
                                                          current="/backup/take.avi")])

    def test_stub_and_unusable_root(self):
        self.assertEqual(absolute_report({"clips":[]}), {"clips":[]})
        with self.assertRaises(ValueError):
            absolute_report(dict(schema=3, root="unknown", clips=[]))
