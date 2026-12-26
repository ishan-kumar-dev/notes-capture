"""Fetch a YouTube video's captions, chapters, details and (optionally) key frames with yt-dlp.

Usage: python scripts/get_youtube_transcript.py (or python -m notes_capture.extract.get_youtube_transcript) <youtube url> --out-dir <folder>
                                                [--language en] [--frames]

Prefers the uploader's captions, then YouTube's automatic captions. With
--frames, the video (picture only, at most 720p) is downloaded to a temporary
folder, its key frames (slides, diagrams) are saved, and the download is deleted.

Writes <out-dir>/transcript.md (chapters as headings, lines starting with a
clickable [mm:ss] link to that moment), transcript.json and, with --frames,
<out-dir>/frames/ (frames.json also lists a link per frame). Prints JSON.
Exit codes: 0 ok, 1 error, 3 no captions and --frames not given.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from notes_capture import NO_WINDOW
from notes_capture.extract import extract_frames
from notes_capture.extract.timeline import check_language, format_timestamp, group_lines, render_transcript

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
VIDEO_FORMAT = "bv*[height<=720][ext=mp4]/bv*[height<=720]/b[height<=720]/b"
MAX_FRAMES_VIDEO_SECONDS = 4 * 3600     # longer videos: captions only
MAX_DOWNLOAD = "2G"
YTDLP_TIMEOUT = 1800


class YouTubeError(Exception):
    exit_code = 1


class NoCaptions(YouTubeError):
    exit_code = 3


# ---------- URL ----------

def parse_video_id(url: str) -> str:
    """Accept only real YouTube video links; return the 11-character id."""
    parsed = urlparse(url.strip() if "://" in url else "https://" + url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in YOUTUBE_HOSTS:
        raise YouTubeError(f"Not a YouTube link: {url}")
    if host == "youtu.be":
        candidate = parsed.path.strip("/").split("/")[0]
    elif parsed.path == "/watch":
        candidate = parse_qs(parsed.query).get("v", [""])[0]
    else:
        parts = parsed.path.strip("/").split("/")
        candidate = parts[1] if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed") else ""
    if not VIDEO_ID.match(candidate):
        raise YouTubeError(f"Couldn't find a video id in: {url}")
    return candidate


def canonical_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def moment_link(video_id: str, seconds: float) -> str:
    return f"{canonical_url(video_id)}&t={int(seconds)}s"


# ---------- yt-dlp ----------

def run_ytdlp(args: list[str]) -> subprocess.CompletedProcess:
    exe = shutil.which("yt-dlp")
    if not exe:
        raise YouTubeError("yt-dlp is not installed or not on PATH.")
    try:
        return subprocess.run([exe, "--ignore-config", "--no-playlist", "--no-warnings", *args],
                              creationflags=NO_WINDOW, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=YTDLP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise YouTubeError("yt-dlp took too long (over 30 minutes).")


def fetch_info(video_id: str) -> dict:
    result = run_ytdlp(["-J", "--skip-download", "--", canonical_url(video_id)])
    if result.returncode != 0:
        raise YouTubeError("yt-dlp couldn't read the video: " + (result.stderr.strip()[-400:] or "no output"))
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise YouTubeError("yt-dlp returned unreadable video details.")


def choose_track(info: dict, language: str) -> tuple[str, str] | None:
    """Return ("manual"|"auto", track key) for the best caption track, or None."""
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}
    langs = [language]
    original = (info.get("language") or "").split("-")[0]
    if original and original != language:
        langs.append(original)
    for lang in langs:
        for key in manual:
            if key == lang or key.startswith(lang + "-"):
                return "manual", key
        for preferred in (lang + "-orig", lang):
            if preferred in auto:
                return "auto", preferred
        for key in auto:
            if key.startswith(lang + "-") and "-" not in key[len(lang) + 1:]:
                return "auto", key
    return None


def download_track(video_id: str, kind: str, key: str, work: Path) -> Path:
    flag = "--write-subs" if kind == "manual" else "--write-auto-subs"
    result = run_ytdlp(["--skip-download", flag, "--sub-langs", key, "--sub-format", "json3",
                        "-o", str(work / "subs"), "--", canonical_url(video_id)])
    files = sorted(work.glob("subs*.json3"))
    if result.returncode != 0 or not files:
        raise YouTubeError("yt-dlp couldn't download the captions: " + (result.stderr.strip()[-400:] or "no file"))
    return files[0]


def download_video(video_id: str, work: Path) -> Path:
    """Picture-only download (at most 720p) for frame extraction."""
    result = run_ytdlp(["-f", VIDEO_FORMAT, "--max-filesize", MAX_DOWNLOAD, "-o", str(work / "video.%(ext)s"), "--", canonical_url(video_id)])
    files = sorted(p for p in work.glob("video.*") if p.suffix.lower() in extract_frames.VIDEO_EXTS)
    if result.returncode != 0 or not files:
        raise YouTubeError("yt-dlp couldn't download the video: " + (result.stderr.strip()[-400:] or "no file"))
    return files[0]


# ---------- captions ----------

def parse_json3(data: dict) -> list[dict]:
    """YouTube json3 captions to [{start, text}] with clean text."""
    out = []
    for event in data.get("events") or []:
        segs = event.get("segs")
        if not segs:
            continue
        text = " ".join("".join(s.get("utf8", "") for s in segs).split())
        if text:
            out.append({"start": event.get("tStartMs", 0) / 1000.0, "text": text})
    return out


# ---------- main ----------

def get_transcript(url: str, out_dir: Path, language: str, frames: bool) -> dict:
    try:
        check_language(language)
    except ValueError as e:
        raise YouTubeError(str(e))
    video_id = parse_video_id(url)
    info = fetch_info(video_id)
    if frames and (info.get("duration") or 0) > MAX_FRAMES_VIDEO_SECONDS:
        raise YouTubeError("This video is over 4 hours long; key frames aren't supported for it. "
                           "Run again without --frames for captions only.")
    chapters = [{"start_time": float(c.get("start_time", 0)), "title": " ".join(str(c.get("title", "")).split())}
                for c in (info.get("chapters") or [])]
    track = choose_track(info, language)
    if not track and not frames:
        raise NoCaptions("This video has no captions. Run again with --frames to make notes from its "
                         "slides and diagrams.")
    out_dir.mkdir(parents=True, exist_ok=True)
    result: dict = {}
    lines, source = [], "none"
    with tempfile.TemporaryDirectory(prefix="notes-capture-yt-") as tmp:
        work = Path(tmp)
        if track:
            kind, key = track
            raw = json.loads(download_track(video_id, kind, key, work).read_text(encoding="utf-8"))
            lines = parse_json3(raw)
            source = f"YouTube {'captions' if kind == 'manual' else 'automatic captions'} ({key})"
        if frames:
            video = download_video(video_id, work)
            try:
                result["frames"] = extract_frames.extract_frames(video, out_dir / "frames")
            except extract_frames.FramesError as e:
                raise YouTubeError(str(e))
            add_frame_links(out_dir / "frames" / "frames.json", video_id)
    if track and not lines:
        raise YouTubeError("The captions were empty.")

    groups = group_lines(lines, [c["start_time"] for c in chapters if c["start_time"] > 0])
    meta = [f"Channel: {info.get('channel') or info.get('uploader') or 'unknown'}",
            f"Length: {format_timestamp(info.get('duration') or 0)}",
            f"Link: {canonical_url(video_id)}", f"Captions from: {source}"]
    md = render_transcript(info.get("title") or video_id, meta, groups, chapters,
                           link=lambda s: moment_link(video_id, s),
                           empty_note="This video has no captions. Notes come from its key frames only.")
    (out_dir / "transcript.md").write_text(md, encoding="utf-8")
    (out_dir / "transcript.json").write_text(json.dumps({
        "video_id": video_id, "url": canonical_url(video_id), "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"), "duration": info.get("duration"),
        "upload_date": info.get("upload_date"), "captions_source": source, "chapters": chapters,
        "segments": groups}, indent=2, ensure_ascii=False), encoding="utf-8")
    result.update({"transcript_md": str(out_dir / "transcript.md"), "title": info.get("title"),
                   "url": canonical_url(video_id), "duration": format_timestamp(info.get("duration") or 0),
                   "captions": bool(groups), "captions_source": source,
                   "chapters": len(chapters), "lines": len(groups)})
    return result


def add_frame_links(frames_json: Path, video_id: str) -> None:
    data = json.loads(frames_json.read_text(encoding="utf-8"))
    for f in data["frames"]:
        f["link"] = moment_link(video_id, f["time"])
    data["url"] = canonical_url(video_id)
    frames_json.write_text(json.dumps(data, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="get_youtube_transcript", description="YouTube captions and key frames.")
    p.add_argument("url")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--language", default="en", help="Caption language code (default en)")
    p.add_argument("--frames", action="store_true",
                   help="Also download the video (picture only, max 720p) and save its key frames")
    args = p.parse_args(argv)
    try:
        result = get_transcript(args.url, Path(args.out_dir), args.language, args.frames)
    except YouTubeError as e:
        print(json.dumps({"error": str(e)}))
        return e.exit_code
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
