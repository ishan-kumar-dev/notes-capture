"""The only component that writes to a vault: staging drafts, routing candidates, link checks and filing.

Every vault change goes through notes_capture.vault.ops (backup, record-new, log, discard, path checks),
and existing note text is never edited: updates are appended as a dated section.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

from notes_capture.vault import ops, render

_WORD = re.compile(r"[a-z0-9]{3,}")
_LINK = re.compile(r"(!?)\[\[([^\]|#]+)(#[^\]|]*)?(\|[^\]]*)?\]\]")
STOP = {"the", "and", "for", "with", "that", "this", "from", "are", "was", "you", "your", "how", "what",
        "why", "into", "not", "but", "can", "its", "use", "using", "notes", "note"}


# ---------- staging (Inbox drafts need no approval) ----------

def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(2, 1000):
        candidate = path.with_name(f"{path.stem} {n}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise ops.OpsError(f"Too many files named like {path.name}")


def attachments_dir(vault: Path, title: str, day: datetime) -> Path:
    base = vault / "Attachments" / f"{day.strftime('%Y-%m-%d')}-{ops.safe_slug(title)}"
    folder = base
    n = 2
    while folder.exists():
        folder = base.with_name(f"{base.name}-{n}")
        n += 1
    return folder


def reserve_attachments(vault_name: str, title: str, day: datetime) -> str:
    """Create an empty attachments folder for one job. Returns its vault-relative path."""
    vault = ops.resolve_vault(vault_name)
    ops.init_layout(vault)
    folder = attachments_dir(vault, title, day)
    folder.mkdir(parents=True)
    return folder.relative_to(vault).as_posix()


def stage(vault_name: str, rel_folder: str, source: dict) -> dict:
    """Fill the reserved folder (source.md, screenshots, frames); safe to repeat. Returns vault-relative paths."""
    vault = ops.resolve_vault(vault_name)
    folder = ops.contained_path(vault, rel_folder, inside="Attachments")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "source.md").write_text(source.get("text", ""), encoding="utf-8")
    screenshots, frames = [], {}
    for i, image in enumerate(source.get("images", []), 1):
        image = Path(image)
        name = f"screenshot-{i}{image.suffix.lower()}"
        shutil.copy2(image, folder / name)
        screenshots.append(f"{rel_folder}/{name}")
    for name, path in source.get("frames", {}).items():
        shutil.copy2(path, folder / Path(name).name)
        frames[name] = f"{rel_folder}/{Path(name).name}"
    return {"attachments": rel_folder, "source_md": f"{rel_folder}/source.md",
            "screenshots": screenshots, "frames": frames}


def write_draft(vault_name: str, title: str, text: str, day: datetime) -> str:
    vault = ops.resolve_vault(vault_name)
    rel = f"Inbox/{day.strftime('%Y-%m-%d')} {ops.safe_title(title, 100)}.md"
    first = ops.contained_path(vault, rel, inside="Inbox")
    # A draft embeds its job's own attachments folder, so an identical one was left by this job before a crash.
    for old in first.parent.glob("*.md"):
        if old.stem.startswith(first.stem) and old.read_bytes() == text.encode("utf-8"):
            return old.relative_to(vault.resolve()).as_posix()
    path = _unique(first)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.rename(tmp, path)  # complete or not there at all; on Windows this never replaces an existing file
    return path.relative_to(vault.resolve()).as_posix()


def restore_draft(vault_name: str, rel: str, copy: str | None) -> str | None:
    """Move a set-aside draft back into the Inbox. None if the copy is gone."""
    vault = ops.resolve_vault(vault_name)
    source = Path(copy).resolve() if copy else None
    if not source or source.parent != (vault / ".capture-backups" / "undone").resolve() or not source.is_file():
        return None
    target = _unique(ops.contained_path(vault, rel, inside="Inbox"))
    shutil.move(str(source), str(target))
    return target.relative_to(vault.resolve()).as_posix()


# ---------- routing candidates and link checks ----------

def vault_index(vault_name: str) -> list[dict]:
    return ops.cmd_index(NS(vault=vault_name))["notes"]


def _words(*texts) -> set[str]:
    return {w for t in texts for w in _WORD.findall(str(t).lower())} - STOP


def candidates(index: list[dict], summary: dict, limit: int = 15) -> list[dict]:
    """The notes most likely to be related, by title, heading, tag and first-line overlap."""
    draft_words = _words(summary["title"], summary["tldr"], *(s["heading"] for s in summary["sections"]),
                         *summary["tags"], *summary["links"])
    draft_tags = {render.clean_tag(t) for t in summary["tags"]}
    scored = []
    for note in index:
        score = (3 * len(draft_words & _words(note["title"]))
                 + 2 * len(draft_words & _words(*note["headings"]))
                 + 3 * len(draft_tags & set(note["tags"]))
                 + len(draft_words & _words(note["first_line"])))
        scored.append((score, note["path"], note))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [{"path": n["path"], "title": n["title"], "headings": n["headings"][:12], "tags": n["tags"],
             "first_line": n["first_line"], "match": s} for s, _, n in scored[:limit]]


def split_links(wanted: list[str], index: list[dict], exclude: str = "") -> tuple[list[str], list[str]]:
    """(links to notes that exist, using their exact titles; titles that would need a stub)."""
    by_title = {n["title"].lower(): n["title"] for n in index}
    existing, missing = [], []
    for raw in wanted:
        title = ops.safe_title(str(raw))
        key = title.lower()
        if key == exclude.lower() or title == "Untitled":
            continue
        if key in by_title:
            if by_title[key] not in existing:
                existing.append(by_title[key])
        elif title not in missing:
            missing.append(title)
    return existing, missing


def strip_dangling(text: str, vault: Path, titles: set[str]) -> tuple[str, list[str]]:
    """Unwrap any [[link]] whose note doesn't exist and drop embeds of missing files."""
    removed = []

    def fix(m: re.Match) -> str:
        bang, target = m.group(1), m.group(2).strip()
        exists = target.lower() in titles or (vault / target).is_file() or (vault / f"{target}.md").is_file()
        if exists:
            return m.group(0)
        removed.append(target)
        return "" if bang else (m.group(4) or "|" + target)[1:]

    return _LINK.sub(fix, text), removed


# ---------- filing (only after the user approved the exact change) ----------

def _check_target(vault: Path, rel: str) -> Path:
    top = rel.split("/")[0]
    if top.lower() in {d.lower() for d in ops.INDEX_SKIP_DIRS}:
        raise ops.OpsError(f"Notes can't be filed into {top}/")
    return ops.note_path(vault, rel)


def _create(vault_name: str, target: Path, rel: str, body: str, job_id: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "x", encoding="utf-8", newline="\n") as f:
        ops.cmd_record_new(NS(vault=vault_name, note=rel, job=job_id))  # first, so a failed write can be undone
        f.write(body)


def stub_text(title: str, parent_title: str, day: datetime) -> str:
    title, parent_title = render.clean(title), render.clean(parent_title)
    return (f"---\ntitle: {render.json.dumps(title, ensure_ascii=False)}\ncaptured_at: {day.strftime('%Y-%m-%dT%H:%M')}\n"
            f"tags: [stub]\nstatus: stub\n---\n# {title}\n\nStub created by Notes Capture from [[{parent_title}]]. "
            f"Add notes here.\n")


def file_new(vault_name: str, rel: str, text: str, stubs: dict[str, str], job_id: str) -> list[str]:
    """Create a new note (and any stub notes). Refuses to overwrite."""
    vault = ops.resolve_vault(vault_name)
    targets = {rel: text, **stubs}
    for path in targets:
        if _check_target(vault, path).exists():
            raise ops.OpsError(f"A note already exists at {path}; choose append or another title.")
    for path, body in targets.items():
        _create(vault_name, ops.note_path(vault, path), path, body, job_id)
    return list(targets)


def file_append(vault_name: str, rel: str, section: str, stubs: dict[str, str], job_id: str,
                expected_hash: str | None = None) -> str:
    """Back up the note, then append the dated section; existing bytes stay exactly as they were."""
    vault = ops.resolve_vault(vault_name)
    target = _check_target(vault, rel)
    if not target.is_file():
        raise ops.OpsError(f"No note at {rel} to append to.")
    for path in stubs:
        if _check_target(vault, path).exists():
            raise ops.OpsError(f"A note already exists at {path}.")
    before = target.read_bytes()
    if expected_hash and hashlib.sha256(before).hexdigest() != expected_hash:
        raise ops.OpsError(f"{rel} changed after the preview. Look at the new preview, then file it.")
    backup = ops.cmd_backup(NS(vault=vault_name, note=rel, job=job_id))["backup"]
    sep = b"" if before.endswith(b"\n\n") else (b"\n" if before.endswith(b"\n") else b"\n\n")
    with open(target, "ab") as f:
        f.write(sep + section.encode("utf-8"))
    if not target.read_bytes().startswith(before):  # paranoia: the original text must be untouched
        shutil.copy2(backup, target)
        raise ops.OpsError(f"Append to {rel} changed existing text; restored the backup.")
    for path, body in stubs.items():
        _create(vault_name, ops.note_path(vault, path), path, body, job_id)
    return backup


def undo_entries(job_id: str | None = None) -> list[dict]:
    """The undo stack, oldest first; with `job_id`, only that filing's entries."""
    stack = ops.load_json(ops.state_path(), [])
    return [e for e in stack if not job_id or e.get("job") == job_id]


@ops.exclusive()
def undo_last(expected_job: str | None = None) -> list[dict]:
    """Undo the last filing: every undo entry with the same job id (or just the last entry if untagged)."""
    stack = undo_entries()
    if not stack:
        raise ops.OpsError("Nothing to undo.")
    job = stack[-1].get("job")
    if expected_job and job != expected_job:
        raise ops.OpsError("Something else was filed after this. Only the latest filing can be undone.")
    results = []
    while True:
        results.append(ops.cmd_undo(NS()))
        stack = undo_entries()
        if not job or not stack or stack[-1].get("job") != job:
            return results
