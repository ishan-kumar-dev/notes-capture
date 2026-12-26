"""Tests for notes_capture/extract/get_youtube_transcript.py (was scripts/get_youtube_transcript.py). yt-dlp and the network are faked.
Run: python -m unittest discover -s tests -v"""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.extract import extract_frames  # noqa: E402
from notes_capture.extract import get_youtube_transcript as yt  # noqa: E402

VID = "aircAruvnKk"

INFO = {
    "id": VID, "title": "Neural networks", "channel": "Teacher", "duration": 125,
    "upload_date": "20171005", "language": "en",
    "chapters": [{"start_time": 0, "title": "Intro"}, {"start_time": 60, "title": "Layers"}],
    "subtitles": {"en": [{"ext": "json3"}], "live_chat": [{"ext": "json"}]},
    "automatic_captions": {"en": [{"ext": "json3"}], "en-orig": [{"ext": "json3"}]},
}
NO_CAPTIONS = {**INFO, "subtitles": {}, "automatic_captions": {}}

JSON3 = {"events": [
    {"tStartMs": 0, "segs": [{"utf8": "Hello "}, {"utf8": "there."}]},
    {"tStartMs": 2000},                                   # no segs: skipped
    {"tStartMs": 3000, "segs": [{"utf8": "\n"}]},         # whitespace only: skipped
    {"tStartMs": 10000, "segs": [{"utf8": "Second  idea"}]},
    {"tStartMs": 61000, "segs": [{"utf8": "Layers start here."}]},
]}


class UrlTest(unittest.TestCase):
    def test_accepts_common_youtube_links(self):
        for url in (f"https://www.youtube.com/watch?v={VID}", f"https://youtube.com/watch?v={VID}&t=30s",
                    f"https://youtu.be/{VID}?si=abc", f"https://www.youtube.com/shorts/{VID}",
                    f"https://m.youtube.com/watch?v={VID}", f"https://www.youtube.com/live/{VID}",
                    f"youtube.com/watch?v={VID}"):
            self.assertEqual(yt.parse_video_id(url), VID, url)

    def test_rejects_other_sites_and_bad_ids(self):
        for url in ("https://evil.com/watch?v=" + VID, "https://www.youtube.com.evil.com/watch?v=" + VID,
                    "file:///C:/x", "https://www.youtube.com/watch?v=short", "--exec calc",
                    "https://www.youtube.com/playlist?list=PL123", "https://www.youtube.com/watch?v=" + VID[:-1] + ";"):
            with self.assertRaises(yt.YouTubeError, msg=url):
                yt.parse_video_id(url)

    def test_moment_link(self):
        self.assertEqual(yt.moment_link(VID, 61.9), f"https://www.youtube.com/watch?v={VID}&t=61s")


class TrackChoiceTest(unittest.TestCase):
    def test_prefers_uploader_captions(self):
        self.assertEqual(yt.choose_track(INFO, "en"), ("manual", "en"))

    def test_falls_back_to_original_auto_captions(self):
        info = {**INFO, "subtitles": {"live_chat": []}}
        self.assertEqual(yt.choose_track(info, "en"), ("auto", "en-orig"))

    def test_uses_video_language_when_requested_one_missing(self):
        info = {"language": "hi", "subtitles": {}, "automatic_captions": {"hi": [], "fr-hi": []}}
        self.assertEqual(yt.choose_track(info, "en"), ("auto", "hi"))

    def test_regional_manual_track(self):
        info = {"subtitles": {"en-GB": []}, "automatic_captions": {}}
        self.assertEqual(yt.choose_track(info, "en"), ("manual", "en-GB"))

    def test_none_when_no_captions(self):
        self.assertIsNone(yt.choose_track(NO_CAPTIONS, "en"))


class Json3Test(unittest.TestCase):
    def test_parse_json3_cleans_and_skips_empty(self):
        lines = yt.parse_json3(JSON3)
        self.assertEqual([l["start"] for l in lines], [0.0, 10.0, 61.0])
        self.assertEqual(lines[0]["text"], "Hello there.")
        self.assertEqual(lines[1]["text"], "Second idea")


def fake_run_factory(info=INFO, json3=JSON3, fail_info=False):
    calls = []

    def fake_run(args):
        calls.append(args)
        if "-J" in args:
            if fail_info:
                return subprocess.CompletedProcess(args, 1, "", "ERROR: Video unavailable")
            return subprocess.CompletedProcess(args, 0, json.dumps(info), "")
        out = args[args.index("-o") + 1]
        if "--sub-langs" in args:
            key = args[args.index("--sub-langs") + 1]
            Path(out + f".{key}.json3").write_text(json.dumps(json3), encoding="utf-8")
        elif "-f" in args:
            Path(out.replace("%(ext)s", "mp4")).write_bytes(b"fake video")
        return subprocess.CompletedProcess(args, 0, "", "")

    return fake_run, calls


def fake_extract(video, out_dir, *a, **k):
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "frame-01m05s.png").write_bytes(b"png")
    (out_dir / "frames.json").write_text(json.dumps({"video": video.name, "duration": 125, "frames": [
        {"file": "frame-01m05s.png", "time": 65.0, "timestamp": "01:05"}]}), encoding="utf-8")
    return {"frames_dir": str(out_dir), "frames": 1, "candidates": 3, "duration": "02:05"}


class EndToEndFakedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def test_captions_only_run_writes_transcript_and_passes_safe_args(self):
        fake_run, calls = fake_run_factory()
        with mock.patch.object(yt, "run_ytdlp", side_effect=fake_run):
            result = yt.get_transcript(f"https://youtu.be/{VID}?t=5", self.out, "en", False)
        self.assertEqual(result["captions_source"], "YouTube captions (en)")
        self.assertEqual(result["chapters"], 2)
        self.assertNotIn("frames", result)
        self.assertEqual(len(calls), 2)                      # info + captions, no video download
        for args in calls:                                   # URL always canonical, after "--"
            self.assertEqual(args[-2:], ["--", f"https://www.youtube.com/watch?v={VID}"])
        md = (self.out / "transcript.md").read_text(encoding="utf-8")
        self.assertIn(f"## Layers\n\n[01:01](https://www.youtube.com/watch?v={VID}&t=61s) Layers start here.", md)
        data = json.loads((self.out / "transcript.json").read_text(encoding="utf-8"))
        self.assertEqual(data["video_id"], VID)

    def test_frames_download_picture_only_and_add_links(self):
        fake_run, calls = fake_run_factory()
        with mock.patch.object(yt, "run_ytdlp", side_effect=fake_run), \
             mock.patch.object(extract_frames, "extract_frames", side_effect=fake_extract):
            result = yt.get_transcript(f"https://youtu.be/{VID}", self.out, "en", True)
        self.assertEqual(result["frames"]["frames"], 1)
        download = next(a for a in calls if "-f" in a)
        self.assertEqual(download[download.index("-f") + 1], yt.VIDEO_FORMAT)
        self.assertIn("height<=720", yt.VIDEO_FORMAT)
        frames = json.loads((self.out / "frames" / "frames.json").read_text(encoding="utf-8"))
        self.assertEqual(frames["frames"][0]["link"], f"https://www.youtube.com/watch?v={VID}&t=65s")

    def test_no_captions_exit_3_without_frames_and_nothing_downloaded(self):
        fake_run, calls = fake_run_factory(info=NO_CAPTIONS)
        buf = io.StringIO()
        with mock.patch.object(yt, "run_ytdlp", side_effect=fake_run), redirect_stdout(buf):
            code = yt.main([f"https://youtu.be/{VID}", "--out-dir", str(self.out)])
        self.assertEqual(code, 3)
        self.assertIn("--frames", json.loads(buf.getvalue())["error"])
        self.assertEqual(len(calls), 1)

    def test_no_captions_with_frames_makes_frames_only_notes(self):
        fake_run, _ = fake_run_factory(info=NO_CAPTIONS)
        with mock.patch.object(yt, "run_ytdlp", side_effect=fake_run), \
             mock.patch.object(extract_frames, "extract_frames", side_effect=fake_extract):
            result = yt.get_transcript(f"https://youtu.be/{VID}", self.out, "en", True)
        self.assertFalse(result["captions"])
        self.assertEqual(result["frames"]["frames"], 1)
        self.assertIn("key frames only", (self.out / "transcript.md").read_text(encoding="utf-8"))

    def test_unavailable_video_reports_error(self):
        fake_run, _ = fake_run_factory(fail_info=True)
        with mock.patch.object(yt, "run_ytdlp", side_effect=fake_run):
            with self.assertRaises(yt.YouTubeError) as ctx:
                yt.get_transcript(f"https://youtu.be/{VID}", self.out, "en", False)
        self.assertIn("Video unavailable", str(ctx.exception))


class YtDlpSafetyTest(unittest.TestCase):
    def test_ignores_user_config_files_and_limits_downloads(self):
        seen = {}
        def fake(cmd, **kw):
            seen["cmd"], seen["timeout"] = cmd, kw.get("timeout")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(yt.shutil, "which", return_value="yt-dlp"), \
             mock.patch.object(yt.subprocess, "run", side_effect=fake):
            yt.run_ytdlp(["-J", "--", "x"])
        self.assertEqual(seen["cmd"][1], "--ignore-config")
        self.assertEqual(seen["timeout"], yt.YTDLP_TIMEOUT)

    def test_video_download_has_size_limit(self):
        fake_run, calls = fake_run_factory()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(yt, "run_ytdlp", side_effect=fake_run):
            yt.download_video(VID, Path(tmp))
        self.assertIn("--max-filesize", calls[0])

    def test_very_long_video_refuses_frames_before_downloading(self):
        fake_run, calls = fake_run_factory(info={**INFO, "duration": 5 * 3600})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(yt, "run_ytdlp", side_effect=fake_run):
            with self.assertRaises(yt.YouTubeError):
                yt.get_transcript(f"https://youtu.be/{VID}", Path(tmp), "en", True)
        self.assertEqual(len(calls), 1)

    def test_bad_language_rejected(self):
        with self.assertRaises(yt.YouTubeError):
            yt.get_transcript(f"https://youtu.be/{VID}", Path("out"), "en;--exec", False)

if __name__ == "__main__":
    unittest.main()
