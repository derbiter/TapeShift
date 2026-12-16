"""Budget-first playback of the pilot-sized queue, with no external media."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tapeshift_motion as motion
import tapeshift_rerender as render
import tapeshift_verify as verify
from test_motion import example


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Path(tmp.name).resolve()
        self.media = self.audit/"recordings"
        self.media.mkdir()
        # One long change yields three windows. Twelve pairs have two each.
        self.report = example(self.media,1100,[(250,1000)])
        clips,pairs = self.report["clips"],self.report["pairs"]
        for i in range(12):
            path = str(self.media/f"copy-{i}.mov")
            clips.append(dict(clips[1],path=path))
            pairs.append(dict(pairs[0],b=path,mismatch_frames=[[150,151],[950,951]]))
            self.report["recommendations"][path] = "Keep"
        for i,c in enumerate(clips):
            data = bytes([i])
            Path(c["path"]).write_bytes(data)
            c.update(bytes=len(data),sha256=hashlib.sha256(data).hexdigest())
        self.saved = self.audit/"report.json"
        self.saved.write_text(json.dumps(self.report))
        self.size = 100
        self.calls = []
        for mock in [patch("sys.stderr",new_callable=io.StringIO),
                     patch.object(motion,"movie",side_effect=self.movie),
                     patch.object(motion.subprocess,"check_output",return_value=b"ffmpeg libx264 aac ")]:
            mock.start()
            self.addCleanup(mock.stop)

    def movie(self,work,fds,pair,w):
        self.calls.append(pair[1]["path"])
        data = hashlib.sha256(str((pair[1]["path"],w.starts)).encode()).digest().ljust(self.size,b"x")
        name = hashlib.sha256(data).hexdigest()+".mp4"
        path = work/"picture.mp4"
        path.write_bytes(data)
        return dict(picture=name,tracks=[],stills=[]),{name:path}

    def page(self,*args):
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(render.main([str(self.saved),"--av-max-mib","256",*args]),0)
        page = Path(stream.getvalue().strip()).read_text()
        return page.count('<template class="excerpt"')

    def test_pilot_queue_fits_entirely_and_survives_a_smaller_rerender(self):
        live = ["--av-previews","--media-root",str(self.media)]
        self.assertEqual(self.page(*live),27)
        self.assertEqual(len(set(self.calls[:13])),13)
        self.assertEqual(self.page(*live,"--previews","14"),14)
        self.assertEqual(len(self.calls),27)  # all 14 cache hits
        with patch.object(motion,"_recording",side_effect=AssertionError):
            self.assertEqual(self.page(),27)
            self.assertEqual(self.page("--previews","25"),25)
            self.assertEqual(self.page("--previews","0"),0)
            self.assertEqual(self.page(*live,"--previews","0"),0)
            with self.assertRaises(SystemExit):
                self.page("--previews","-1")
            restored = motion.restore(self.report,self.audit,limit=13)
        self.assertEqual(sum(e["bytes"] for e in restored.values()),1300)
        self.assertEqual(sum(e["planned"] for e in restored.values()),27)
        self.assertEqual(sum(e["omitted"] for e in restored.values()),14)
        self.assertTrue(all(len(e["samples"]) == 1 for e in restored.values()))

    def test_new_scans_bound_stills_independently(self):
        for flag,stills,expected in [([],24,27),(["--previews","100"],48,27),(["--previews","3"],3,3)]:
            out = self.audit/f"fresh-{stills}"
            args = [str(self.media),"--output",str(out),"--av-previews","--no-cache",*flag]
            with (patch.object(verify,"audit",return_value=dict(self.report,media_changed=False)) as scan,
                  patch.object(verify.shutil,"which",return_value="available"),redirect_stdout(io.StringIO())):
                self.assertEqual(verify.main(args),0)
            self.assertEqual(scan.call_args.args[4],stills)
            self.assertEqual((out/"report.html").read_text().count('<template class="excerpt"'),expected)

    def test_whole_excerpt_budget_stops_extra_hashing_and_encoding(self):
        self.size = 350_000
        entries = motion.build(self.report,[self.media],self.audit,budget=1)
        self.assertEqual(len(self.calls),3)  # the third excerpt would cross 1 MiB
        self.assertEqual(len(list(self.audit.rglob("*.mp4"))),2)
        self.assertEqual(sum(e["bytes"] for e in entries.values()),700_000)
        self.assertEqual(sum(e["omitted"] for e in entries.values()),25)
        self.assertIn("budget",entries[12]["notice"])
        saved = motion.restore(self.report,self.audit)
        self.assertEqual(sum(len(e["samples"]) for e in saved.values()),2)
        self.assertEqual(saved[0]["omitted"],2)
        self.assertIn("not saved",saved[0]["notice"])

    def test_reused_assets_are_charged_once(self):
        page = motion._Page(1,None)
        entry = dict(samples=[],bytes=0)
        self.assertTrue(page.add(entry,{},{"file":bytes(700_000)}))
        self.assertTrue(page.add(entry,{},{"file":bytes(700_000)}))
        self.assertEqual(entry["bytes"],700_000)
        self.assertEqual(len(entry["samples"]),2)

    def test_wav_receipts_cannot_masquerade_as_paired_video(self):
        wav = "a"*64+".wav"
        for sample in (dict(picture=wav,tracks=[],stills=[]),
                       dict(picture=None,tracks=[dict(file=wav)],stills=[]),dict(solo=wav)):
            with self.assertRaises((KeyError,ValueError)):
                motion._names(sample)
        self.assertEqual(motion._names(dict(solo=wav),solo=True),{wav})
        with self.assertRaises(ValueError):
            motion._names(dict(solo="b"*64+".mp4"),solo=True)
