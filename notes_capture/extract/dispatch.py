"""Works out what a capture is and turns it into source text plus images."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from notes_capture.extract import article, extract_frames, pdf, get_video_transcript, get_youtube_transcript

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
VIDEO_SUFFIXES = extract_frames.VIDEO_EXTS
TEXT_SUFFIXES = {".txt", ".md"}
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"}
MAX_TEXT_BYTES = 5_000_000
SHOT_GLOB, SELECTION_FILE = "shot-*.png", "selection.txt"  # contents of a capture folder made by the app


class ExtractError(Exception):
    pass


def _as_path(ref: str) -> Path | None:
    try:
        path = Path(ref.strip().strip('"'))
        return path if len(ref) < 1000 and path.is_file() else None
    except (OSError, ValueError):
        return None


def _as_folder(ref: str) -> Path | None:
    try:
        path = Path(ref.strip().strip('"'))
        return path if len(ref) < 1000 and path.is_absolute() and path.is_dir() else None
    except (OSError, ValueError):
        return None


def is_link_or_file(ref: str) -> bool:
    url = urlparse(ref.strip()) if ref.strip().lower().startswith(("http://", "https://")) else None
    return bool(url.hostname) if url else _as_path(ref) is not None


def detect(ref: str) -> str:
    """screenshot, text, youtube, video, url or pdf."""
    s = ref.strip()
    if s.lower().startswith(("http://", "https://")):
        return "youtube" if (urlparse(s).hostname or "").lower() in YOUTUBE_HOSTS else "url"
    folder = _as_folder(s)
    if folder:
        if any(folder.glob(SHOT_GLOB)):
            return "screenshot"
        if (folder / SELECTION_FILE).is_file():
            return "text"
        raise ExtractError(f"{folder.name} is a folder; capture a single file instead.")
    path = _as_path(s)
    if path:
        suffix = path.suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            return "screenshot"
        if suffix in VIDEO_SUFFIXES:
            return "video"
        if suffix == ".pdf":
            return "pdf"
        if suffix in TEXT_SUFFIXES:
            return "text"
        raise ExtractError(f"Unsupported file type: {path.name}")
    return "text"


def extract(ref: str, capture_type: str, work_dir: Path) -> dict:
    """{title, text, images, frames, source, url, video_url} for the next steps.

    `images` are screenshots (embedded under Source); `frames` are video key frames by file name,
    which Claude may place next to the ideas they illustrate.
    """
    s = ref.strip()
    if capture_type == "screenshot":
        folder = _as_folder(s)
        if folder:
            shots = sorted(folder.glob(SHOT_GLOB))
            return {"title": "Screenshot", "text": f"({len(shots)} screenshot(s), in order. Read them from the images.)",
                    "images": [str(p) for p in shots], "frames": {}, "source": "screen capture"}
        path = _as_path(s)
        if not path:
            raise ExtractError(f"The screenshot is no longer there: {s}")
        path = path.resolve()
        return {"title": path.stem, "text": f"(Screenshot: {path.name}. Read it from the image.)",
                "images": [str(path)], "frames": {}, "source": path.name}
    if capture_type == "text":
        folder = _as_folder(s)
        if folder:
            s = (folder / SELECTION_FILE).read_text(encoding="utf-8")
        path = None if folder else _as_path(s)
        if path:
            if path.stat().st_size > MAX_TEXT_BYTES:
                raise ExtractError(f"{path.name} is larger than 5 MB.")
            return {"title": path.stem, "text": path.read_text(encoding="utf-8", errors="replace"),
                    "images": [], "frames": {}, "source": path.name}
        if not s:
            raise ExtractError("Nothing to capture: the text is empty.")
        first = next((ln.strip() for ln in s.splitlines() if ln.strip()), "Pasted text")
        return {"title": first[:80], "text": s, "images": [], "frames": {},
                "source": "selected text" if folder else "pasted text"}
    if capture_type in ("youtube", "video"):
        return _video(s, capture_type, work_dir)
    try:
        if capture_type == "url":
            out = article.extract_article(s, work_dir) | {"url": s, "source": s}
        else:
            path = _as_path(s)
            if not path:
                raise ExtractError(f"The file is no longer there: {s}")
            out = pdf.extract_pdf(path) | {"source": path.name}
    except (article.ArticleError, pdf.PdfError) as e:
        raise ExtractError(str(e)) from e
    if len(out["text"].encode("utf-8")) > MAX_TEXT_BYTES:
        raise ExtractError("The source has more than 5 MB of text.")
    return {"images": [], "frames": {}, **out}


def _video(ref: str, capture_type: str, work_dir: Path) -> dict:
    """Captions (if any) plus key frames, via the prototype's transcript scripts."""
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        if capture_type == "youtube":
            result = get_youtube_transcript.get_transcript(ref, work_dir, "en", frames=True)
        else:
            result = get_video_transcript.get_transcript(_as_path(ref).resolve(), work_dir, "en", frames=True)
    except (get_youtube_transcript.YouTubeError, get_video_transcript.VideoError, extract_frames.FramesError) as e:
        raise ExtractError(str(e)) from e
    except subprocess.TimeoutExpired as e:
        raise ExtractError("ffmpeg took too long to read the video.") from e
    text = Path(result["transcript_md"]).read_text(encoding="utf-8")
    frames_dir = work_dir / "frames"
    frame_list = json.loads((frames_dir / "frames.json").read_text(encoding="utf-8"))["frames"]
    text += "\n\n## Key frames (images follow, in this order)\n" + "\n".join(
        f"- {f['file']} at {f['timestamp']}" for f in frame_list)
    if not result["captions"]:
        text += "\n\nNo captions: notes come from the key frames only; spoken content is missing."
    out = {"text": text, "images": [], "frames": {f["file"]: str(frames_dir / f["file"]) for f in frame_list},
           "captions": result["captions"], "duration": result.get("duration")}
    if capture_type == "youtube":
        out.update(title=result.get("title") or "YouTube video", url=result["url"], video_url=result["url"],
                   source=result["url"])
    else:
        out.update(title=Path(ref).stem, source=Path(ref).name)
    return out
