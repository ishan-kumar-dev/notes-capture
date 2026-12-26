"""Shared helpers for video transcripts: timestamps, caption parsing, grouping, Markdown."""

from __future__ import annotations

import re
from typing import Callable

GROUP_MAX_SECONDS = 30
GROUP_MIN_SECONDS = 8

_SRT_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})")
_TAGS = re.compile(r"<[^>]+>|\{\\[^}]*\}")
LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$")


def check_language(code: str) -> str:
    if not LANGUAGE.match(code):
        raise ValueError(f"Not a language code: {code!r} (use something like en, hi or en-GB)")
    return code


def inert(text: str) -> str:
    """Make untrusted caption/title text safe to show in Obsidian: no inline code
    (Dataview `$= ...`), no HTML or Templater `<% %>` tags, no wiki links or embeds."""
    text = " ".join(str(text).split())
    return (text.replace("`", "'").replace("<", "&lt;").replace(">", "&gt;")
                .replace("[[", "[ [").replace("]]", "] ]").replace("![", "! ["))


def format_timestamp(seconds: float) -> str:
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def file_timestamp(seconds: float) -> str:
    """Timestamp usable in a file name: 08m12s or 1h02m05s."""
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m:02d}m{s:02d}s"


def _to_seconds(match: re.Match) -> float:
    h, m, s, ms = match.groups()
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_srt_vtt(text: str) -> list[dict]:
    """SRT or WebVTT text to [{start, text}], tags removed, rolling duplicates dropped."""
    out: list[dict] = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("﻿", ""))
    for block in blocks:
        rows = [r for r in block.splitlines() if r.strip()]
        idx = next((i for i, r in enumerate(rows) if "-->" in r), None)
        if idx is None:
            continue
        m = _SRT_TIME.search(rows[idx].split("-->")[0])
        if not m:
            continue
        body = " ".join(_TAGS.sub("", r) for r in rows[idx + 1:])
        body = " ".join(body.split())
        if not body:
            continue
        if out and body == out[-1]["text"]:
            continue
        if out and body.startswith(out[-1]["text"]) and _to_seconds(m) - out[-1]["start"] < 5:
            out[-1]["text"] = body  # rolling caption grew; keep the fuller line
            continue
        out.append({"start": _to_seconds(m), "text": body})
    return out


def group_lines(lines: list[dict], breaks: list[float] = ()) -> list[dict]:
    """Merge caption fragments into readable lines of about 8-30 seconds.
    Never merges across a chapter start in `breaks`."""
    groups: list[dict] = []
    for line in lines:
        cur = groups[-1] if groups else None
        crosses_break = cur is not None and any(cur["start"] < b <= line["start"] for b in breaks)
        span = line["start"] - cur["start"] if cur else 0
        sentence_done = cur is not None and cur["text"].endswith((".", "?", "!"))
        if cur is None or crosses_break or span >= GROUP_MAX_SECONDS or (sentence_done and span >= GROUP_MIN_SECONDS):
            groups.append({"start": line["start"], "text": line["text"]})
        else:
            cur["text"] += " " + line["text"]
    return groups


def render_transcript(title: str, meta: list[str], groups: list[dict], chapters: list[dict],
                      link: Callable[[float], str] | None = None, empty_note: str = "") -> str:
    """Markdown transcript: details, chapter list, then one paragraph per line under chapter headings.
    `link(seconds)` turns timestamps into links (YouTube); None leaves plain [mm:ss]."""

    def stamp(seconds: float) -> str:
        t = format_timestamp(seconds)
        return f"[{t}]({link(seconds)})" if link else f"[{t}]"

    lines = [f"# Transcript: {inert(title)}", ""] + [f"- {inert(m)}" for m in meta] + [""]
    if chapters:
        lines.append("## Chapters")
        lines += [f"- {stamp(c['start_time'])} {inert(c['title'])}" for c in chapters]
        lines.append("")
    if not groups:
        return "\n".join(lines) + "\n" + (empty_note or "No transcript available.") + "\n"
    blocks: list[str] = []
    starts = [c["start_time"] for c in chapters]
    shown: set[int] = set()
    for g in groups:
        for i, start in enumerate(starts):
            in_chapter = start <= g["start"] and (i + 1 == len(starts) or g["start"] < starts[i + 1])
            if in_chapter and i not in shown:
                blocks.append(f"## {inert(chapters[i]['title'])}")
                shown.add(i)
        blocks.append(f"{stamp(g['start'])} {inert(g['text'])}")
    return "\n".join(lines) + "\n" + "\n\n".join(blocks) + "\n"
