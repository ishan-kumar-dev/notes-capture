"""Captions, chapters and key frames from a local video file (mp4, mkv, mov, webm...).

Usage: python scripts/get_video_transcript.py <video> --out-dir <folder>
                                              [--language en] [--frames]

Captions are taken from, in order:
1. a subtitle file next to the video: <name>.<lang>.srt/.vtt or <name>.srt/.vtt
2. a text subtitle track inside the video file (SRT, WebVTT, mov_text, ASS)
If neither exists, the transcript says so; with --frames the key frames (slides,
diagrams, on-screen text) are still saved so notes can be made from them.

Writes <out-dir>/transcript.md, transcript.json and, with --frames,
<out-dir>/frames/ (see extract_frames.py). Prints JSON.
Exit codes: 0 ok, 1 error, 3 no captions and --frames not given.

The code now lives in notes_capture/extract/get_video_transcript.py; this file keeps the script entry point.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.extract.get_video_transcript import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
