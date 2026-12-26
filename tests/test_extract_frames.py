"""Tests for notes_capture/extract/extract_frames.py (was scripts/extract_frames.py). Run: python -m unittest discover -s tests -v"""

import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.extract import extract_frames as ef  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def thumb(level: int) -> bytes:
    return bytes([level]) * ef.THUMB_BYTES


class SelectionTest(unittest.TestCase):
    def test_min_gap_skips_close_changes(self):
        cands = [(0, thumb(0)), (2, thumb(100)), (9, thumb(200))]
        self.assertEqual(ef.select_frames(cands, 30, 8), [0, 9])

    def test_near_duplicates_skipped_even_when_far_apart(self):
        cands = [(0, thumb(50)), (20, thumb(200)), (40, thumb(52))]   # slide shown again
        self.assertEqual(ef.select_frames(cands, 30, 8), [0, 20])

    def test_max_gap_keeps_lookalike_of_older_frame(self):
        cands = [(0, thumb(50)), (20, thumb(200)), (90, thumb(52))]   # 70 s with nothing kept
        self.assertEqual(ef.select_frames(cands, 30, 8), [0, 20, 90])
        self.assertEqual(ef.select_frames(cands, 30, 8, max_gap=0), [0, 20])

    def test_max_gap_still_skips_unchanged_picture(self):
        cands = [(0, thumb(50)), (70, thumb(51))]
        self.assertEqual(ef.select_frames(cands, 30, 8), [0])

    def test_cap_keeps_even_spread_including_first_and_last(self):
        cands = [(i * 10, random.Random(i).randbytes(ef.THUMB_BYTES)) for i in range(50)]  # all distinct
        times = ef.select_frames(cands, 5, 1)
        self.assertEqual(len(times), 5)
        self.assertEqual(times[0], 0)
        self.assertEqual(times[-1], 490)
        self.assertEqual(times, sorted(times))

    def test_cap_of_one(self):
        self.assertEqual(ef.select_frames([(0, thumb(0)), (20, thumb(200))], 1, 1), [0])

    def test_settled_time_stays_before_next_change_and_end(self):
        self.assertEqual(ef.settled_time(10, [10, 30], 100), 11)
        self.assertAlmostEqual(ef.settled_time(10, [10, 10.5], 100), 10.45)
        self.assertAlmostEqual(ef.settled_time(99.5, [99.5], 100), 99.9)
        self.assertEqual(ef.settled_time(5, [5], 0), 6)


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class RealVideoTest(unittest.TestCase):
    """A generated 4-scene video: red, blue, test pattern, red again (a repeated slide)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.video = self.dir / "slides.mp4"
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "color=c=red:s=640x360:d=10:r=10",
             "-f", "lavfi", "-i", "color=c=blue:s=640x360:d=10:r=10",
             "-f", "lavfi", "-i", "testsrc=s=640x360:d=10:r=10",
             "-f", "lavfi", "-i", "color=c=red:s=640x360:d=10:r=10",
             "-filter_complex", "[0][1][2][3]concat=n=4:v=1:a=0",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(self.video)], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_extracts_one_frame_per_new_scene_and_skips_repeat(self):
        out = self.dir / "frames"
        result = ef.extract_frames(self.video, out)
        self.assertEqual(result["candidates"], 4)
        data = json.loads((out / "frames.json").read_text(encoding="utf-8"))
        self.assertEqual([f["timestamp"] for f in data["frames"]], ["00:00", "00:10", "00:20"])
        for f in data["frames"]:
            self.assertTrue((out / f["file"]).is_file())
        self.assertEqual(data["frames"][1]["file"], "frame-00m10s.png")

    def test_interval_adds_frames_when_nothing_changes(self):
        still = self.dir / "still.mp4"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=gray:s=320x180:d=25:r=5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        str(still)], check=True)
        self.assertEqual(len(ef.scene_candidates(still, 0.15, 0)), 1)            # first frame only
        times = [t for t, _ in ef.scene_candidates(still, 0.15, 10)]
        self.assertEqual([round(t) for t in times], [0, 10, 20])
        # identical frames are then removed as duplicates
        self.assertEqual(ef.extract_frames(still, self.dir / "s", interval=10)["frames"], 1)

    def test_candidate_cap_stops_a_video_that_changes_every_frame(self):
        noisy = self.dir / "noise.mp4"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "nullsrc=s=160x90:d=6:r=25,geq=random(1)*255:128:128", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(noisy)], check=True)
        with mock.patch.object(ef, "MAX_CANDIDATES", 20):
            cands = ef.scene_candidates(noisy, 0.01, 0)
        self.assertEqual(len(cands), 20)

    def test_cli_rejects_non_video(self):
        txt = self.dir / "a.txt"
        txt.write_text("x", encoding="utf-8")
        self.assertEqual(ef.main([str(txt), "--out-dir", str(self.dir / "o")]), 1)


if __name__ == "__main__":
    unittest.main()
