"""Save the key frames of a video (new slide, new diagram) as images with timestamps.

Usage: python scripts/extract_frames.py (or python -m notes_capture.extract.extract_frames) <video> --out-dir <folder>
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
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from notes_capture import NO_WINDOW
from notes_capture.extract.timeline import file_timestamp, format_timestamp

THUMB_W, THUMB_H = 32, 18
THUMB_BYTES = THUMB_W * THUMB_H
DUPLICATE_DIFF = 6.0      # mean grey-level difference (0-255) below which frames count as the same
SETTLE_SECONDS = 1.0
MAX_CANDIDATES = 3000      # stop scanning a video that changes on every frame
LOCAL_ONLY = ["-protocol_whitelist", "file"]   # never let a crafted file make ffmpeg fetch URLs
TIMEOUT = 60
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
_PTS = re.compile(r"pts_time:\s*([0-9.]+)")


class FramesError(Exception):
    pass


def tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise FramesError(f"{name} is not installed or not on PATH.")
    return path


def local_input(video: Path) -> str:
    """Absolute path, so a name like '-x' or 'concat:a|b' is read as a plain file."""
    return str(video.resolve())


def probe_duration(video: Path) -> float:
    try:
        out = subprocess.run([tool("ffprobe"), "-v", "error", *LOCAL_ONLY, "-show_entries", "format=duration",
                              "-of", "default=noprint_wrappers=1:nokey=1", local_input(video)],
                             creationflags=NO_WINDOW, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise FramesError(f"ffprobe took too long to read {video.name}.")
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise FramesError(f"Couldn't read the length of {video.name} (is it a video file?).")


def scene_candidates(video: Path, scene: float, interval: float) -> list[tuple[float, bytes]]:
    """[(time, grey 32x18 thumbnail)] for the first frame, every scene change and,
    if interval > 0, a frame at least every `interval` seconds."""
    periodic = f"+gte(t-prev_selected_t\\,{interval})" if interval > 0 else ""
    vf = f"select='eq(n\\,0)+gt(scene\\,{scene}){periodic}',showinfo,scale={THUMB_W}:{THUMB_H},format=gray"
    proc = subprocess.Popen([tool("ffmpeg"), "-hide_banner", "-nostats", *LOCAL_ONLY, "-i", local_input(video),
                             "-an", "-sn", "-vf", vf, "-fps_mode", "vfr", "-f", "rawvideo", "pipe:1"],
                            creationflags=NO_WINDOW, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    times: list[float] = []
    tail: list[str] = []

    def read_stderr() -> None:   # showinfo prints one line per selected frame; keep only what's needed
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace")
            m = _PTS.search(line)
            if m and "showinfo" in line:
                times.append(float(m.group(1)))
            else:
                tail[:] = (tail + [line])[-5:]

    reader = threading.Thread(target=read_stderr, daemon=True)
    reader.start()
    thumbs: list[bytes] = []
    while len(thumbs) < MAX_CANDIDATES:
        chunk = proc.stdout.read(THUMB_BYTES)
        if len(chunk) < THUMB_BYTES:
            break
        thumbs.append(chunk)
    capped = len(thumbs) >= MAX_CANDIDATES
    if capped:
        proc.kill()
    proc.stdout.close()
    proc.wait()
    reader.join(timeout=10)
    proc.stderr.close()
    if proc.returncode != 0 and not capped:
        raise FramesError("ffmpeg couldn't read the video: " + "".join(tail).strip()[-300:])
    return list(zip(times, thumbs))


def difference(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / max(len(a), 1)


def select_frames(cands: list[tuple[float, bytes]], max_frames: int, min_gap: float,
                  max_gap: float = 60.0) -> list[float]:
    """max_gap > 0: after that many seconds without a kept frame, keep the next candidate
    unless it matches the last kept frame (slow-building slides look alike as thumbnails)."""
    kept: list[tuple[float, bytes]] = []
    for t, thumb in cands:
        if kept and t - kept[-1][0] < min_gap:
            continue
        overdue = max_gap > 0 and kept and t - kept[-1][0] >= max_gap
        if overdue:
            if difference(thumb, kept[-1][1]) < DUPLICATE_DIFF:
                continue
        elif any(difference(thumb, k[1]) < DUPLICATE_DIFF for k in kept):
            continue
        kept.append((t, thumb))
    times = [t for t, _ in kept]
    if len(times) > max_frames:
        step = (len(times) - 1) / (max_frames - 1) if max_frames > 1 else 0
        times = [times[round(i * step)] for i in range(max_frames)]
    return times


def settled_time(t: float, all_times: list[float], duration: float) -> float:
    """A moment after the scene change, but before the next change and the end."""
    limit = duration - 0.1 if duration > 0 else t + SETTLE_SECONDS
    later = [x for x in all_times if x > t]
    if later:
        limit = min(limit, later[0] - 0.05)
    return max(t, min(t + SETTLE_SECONDS, limit))


def save_frame(video: Path, t: float, dest: Path) -> None:
    try:
        proc = subprocess.run([tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}",
                               *LOCAL_ONLY, "-i", local_input(video), "-frames:v", "1",
                               "-vf", "scale='min(1280,iw)':-2", str(dest)],
                              creationflags=NO_WINDOW, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise FramesError(f"ffmpeg took too long to save the frame at {format_timestamp(t)}.")
    if proc.returncode != 0 or not dest.is_file():
        raise FramesError(f"ffmpeg couldn't save the frame at {format_timestamp(t)}: {proc.stderr.strip()[-200:]}")


def extract_frames(video: Path, out_dir: Path, max_frames: int = 30, min_gap: float = 8.0,
                   scene: float = 0.15, interval: float = 30.0, max_gap: float = 60.0) -> dict:
    if not video.is_file():
        raise FramesError(f"File not found: {video}")
    if video.suffix.lower() not in VIDEO_EXTS:
        raise FramesError(f"Not a supported video file: {video.name}")
    if max_frames < 1:
        raise FramesError("--max must be at least 1.")
    duration = probe_duration(video)
    cands = scene_candidates(video, scene, interval)
    chosen = select_frames(cands, max_frames, min_gap, max_gap)
    all_times = [t for t, _ in cands]
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for t in chosen:
        at = settled_time(t, all_times, duration)
        name = f"frame-{file_timestamp(t)}.png"
        save_frame(video, at, out_dir / name)
        frames.append({"file": name, "time": round(t, 2), "timestamp": format_timestamp(t)})
    (out_dir / "frames.json").write_text(json.dumps({"video": video.name, "duration": duration,
                                                     "frames": frames}, indent=2), encoding="utf-8")
    return {"frames_dir": str(out_dir), "frames": len(frames), "candidates": len(cands),
            "duration": format_timestamp(duration)}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="extract_frames", description="Save a video's key frames.")
    p.add_argument("video")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--max", type=int, default=30, help="Most frames to keep (default 30)")
    p.add_argument("--min-gap", type=float, default=8.0, help="Seconds between kept frames (default 8)")
    p.add_argument("--scene", type=float, default=0.15, help="Scene-change threshold 0-1; lower finds more (default 0.15)")
    p.add_argument("--interval", type=float, default=30.0, help="Also take a frame at least this often, seconds; 0 = off (default 30)")
    p.add_argument("--max-gap", type=float, default=60.0,
                   help="Keep a frame after this many seconds without one, unless the picture is unchanged; 0 = off (default 60)")
    args = p.parse_args(argv)
    try:
        result = extract_frames(Path(args.video), Path(args.out_dir), args.max, args.min_gap, args.scene,
                                args.interval, args.max_gap)
    except FramesError as e:
        print(json.dumps({"error": str(e)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
