"""Tests for notes_capture/extract/get_video_transcript.py (was scripts/get_video_transcript.py) with real ffmpeg on generated videos.
Run: python -m unittest discover -s tests -v"""

import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.extract import get_video_transcript as gv  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
SRT = ("1\n00:00:01,000 --> 00:00:03,000\nWelcome to the talk.\n\n"
       "2\n00:00:12,000 --> 00:00:14,000\nHere is a diagram.\n")


def make_video(path: Path, seconds: int = 20, subtitle: Path | None = None) -> None:
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=red:s=320x180:d={seconds // 2}:r=10",
            "-f", "lavfi", "-i", f"testsrc=s=320x180:d={seconds // 2}:r=10"]
    if subtitle:
        args += ["-i", str(subtitle)]
    args += ["-filter_complex", "[0][1]concat=n=2:v=1:a=0[v]", "-map", "[v]"]
    if subtitle:
        args += ["-map", "2:0", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, check=True)


class SidecarTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.video = self.dir / "talk.mp4"
        self.video.write_bytes(b"")

    def tearDown(self):
        self.tmp.cleanup()

    def test_prefers_language_then_plain_then_other(self):
        self.assertIsNone(gv.find_sidecar(self.video, "en"))
        (self.dir / "talk.de.srt").write_text(SRT, encoding="utf-8")
        self.assertEqual(gv.find_sidecar(self.video, "en").name, "talk.de.srt")
        (self.dir / "talk.vtt").write_text("WEBVTT\n", encoding="utf-8")
        self.assertEqual(gv.find_sidecar(self.video, "en").name, "talk.vtt")
        (self.dir / "talk.en.srt").write_text(SRT, encoding="utf-8")
        self.assertEqual(gv.find_sidecar(self.video, "en").name, "talk.en.srt")

    def test_embedded_track_choice(self):
        info = {"streams": [{"index": 0, "codec_type": "video"},
                            {"index": 2, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"},
                            {"index": 3, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "fre"}},
                            {"index": 4, "codec_type": "subtitle", "codec_name": "mov_text", "tags": {"language": "eng"}}]}
        self.assertEqual(gv.pick_embedded_track(info, "en"), 4)
        self.assertEqual(gv.pick_embedded_track(info, "de"), 3)       # first text track
        self.assertIsNone(gv.pick_embedded_track({"streams": info["streams"][:2]}, "en"))  # bitmap only

    def test_chapters(self):
        info = {"chapters": [{"start_time": "0.0", "tags": {"title": "Intro"}},
                             {"start_time": "60.5", "tags": {"title": " Part   two "}},
                             {"start_time": "90", "tags": {}}]}
        self.assertEqual(gv.read_chapters(info), [{"start_time": 0.0, "title": "Intro"},
                                                  {"start_time": 60.5, "title": "Part two"}])


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class RealVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sidecar_captions_and_frames(self):
        video = self.dir / "lecture.mp4"
        make_video(video)
        (self.dir / "lecture.srt").write_text(SRT, encoding="utf-8")
        result = gv.get_transcript(video, self.dir / "out", "en", frames=True)
        self.assertTrue(result["captions"])
        self.assertEqual(result["captions_source"], "subtitle file lecture.srt")
        md = (self.dir / "out" / "transcript.md").read_text(encoding="utf-8")
        self.assertIn("[00:01] Welcome to the talk.", md)
        self.assertEqual(result["frames"]["frames"], 2)
        self.assertTrue((self.dir / "out" / "frames" / "frame-00m10s.png").is_file())

    def test_embedded_subtitle_track(self):
        srt = self.dir / "subs.srt"
        srt.write_text(SRT, encoding="utf-8")
        video = self.dir / "embedded.mp4"
        make_video(video, subtitle=srt)
        result = gv.get_transcript(video, self.dir / "out", "en", frames=False)
        self.assertIn("inside the video", result["captions_source"])
        md = (self.dir / "out" / "transcript.md").read_text(encoding="utf-8")
        self.assertIn("Here is a diagram.", md)

    def test_no_captions_exit_3_without_frames(self):
        video = self.dir / "silent.mp4"
        make_video(video)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = gv.main([str(video), "--out-dir", str(self.dir / "out")])
        self.assertEqual(code, 3)
        self.assertIn("--frames", json.loads(buf.getvalue())["error"])

    def test_no_captions_with_frames_makes_frames_only_notes(self):
        video = self.dir / "silent.mp4"
        make_video(video)
        result = gv.get_transcript(video, self.dir / "out", "en", frames=True)
        self.assertFalse(result["captions"])
        self.assertGreaterEqual(result["frames"]["frames"], 1)
        md = (self.dir / "out" / "transcript.md").read_text(encoding="utf-8")
        self.assertIn("key frames only", md)

    def test_rejects_audio_and_missing_files(self):
        mp3 = self.dir / "talk.mp3"
        mp3.write_bytes(b"x")
        with self.assertRaises(gv.VideoError) as ctx:
            gv.get_transcript(mp3, self.dir / "out", "en", frames=False)
        self.assertIn("Not a supported video file", str(ctx.exception))
        with self.assertRaises(gv.VideoError):
            gv.get_transcript(self.dir / "missing.mp4", self.dir / "out", "en", frames=False)


class InputSafetyTest(unittest.TestCase):
    def test_bad_language_rejected_before_any_file_access(self):
        with self.assertRaises(gv.VideoError):
            gv.get_transcript(Path("missing.mp4"), Path("out"), "../../x", frames=False)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
    def test_protocol_looking_name_is_read_as_a_plain_local_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "concat_a.mp4"
            make_video(video, seconds=4)
            self.assertTrue(gv.extract_frames.local_input(video).endswith("concat_a.mp4"))
            self.assertTrue(Path(gv.extract_frames.local_input(video)).is_absolute())
            info = gv.probe(video)
            self.assertGreater(float(info["format"]["duration"]), 3)

if __name__ == "__main__":
    unittest.main()
