"""Fetch a YouTube video's captions, chapters, details and (optionally) key frames with yt-dlp.

Usage: python scripts/get_youtube_transcript.py <youtube url> --out-dir <folder>
                                                [--language en] [--frames]

Prefers the uploader's captions, then YouTube's automatic captions. With
--frames, the video (picture only, at most 720p) is downloaded to a temporary
folder, its key frames (slides, diagrams) are saved, and the download is deleted.

Writes <out-dir>/transcript.md (chapters as headings, lines starting with a
clickable [mm:ss] link to that moment), transcript.json and, with --frames,
<out-dir>/frames/ (frames.json also lists a link per frame). Prints JSON.
Exit codes: 0 ok, 1 error, 3 no captions and --frames not given.

The code now lives in notes_capture/extract/get_youtube_transcript.py; this file keeps the script entry point.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.extract.get_youtube_transcript import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
