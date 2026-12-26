"""Captions, chapters and key frames from a local video file (mp4, mkv, mov, webm...).

Usage: python scripts/get_video_transcript.py (or python -m notes_capture.extract.get_video_transcript) <video> --out-dir <folder>
                                              [--language en] [--frames]

Captions are taken from, in order:
1. a subtitle file next to the video: <name>.<lang>.srt/.vtt or <name>.srt/.vtt
2. a text subtitle track inside the video file (SRT, WebVTT, mov_text, ASS)
If neither exists, the transcript says so; with --frames the key frames (slides,
diagrams, on-screen text) are still saved so notes can be made from them.

Writes <out-dir>/transcript.md, transcript.json and, with --frames,
<out-dir>/frames/ (see extract_frames.py). Prints JSON.
Exit codes: 0 ok, 1 error, 3 no captions and --frames not given.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from notes_capture import NO_WINDOW
from notes_capture.extract import extract_frames
from notes_capture.extract.timeline import check_language, format_timestamp, group_lines, parse_srt_vtt, render_transcript

TEXT_SUB_CODECS = {"subrip", "srt", "webvtt", "mov_text", "ass", "ssa", "text"}


class VideoError(Exception):
    exit_code = 1


class NoCaptions(VideoError):
    exit_code = 3


def find_sidecar(video: Path, language: str) -> Path | None:
    """<name>.<lang>.srt/.vtt preferred, then <name>.srt/.vtt, then any <name>.*.srt/.vtt."""
    stem, folder = video.stem, video.parent
    for ext in (".srt", ".vtt"):
        p = folder / f"{stem}.{language}{ext}"
        if p.is_file():
            return p
    for ext in (".srt", ".vtt"):
        p = folder / f"{stem}{ext}"
        if p.is_file():
            return p
    others = sorted(p for p in folder.glob(f"{stem}.*") if p.suffix.lower() in (".srt", ".vtt"))
    return others[0] if others else None


def probe(video: Path) -> dict:
    out = subprocess.run([extract_frames.tool("ffprobe"), "-v", "error", *extract_frames.LOCAL_ONLY, "-show_chapters",
                          "-show_entries", "format=duration:stream=index,codec_type,codec_name:stream_tags=language",
                          "-of", "json", extract_frames.local_input(video)], creationflags=NO_WINDOW, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=extract_frames.TIMEOUT)
    if out.returncode != 0:
        raise VideoError(f"Couldn't read {video.name} (is it a video file?).")
    return json.loads(out.stdout or "{}")


def pick_embedded_track(info: dict, language: str) -> int | None:
    subs = [s for s in info.get("streams", [])
            if s.get("codec_type") == "subtitle" and s.get("codec_name") in TEXT_SUB_CODECS]
    if not subs:
        return None
    for s in subs:
        lang = (s.get("tags") or {}).get("language", "")
        if lang.startswith(language) or (language == "en" and lang == "eng"):
            return s["index"]
    return subs[0]["index"]


def extract_embedded(video: Path, index: int, work: Path) -> str:
    dest = work / "embedded.srt"
    proc = subprocess.run([extract_frames.tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                           *extract_frames.LOCAL_ONLY, "-i", extract_frames.local_input(video),
                           "-map", f"0:{index}", "-f", "srt", str(dest)],
                          creationflags=NO_WINDOW, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0 or not dest.is_file():
        raise VideoError("ffmpeg couldn't read the subtitle track: " + proc.stderr.strip()[-300:])
    return dest.read_text(encoding="utf-8", errors="replace")


def read_chapters(info: dict) -> list[dict]:
    chapters = []
    for c in info.get("chapters") or []:
        title = " ".join(str((c.get("tags") or {}).get("title", "")).split())
        if title:
            chapters.append({"start_time": float(c.get("start_time", 0)), "title": title})
    return chapters


def get_transcript(video: Path, out_dir: Path, language: str, frames: bool) -> dict:
    try:
        check_language(language)
    except ValueError as e:
        raise VideoError(str(e))
    if not video.is_file():
        raise VideoError(f"File not found: {video}")
    if video.suffix.lower() not in extract_frames.VIDEO_EXTS:
        raise VideoError(f"Not a supported video file: {video.name} "
                         f"(supported: {', '.join(sorted(extract_frames.VIDEO_EXTS))})")
    info = probe(video)
    duration = float((info.get("format") or {}).get("duration") or 0)
    chapters = read_chapters(info)

    lines, source = [], "none"
    sidecar = find_sidecar(video, language)
    if sidecar:
        lines = parse_srt_vtt(sidecar.read_text(encoding="utf-8", errors="replace"))
        source = f"subtitle file {sidecar.name}"
    else:
        index = pick_embedded_track(info, language)
        if index is not None:
            with tempfile.TemporaryDirectory(prefix="notes-capture-sub-") as tmp:
                lines = parse_srt_vtt(extract_embedded(video, index, Path(tmp)))
            source = f"subtitle track inside the video (stream {index})"
    if not lines and not frames:
        raise NoCaptions("This video has no captions (no subtitle file next to it and no subtitle track "
                         "inside it). Run again with --frames to make notes from its slides and diagrams.")

    groups = group_lines(lines, [c["start_time"] for c in chapters if c["start_time"] > 0])
    out_dir.mkdir(parents=True, exist_ok=True)
    md = render_transcript(video.name, [f"Length: {format_timestamp(duration)}", f"Captions from: {source}"],
                           groups, chapters,
                           empty_note="No captions were found for this video. Notes come from its key frames only.")
    (out_dir / "transcript.md").write_text(md, encoding="utf-8")
    (out_dir / "transcript.json").write_text(json.dumps({
        "video": video.name, "duration": duration, "captions_source": source,
        "chapters": chapters, "segments": groups}, indent=2, ensure_ascii=False), encoding="utf-8")
    result = {"transcript_md": str(out_dir / "transcript.md"), "captions": bool(groups),
              "captions_source": source, "lines": len(groups), "chapters": len(chapters),
              "duration": format_timestamp(duration)}
    if frames:
        try:
            result["frames"] = extract_frames.extract_frames(video, out_dir / "frames")
        except extract_frames.FramesError as e:
            raise VideoError(str(e))
    return result


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="get_video_transcript", description="Captions and key frames from a video file.")
    p.add_argument("video")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--language", default="en", help="Preferred caption language (default en)")
    p.add_argument("--frames", action="store_true", help="Also save key frames (slides, diagrams)")
    args = p.parse_args(argv)
    try:
        result = get_transcript(Path(args.video), Path(args.out_dir), args.language, args.frames)
    except subprocess.TimeoutExpired:
        print(json.dumps({"error": "ffmpeg took too long to read the video."}))
        return 1
    except (VideoError, extract_frames.FramesError) as e:
        print(json.dumps({"error": str(e)}))
        return getattr(e, "exit_code", 1)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
