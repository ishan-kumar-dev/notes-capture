"""Turns a summary (JSON from Claude) into the Markdown note the app writes.

All text from Claude is treated as untrusted: it is flattened to one line, HTML/Templater tags and
wiki links are neutralised, and only links the linker has checked are added back.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime

_TIMESTAMP = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")
_LINK_TARGET = re.compile(r"\]\(\s*<?(?!https?:)([A-Za-z][A-Za-z0-9+.-]*:)", re.IGNORECASE)

SECTION_ORDER = {
    "detailed": ["sections", "definitions", "steps", "examples", "warnings", "takeaways",
                 "next_actions", "open_questions"],
    "study": ["sections", "definitions", "steps", "examples", "warnings", "review_questions",
              "flashcards", "open_questions"],
    "brief": ["brief_points", "next_actions"],
}
HEADINGS = {"definitions": {"study": "Concepts"}, "steps": {"study": "How it works"}}
DEFAULT_HEADINGS = {"definitions": "Definitions", "steps": "Steps", "examples": "Examples",
                    "warnings": "Warnings and gotchas", "takeaways": "Takeaways", "next_actions": "Next actions",
                    "open_questions": "Open questions", "review_questions": "Review questions",
                    "flashcards": "Flashcards"}


def clean(text: str) -> str:
    """One line of safe Markdown from untrusted text.

    Invisible format characters are dropped, backticks become quotes (no inline code, so no Dataview
    queries whatever their prefix), Markdown links may only point to http(s), and HTML/Templater tags,
    wiki links and embeds are neutralised.
    """
    text = "".join(ch for ch in str(text) if unicodedata.category(ch) != "Cf")
    text = " ".join(text.split()).replace("`", "'")
    text = _LINK_TARGET.sub(r"] (\1", text)
    return (text.replace("<", "&lt;").replace(">", "&gt;")
                .replace("[[", "[ [").replace("]]", "] ]").replace("![", "! ["))


def clean_tag(tag: str) -> str:
    return re.sub(r"[^a-z0-9/-]+", "-", str(tag).lower()).strip("-/")


def ref_md(ref: str, ctx: dict) -> str:
    """A point's source reference: a clickable moment for YouTube, [mm:ss] for video files, (ref) otherwise."""
    ref = " ".join(str(ref).split())
    if not ref:
        return ""
    m = _TIMESTAMP.match(ref)
    if m and ctx.get("capture_type") in ("youtube", "video"):
        seconds = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if ctx.get("video_url"):
            return f" [▶ {ref}]({ctx['video_url']}&t={seconds}s)"
        return f" [{ref}]"
    return f" ({clean(ref)})"


def _point(p: dict, ctx: dict) -> str:
    return f"- {clean(p['text'])}{ref_md(p.get('ref', ''), ctx)}"


def _diagram(d: dict, ctx: dict) -> list[str]:
    path = ctx.get("frames", {}).get(d["image"])
    if not path:  # only images that were actually staged can be embedded
        return []
    where = ref_md(d.get("ref", ""), ctx).strip()
    return [f"![[{path}]]", f"*Diagram{' at ' + where if where else ''}: {clean(d['caption'])}*", ""]


def _block(kind: str, s: dict, ctx: dict) -> list[str]:
    if kind == "definitions":
        return [f"- **{clean(d['term'])}**: {clean(d['definition'])}{ref_md(d.get('ref', ''), ctx)}"
                for d in s["definitions"]]
    if kind == "steps":
        return [f"{i}. {clean(p['text'])}{ref_md(p.get('ref', ''), ctx)}" for i, p in enumerate(s["steps"], 1)]
    if kind in ("examples", "warnings"):
        return [_point(p, ctx) for p in s[kind]]
    if kind in ("takeaways", "next_actions", "open_questions"):
        return [f"- {clean(t)}" for t in s[kind]]
    if kind == "review_questions":
        return [line for q in s["review_questions"]
                for line in (f"- {clean(q['question'])}", f"  - {clean(q['answer'])}")]
    if kind == "flashcards":
        return [f"{clean(c['front']).replace('::', ':')}::{clean(c['back'])}" for c in s["flashcards"]]
    raise ValueError(kind)


def render_body(s: dict, template: str, ctx: dict, related: list[str] = (), level: int = 2) -> str:
    """The note body. `level` is the heading level of top sections (3 inside an appended update)."""
    h = "#" * level
    out = ["> [!summary] TL;DR", f"> {clean(s['tldr'])}", ""]
    used_diagrams: set[str] = set()
    for kind in SECTION_ORDER.get(template, SECTION_ORDER["detailed"]):
        if kind == "sections":
            for sec in s["sections"]:
                out += [f"{h} {clean(sec['heading'])}", *(_point(p, ctx) for p in sec["points"]), ""]
                for d in s["diagrams"]:
                    if d["after_section"].strip().lower() == sec["heading"].strip().lower():
                        lines = _diagram(d, ctx)
                        if lines:
                            used_diagrams.add(d["image"])
                            out += lines
        elif kind == "brief_points":
            points = [p for sec in s["sections"] for p in sec["points"]][:5]
            out += [*(_point(p, ctx) for p in points), ""]
        elif s.get(kind):
            title = HEADINGS.get(kind, {}).get(template, DEFAULT_HEADINGS[kind])
            out += [f"{h} {title}", *_block(kind, s, ctx), ""]
    leftover = [line for d in s["diagrams"] if d["image"] not in used_diagrams for line in _diagram(d, ctx)]
    if leftover:
        out += [f"{h} Diagrams", "", *leftover]
    if related:
        out += [f"{h} Related", *(f"- [[{t}]]" for t in related), ""]
    out += [f"{h} Source", *ctx.get("source_lines", []), ""]
    return "\n".join(out).rstrip() + "\n"


def frontmatter(title: str, ctx: dict, tags: list[str], status: str, captured_at: datetime) -> str:
    tags = sorted({t for t in map(clean_tag, tags) if t})
    lines = ["---", f"title: {json.dumps(clean(title), ensure_ascii=False)}",
             f"source: {json.dumps(ctx.get('source', ''), ensure_ascii=False)}",
             f"capture_type: {ctx.get('capture_type', '')}",
             f"captured_at: {captured_at.strftime('%Y-%m-%dT%H:%M')}",
             f"tags: [{', '.join(tags)}]", f"status: {status}", "---", ""]
    return "\n".join(lines)


def render_note(s: dict, template: str, ctx: dict, tags: list[str], status: str, captured_at: datetime,
                related: list[str] = ()) -> str:
    return (frontmatter(s["title"], ctx, tags, status, captured_at)
            + f"# {clean(s['title'])}\n\n" + render_body(s, template, ctx, related))


def render_update(s: dict, template: str, ctx: dict, source_title: str, day: datetime,
                  related: list[str] = ()) -> str:
    """The dated section appended to an existing note."""
    header = f"## Update {day.strftime('%Y-%m-%d')} (from: {clean(source_title)})\n\n"
    return header + render_body(s, template, ctx, related, level=3)
