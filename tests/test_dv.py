"""Exercise the encoded DIF checks with disposable synthetic media only."""
from array import array
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import tapeshift_dv as dv


NTSC = dict(codec_name="dvvideo", width=720, height=480, pix_fmt="yuv411p")
PAL = dict(NTSC, height=576, pix_fmt="yuv420p")


class DVChecks(unittest.TestCase):
    def test_unavailable_and_unsupported(self):
        self.assertEqual(dv.analyze("none", {"codec_name": "prores"})["status"], "not_applicable")
        unsupported = dv.analyze("none", dict(NTSC, pix_fmt="yuv422p"))
        self.assertEqual(unsupported["status"], "unsupported")
        self.assertTrue(unsupported["issues"])
        self.assertEqual(dv.analyze("missing.dv", NTSC)["status"], "incomplete")

    def test_partial_frame_and_event_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "short.dv")
            path.write_bytes(b"partial")
            self.assertEqual(dv.analyze(path, NTSC)["status"], "incomplete")
            with path.open("wb") as file:
                file.truncate(120000 * (dv.EVENT_LIMIT + 1))
            report = dv.analyze(path, NTSC)
            self.assertEqual(report["status"], "review")
            self.assertEqual(report["counts"]["dif_structure"], dv.EVENT_LIMIT + 1)
            self.assertEqual(len(report["events"]), dv.EVENT_LIMIT)
            self.assertTrue(report["notes"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_encoded_markers_raw_and_wrapped(self):
        def ff(*args):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *map(str, args)], check=True)

        with tempfile.TemporaryDirectory() as tmp:
            for profile, rate, size in ((NTSC, "30000/1001", 120000), (PAL, "25", 144000)):
                path = Path(tmp, f"sample{size}.dv")
                ff("-f", "lavfi", "-i", f"testsrc2=size=720x{profile['height']}:rate={rate}:duration=0.3",
                   "-f", "lavfi", "-i", "sine=frequency=421:sample_rate=48000:duration=0.3",
                   "-c:v", "dvvideo", "-pix_fmt", profile["pix_fmt"], "-threads", "1",
                   "-c:a", "pcm_s16le", "-ac", "2", "-shortest", path)
                report = dv.analyze(path, profile)
                self.assertEqual(report["status"], "checked", report)
                self.assertFalse(report["notes"])
                media = bytearray(path.read_bytes())
                self.assertEqual(report["frames_checked"], len(media) // size)
                # Mark one video DIF block in frame 1 and one full audio block in frame 2.
                media[size + 7 * 80 + 3] |= 0xA0
                start = 2 * size + 6 * 80 + 8
                media[start:start+72] = b"\x80\x00" * 36
                path.write_bytes(media)
                avi = path.with_suffix(".avi")
                ff("-i", path, "-map", "0:v:0", "-c:v", "copy", avi)
                for src in (path, avi):
                    result = dv.analyze(src, profile)
                    self.assertEqual(result["status"], "review", result)
                    self.assertEqual(result["events"], [
                        dict(frame=1, kind="video_sta", sta={"A": 1}),
                        dict(frame=2, kind="audio_errors", blocks=1, invalid_samples_by_channel=[36,0])])
                    self.assertEqual(len(result["issues"]), 2)
                    json.dumps(result)
                self.assertEqual(path.read_bytes(), media)
                # Simulate 12-bit AAUX quantization and the corresponding invalid code.
                for block in range(2 * size, 3 * size, 80):
                    if media[block] >> 5 == 3 and media[block+3] == 0x50:
                        media[block+7] |= 1
                media[start:start+72] = b"\x80\x80\x00" * 24
                path.write_bytes(media)
                result = dv.analyze(path, profile)
                self.assertEqual(result["counts"]["audio_blocks"], 1)
                self.assertNotIn("invalid_samples_by_channel",result)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_invalid_samples_exclude_padding_and_match_decoded_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            for profile, rate, size in ((NTSC, "30000/1001", 120000), (PAL, "25", 144000)):
                # Nonzero DC on both channels. Only the reserved marker decodes to zero.
                path = Path(tmp, f"padding{size}.dv")
                subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",
                                f"color=size=720x{profile['height']}:rate={rate}:duration=0.3",
                                "-f","lavfi","-i","aevalsrc=0.5|-0.25:s=48000",
                                "-pix_fmt",profile["pix_fmt"],"-c:v","dvvideo","-threads","1",
                                "-c:a","pcm_s16le","-ac","2","-shortest",str(path)],check=True)
                data = bytearray(path.read_bytes())
                first = data[size:2*size]
                second = data[2*size:3*size]
                path.write_bytes(first*3)
                self.assertNotIn("repeated_av_frames",dv.analyze(path,profile,[False,True,True]))
                for seq,block in [(0,0),(1,2),(2,3),(3,7),(4,8),(6,0),(8,4),(9,5)]:
                    start = seq*12000+(6+block*16)*80+8
                    second[start:start+72] = dv.AUDIO_ERRORS[0]
                path.write_bytes(first + second*2)
                report = dv.analyze(path,profile,[False,True,True])
                raw = subprocess.check_output(["ffmpeg","-v","error","-i",str(path),"-map","0:a:0",
                                               "-f","s16le","-"])
                zeros = [array("h",raw)[i::2].count(0) for i in (0,1)]
                self.assertEqual(report["invalid_samples_by_channel"],zeros)
                self.assertEqual(report["counts"]["invalid_audio_samples"],sum(zeros))
                self.assertTrue(all(zeros))
                self.assertLess(sum(zeros),16*36)
                self.assertNotIn("repeated_av_frames",report)
                # Disagreeing AAUX frame lengths cannot support an exact sample count.
                pack = next(p for p in range(6*80,12000,16*80) if second[p+3] == 0x50)
                second[pack+4] ^= 1
                path.write_bytes(first+second)
                self.assertNotIn("invalid_samples_by_channel",dv.analyze(path,profile))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_repeats_require_both_picture_and_changing_embedded_audio(self):
        import tapeshift_verify as verify

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp,"repeat.dv")
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",
                            "testsrc2=size=720x480:rate=30000/1001:duration=0.4",
                            "-f","lavfi","-i","sine=frequency=421:sample_rate=48000",
                            "-pix_fmt","yuv411p","-c:v","dvvideo","-threads","1",
                            "-c:a","pcm_s16le","-ac","2","-shortest",str(path)],check=True)
            data = path.read_bytes()
            frames = [data[i*120000:(i+1)*120000] for i in range(6)]
            # Keep picture 1 but substitute the new audio from frame 2.
            static = bytearray(frames[1])
            for seq in range(10):
                for block in range(6,150,16):
                    p = seq*12000+block*80
                    static[p:p+80] = frames[2][p:p+80]
            body = frames[0]+frames[1]*3+static+frames[3]+frames[4]*2
            path.write_bytes(body)
            clip = verify.scan(path,Path(tmp),0)
            self.assertFalse(clip.issues)
            self.assertEqual(clip.events["repeated_frames"],[[2,5],[7,8]])
            self.assertEqual(clip.events["repeated_av_frames"],[[2,4],[7,8]])
            self.assertIn("embedded DV",clip.events["repeated_av_basis"])
            restored = verify.Clip(path)
            restored.restore(json.loads(json.dumps(clip.checkpoint())),Path(tmp),1)
            self.assertEqual(restored.events,clip.events)
            self.assertEqual(path.read_bytes(),body)
            self.assertNotIn("repeated_av_frames",dv.analyze(path,NTSC,[False]+[True]*6))
            self.assertNotIn("repeated_av_frames",dv.analyze(path,NTSC,[False]*8))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_raw_ntsc_timing_and_damage_preview(self):
        import tapeshift_verify as verify

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "archive")
            root.mkdir()
            clean = root / "a.dv"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=720x480:rate=30000/1001:duration=1",
                            "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000:duration=1",
                            "-pix_fmt", "yuv411p", "-c:v", "dvvideo", "-threads", "1",
                            "-c:a", "pcm_s16le", "-ac", "2", str(clean)], check=True)
            data = bytearray(clean.read_bytes())
            data[120000*20 + 7*80 + 3] |= 0xA0
            damaged = root / "b.dv"
            damaged.write_bytes(data)
            report = verify.audit(root, Path(tmp), previews=3)
            a, b = report["clips"]
            self.assertEqual(a["rate"], "30000/1001")
            self.assertFalse(a["issues"], a["issues"])
            self.assertEqual(b["dv"]["events"][0]["frame"], 20)
            self.assertFalse(report["candidates"])
            first = report["previews"][0]
            self.assertIn("video_sta", first["reason"])
            self.assertEqual([(v["path"], v["frame"]) for v in first["views"]],
                             [(str(root / "b.dv"), 20), (str(root / "a.dv"), 20)])
            self.assertTrue(first["views"][1]["jpeg"])
            self.assertEqual(data, damaged.read_bytes())
