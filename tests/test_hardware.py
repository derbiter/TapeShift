import json
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tapeshift as ts
import tapeshift_bench as bench
import tapeshift_quality as quality

BUSY = "[prores_videotoolbox @ 0x123] Error: cannot create compression session: -12915"


class CapabilityTests(unittest.TestCase):
    def test_default_and_non_mac(self):
        self.assertEqual(ts.parser().parse_args([]).encoder, ts.CPU)
        with patch("platform.system",return_value="Linux"), patch.object(ts.verify,"run") as run:
            self.assertEqual(ts.select_encoder("auto")[0], ts.CPU)
            with self.assertRaisesRegex(ValueError,"macOS"):
                ts.select_encoder(ts.VT)
            run.assert_not_called()

    @patch("platform.system",return_value="Darwin")
    def test_probe_must_encode_both_profiles(self, system):
        listed = subprocess.CompletedProcess([],0,stdout=ts.VT,stderr="")
        failed = subprocess.CompletedProcess([],1,stderr=BUSY)
        with patch.object(ts.verify,"run",side_effect=[listed,failed]) as run:
            self.assertEqual(ts.select_encoder("auto")[0],ts.CPU)
            command = run.call_args.args[0]
            self.assertEqual(command.count("-allow_sw"),2)
            self.assertTrue(all(command[i+1]=="0" for i,s in enumerate(command) if s=="-allow_sw"))
        with patch.object(ts.verify,"run",return_value=subprocess.CompletedProcess([],0,stdout="prores_ks")):
            with self.assertRaisesRegex(ValueError,"lacks"):
                ts.select_encoder(ts.VT)

    def test_mixed_diagnostics_are_fatal(self):
        for diagnostic in ("Permission denied","No space left on device","Error decoding packet",
                           "Input/output error","corrupt frame","Disk quota exceeded"):
            self.assertIsNone(ts.hardware_problem(BUSY+"\n"+diagnostic))
        self.assertIsNone(ts.hardware_problem("Error opening encoder"))

    def test_quality_summary(self):
        row = quality.statistics([2.5, 1., 3.])
        self.assertEqual(row["worst_frame"],1)
        self.assertEqual(row["p05"],1.)
        self.assertEqual(row["median"],2.5)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class EncodingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.src = self.root/"café space.avi"
        bench.fixture(self.src,1)
        self.sha = ts.verify.digest(self.src)
        self.args = ts.parser().parse_args(["--color-profile","minidv","--encoder","auto",
                                            "--clean-tmp-on-fail"])
        self.args.selection = ts.VT,None
        self.master, self.proxy = [e[0] for e in ts.outputs(self.src)]

    def tearDown(self):
        self.assertEqual(self.sha,ts.verify.digest(self.src))

    def test_partial_hardware_attempt_retries_only_pending(self):
        real = ts.encode_attempt
        self.master.parent.mkdir()
        self.master.write_bytes(b"existing")
        first = []

        def attempt(src,args,encoder,temps):
            self.assertEqual([t[0] for t in temps],[self.proxy])
            if encoder==ts.VT:
                first.append(temps[0][1])
                first[0].write_bytes(b"partial")
                return subprocess.CompletedProcess([],1,stderr=BUSY)
            self.assertFalse(first[0].exists())
            self.assertNotEqual(first[0],temps[0][1])
            return real(src,args,encoder,temps)

        with patch.object(ts,"encode_attempt",side_effect=attempt) as run:
            status,message=ts.encode(self.src,self.args)
        self.assertEqual(run.call_count,2)
        self.assertEqual(status,"success",message)
        self.assertIn("fallback",message)
        record=ts.manifest.read(self.proxy)
        self.assertEqual(record["settings"]["actual_encoder"],ts.CPU)
        self.assertEqual(record["settings"]["requested_encoder"],"auto")
        self.assertTrue(record["settings"]["fallback_reason"])
        self.assertEqual(self.master.read_bytes(),b"existing")
        self.assertFalse(ts.manifest.sidecar(self.master).exists())

    def test_explicit_and_storage_errors_never_retry(self):
        for encoder,diagnostic in ((ts.VT,BUSY),("auto",BUSY+"\nNo space left on device")):
            self.args.encoder=encoder
            with patch.object(ts,"encode_attempt",return_value=subprocess.CompletedProcess(
                    [],1,stderr=diagnostic)) as run:
                self.assertEqual(ts.encode(self.src,self.args)[0],"failed")
                run.assert_called_once()
            self.assertFalse(self.master.exists())
            self.assertFalse(list(self.root.rglob("*.tmp")))

    def test_failed_validation_and_late_failure_never_retry(self):
        def synthetic(src,args,encoder,temps):
            return real(src,args,ts.CPU,temps)
        real = ts.encode_attempt
        with patch.object(ts,"encode_attempt",side_effect=synthetic) as run:
            with patch.object(ts,"validate_streams",side_effect=ValueError(BUSY)):
                self.assertEqual(ts.encode(self.src,self.args)[0],"failed")
            run.assert_called_once()
            self.assertFalse(self.master.exists())
            publish = ts.publish
            def late(tmp,dst,overwrite):
                if dst==self.proxy:
                    raise OSError(BUSY)
                publish(tmp,dst,overwrite)
            with patch.object(ts,"publish",side_effect=late):
                status,message=ts.encode(self.src,self.args)
            self.assertEqual(run.call_count,2)
            self.assertEqual(status,"failed")
            self.assertIn("already published",message)
            self.assertTrue(self.master.exists())
            self.assertFalse(self.proxy.exists())

    def test_real_input_option_uses_only_external_scratch(self):
        with self.assertRaises(SystemExit):
            bench.main(["--quality-only","--quality-source",str(self.src),
                        "--output",str(self.root/"result.json")])
        self.assertEqual(list(self.root.iterdir()),[self.src])
        with tempfile.TemporaryDirectory() as folder:
            sample,pal = quality.excerpt(Path(folder),self.src)
            self.assertFalse(pal)
            self.assertEqual(ts.inspect(sample)[0]["nb_frames"],"30")

    def test_dry_run_no_probe(self):
        with patch.object(ts,"hardware_probe",side_effect=AssertionError):
            self.assertEqual(ts.main([str(self.root),"--color-profile","minidv","--encoder",ts.VT,
                                      "--dry-run"]),0)
        self.assertEqual(list(self.root.iterdir()),[self.src])

    @unittest.skipUnless(platform.system()=="Darwin","VideoToolbox requires macOS")
    def test_actual_hardware(self):
        problem = ts.hardware_probe()
        if problem:
            self.skipTest(problem)
        del self.args.selection
        self.args.encoder = ts.VT
        status,detail = ts.encode(self.src,self.args)
        self.assertEqual(status,"success",detail)
        for dst in (self.master,self.proxy):
            record = json.loads(ts.manifest.sidecar(dst).read_text())
            self.assertEqual(record["settings"]["actual_encoder"],ts.VT)
            self.assertIsNone(record["settings"]["fallback_reason"])
            self.assertEqual(record["derivative"]["video"]["color_primaries"],"smpte170m")
            self.assertEqual(quality.pcm(self.root,self.src),quality.pcm(self.root,dst))
