"""Save the key frames of a video (new slide, new diagram) as images with timestamps.

Usage: python scripts/extract_frames.py <video> --out-dir <folder>
                                        [--max 30] [--min-gap 8] [--scene 0.15] [--interval 30] [--max-gap 60]

How frames are chosen:
1. One ffmpeg pass finds every scene change, plus the first frame and a frame at
   least every --interval seconds (for slow animations with no hard cuts), and
   returns a tiny grey thumbnail of each, so nothing large is written yet.
2. Candidates closer than --min-gap seconds to the last kept frame are skipped,
   and so are near-duplicates of any kept frame (a slide shown twice). But once
   --max-gap seconds pass with nothing kept, the next candidate is kept unless it
   matches the last kept frame, so slow-building slides aren't lost.
3. If more than --max remain, an evenly spread subset is kept.
4. Each kept frame is saved as a PNG (max 1280 px wide) a moment after the
   scene change, so animations and transitions have settled.

Writes frame-<08m12s>.png files and frames.json; prints JSON. Exit 1 on error.

The code now lives in notes_capture/extract/extract_frames.py; this file keeps the script entry point.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.extract.extract_frames import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
