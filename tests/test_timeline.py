"""Tests for notes_capture/extract/timeline.py (was scripts/timeline.py). Run: python -m unittest discover -s tests -v"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.extract import timeline as tl  # noqa: E402


class TimestampTest(unittest.TestCase):
    def test_format_timestamp(self):
        self.assertEqual(tl.format_timestamp(0), "00:00")
        self.assertEqual(tl.format_timestamp(75.9), "01:15")
        self.assertEqual(tl.format_timestamp(3725), "1:02:05")

    def test_file_timestamp(self):
        self.assertEqual(tl.file_timestamp(492), "08m12s")
        self.assertEqual(tl.file_timestamp(3725), "1h02m05s")


class SubtitleParseTest(unittest.TestCase):
    def test_srt(self):
        srt = ("1\n00:00:01,500 --> 00:00:03,000\nHello <i>there</i>.\n\n"
               "2\n00:01:05,000 --> 00:01:07,000\nSecond\nline\n\n"
               "3\n00:01:08,000 --> 00:01:09,000\n   \n")
        lines = tl.parse_srt_vtt(srt)
        self.assertEqual(lines, [{"start": 1.5, "text": "Hello there."}, {"start": 65.0, "text": "Second line"}])

    def test_vtt_with_header_cue_ids_and_rolling_duplicates(self):
        vtt = ("﻿WEBVTT\nKind: captions\n\n"
               "intro\n00:00.000 --> 00:02.000 align:start\n<c>So today</c>\n\n"
               "00:01.000 --> 00:03.000\nSo today we look\n\n"
               "00:03.000 --> 00:04.000\nSo today we look\n\n"
               "00:10.000 --> 00:12.000\n{\\an8}At layers\n")
        lines = tl.parse_srt_vtt(vtt)
        self.assertEqual([l["text"] for l in lines], ["So today we look", "At layers"])
        self.assertEqual(lines[0]["start"], 0.0)

    def test_hours_in_timestamps(self):
        lines = tl.parse_srt_vtt("1\n01:02:03,004 --> 01:02:05,000\nLate\n")
        self.assertAlmostEqual(lines[0]["start"], 3723.004)


class GroupAndRenderTest(unittest.TestCase):
    def test_grouping_merges_fragments_and_respects_chapters(self):
        lines = [{"start": s, "text": t} for s, t in
                 [(0, "a"), (3, "b."), (9, "c"), (12, "d"), (45, "e"), (58, "f"), (61, "g")]]
        groups = tl.group_lines(lines, breaks=[60])
        starts = [g["start"] for g in groups]
        self.assertEqual(groups[0]["text"], "a b.")
        self.assertIn(61, starts)

    def test_render_with_links_chapters_and_paragraphs(self):
        groups = [{"start": 0, "text": "Hello."}, {"start": 30, "text": "More."}, {"start": 61, "text": "Layers."}]
        chapters = [{"start_time": 0.0, "title": "Intro"}, {"start_time": 60.0, "title": "Layers"}]
        md = tl.render_transcript("Talk", ["Length: 02:05"], groups, chapters, link=lambda s: f"L{int(s)}")
        self.assertIn("# Transcript: Talk\n\n- Length: 02:05", md)
        self.assertIn("- [01:00](L60) Layers", md)
        self.assertIn("## Intro\n\n[00:00](L0) Hello.\n\n[00:30](L30) More.\n\n## Layers\n\n[01:01](L61)", md)

    def test_render_plain_timestamps_and_empty_note(self):
        md = tl.render_transcript("V", [], [{"start": 5, "text": "Hi"}], [])
        self.assertIn("[00:05] Hi", md)
        empty = tl.render_transcript("V", [], [], [], empty_note="No captions.")
        self.assertTrue(empty.rstrip().endswith("No captions."))


class SafetyTest(unittest.TestCase):
    def test_caption_text_cannot_carry_obsidian_code_html_or_links(self):
        evil = "`$= app.vault.adapter.remove('x')` <%* tR += 1 %> <script>x</script> [[Secret]] ![[a.png]]"
        md = tl.render_transcript(evil, [evil], [{"start": 1, "text": evil}],
                                  [{"start_time": 0.0, "title": evil}])
        for bad in ("`", "<%", "<script", "[[", "![["):
            self.assertNotIn(bad, md.split("\n", 1)[1] if bad == "`" else md, bad)
        self.assertIn("&lt;script&gt;", md)

    def test_language_codes(self):
        for ok in ("en", "hi", "en-GB", "zh-Hans", "fil"):
            self.assertEqual(tl.check_language(ok), ok)
        for bad in ("../../x", "en/../a", "", "-x", "english language"):
            with self.assertRaises(ValueError, msg=bad):
                tl.check_language(bad)

if __name__ == "__main__":
    unittest.main()
