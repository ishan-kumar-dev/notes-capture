"""Vault operations for the Notes Capture prototype.

Deterministic file work the /capture, /new-vault and /undo-capture skills rely on:
listing and resolving vaults, creating a vault, preparing the standard layout,
backing up notes before a change, undoing the last change, logging, and building
a small index used for routing. Standard library only.

Usage: python scripts/vault_ops.py (or python -m notes_capture.vault.ops) <command> [args]   (run with --help for details)
Every command prints JSON to stdout. Errors print {"error": "..."} and exit 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import msvcrt
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the project folder, or the installed app's own files
INSTALLED = bool(getattr(sys, "frozen", False))
# Not under AppData: apps like Claude see a private copy of new files there, so /capture and the app would drift apart.
HOME_DATA = Path.home() / ".notes-capture"
MOVED_MARKER = "moved-from.json"
INSTANCE = os.environ.get("NOTES_CAPTURE_INSTANCE", "NotesCapture")  # another name lets a test copy run beside the app
LAYOUT_DIRS = ("Inbox", "Attachments", "_system", ".capture-backups")
INDEX_SKIP_DIRS = {".obsidian", ".capture-backups", "Attachments", "Inbox", "_system", ".trash"}
INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
LOG_HEADER = "# Capture log\n\nEvery change made by Notes Capture, newest last.\n\n"


class OpsError(Exception):
    """A user-facing error; printed as JSON."""


# ---------- paths and JSON helpers ----------

def uses_old_data() -> bool:
    """True while the data is still in the project folder (settings.json and state/)."""
    if INSTALLED or os.environ.get("NOTES_CAPTURE_DATA") or not (ROOT / "settings.json").is_file():
        return False
    if not HOME_DATA.exists():
        return True
    if not (HOME_DATA / MOVED_MARKER).is_file():  # using it would lose the hidden vaults and the undo history
        raise OpsError(f"There are two sets of data: {ROOT / 'settings.json'} and {HOME_DATA}. Rename the second folder, "
                       "then start Notes Capture from the project folder to move the first one over.")
    return False


def data_file(name: str) -> Path:
    if uses_old_data():
        return ROOT / name if name == "settings.json" else ROOT / "state" / name
    return Path(os.environ.get("NOTES_CAPTURE_DATA") or HOME_DATA) / name


def settings_path() -> Path:
    return Path(os.environ.get("NOTES_CAPTURE_SETTINGS") or data_file("settings.json"))


def state_path() -> Path:
    return Path(os.environ.get("NOTES_CAPTURE_STATE") or data_file("undo-stack.json"))


def obsidian_json_path() -> Path:
    override = os.environ.get("NOTES_CAPTURE_OBSIDIAN_JSON")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise OpsError("APPDATA is not set; cannot find Obsidian's vault list.")
    return Path(appdata) / "obsidian" / "obsidian.json"


def load_json(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


_guard, _held = threading.RLock(), []


@contextmanager
def exclusive():
    """Only one thread or program at a time changes settings.json or the undo stack. Can be nested."""
    with _guard:
        if _held:
            yield
            return
        path = state_path().parent / "ops.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a+b") as f:
            for attempt in range(200):
                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            else:
                raise OpsError("Another Notes Capture program is busy. Try again in a moment.")
            _held.append(True)
            try:
                yield
            finally:
                _held.pop()
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def update_settings(change) -> dict:
    """Load, change(settings) and save as one step, so two programs can't overwrite each other."""
    with exclusive():
        settings = load_settings()
        change(settings)
        save_json(settings_path(), settings)
        return settings


def file_hash(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_settings() -> dict:
    return load_json(settings_path(), {})


def now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


# ---------- vault registry ----------

def hidden_names() -> set[str]:
    return {name.lower() for name in load_settings().get("hidden_vaults", [])}


def refuse_hidden(vault: Path, target: Path) -> None:
    """A vault's folder can contain a hidden vault. That part is off limits too."""
    if hidden_names() & {part.lower() for part in target.relative_to(vault).parts}:
        raise OpsError(f"That is inside a hidden vault: {target.relative_to(vault)}")


def known_vaults() -> list[dict]:
    """Vaults from Obsidian's list plus vaults created here, minus hidden ones."""
    settings = load_settings()
    hidden = hidden_names()
    paths: list[Path] = [Path(v["path"]) for v in load_json(obsidian_json_path(), {}).get("vaults", {}).values()]
    seen = {str(p).lower() for p in paths}
    for extra in settings.get("extra_vaults", []):
        if str(Path(extra)).lower() not in seen:
            paths.append(Path(extra))
            seen.add(str(Path(extra)).lower())

    vaults = []
    for path in paths:
        if hidden & {part.lower() for part in path.parts}:
            continue
        vaults.append({
            "name": path.name,
            "path": str(path),
            "exists": path.is_dir(),
            "default": path.name == settings.get("default_vault"),
            "last_used": path.name == settings.get("last_used_vault"),
        })
    return vaults


def resolve_vault(name: str) -> Path:
    hidden = {n.lower() for n in load_settings().get("hidden_vaults", [])}
    if name.lower() in hidden:
        raise OpsError(f"Vault '{name}' is hidden from Notes Capture and can't be used.")
    matches = [v for v in known_vaults() if v["name"].lower() == name.lower()]
    if not matches:
        raise OpsError(f"No vault named '{name}'. Known: {', '.join(v['name'] for v in known_vaults()) or 'none'}.")
    if len(matches) > 1:
        raise OpsError(f"More than one vault is named '{name}'; rename one in Obsidian.")
    if not matches[0]["exists"]:
        raise OpsError(f"Vault '{name}' is listed but its folder is missing: {matches[0]['path']}")
    return Path(matches[0]["path"])


def note_path(vault: Path, rel: str) -> Path:
    """Resolve a note path inside the vault; refuse anything that escapes it."""
    if not rel.lower().endswith(".md"):
        raise OpsError(f"Note path must end in .md: {rel}")
    vault_resolved = vault.resolve()
    target = (vault_resolved / rel).resolve()
    if not target.is_relative_to(vault_resolved) or target == vault_resolved:
        raise OpsError(f"Note path is outside the vault: {rel}")
    refuse_hidden(vault_resolved, target)
    return target


def validate_vault_name(name: str) -> None:
    if not name or name != name.strip() or name.endswith("."):
        raise OpsError("Vault name can't be empty or start/end with spaces or a dot.")
    if INVALID_NAME_CHARS.search(name):
        raise OpsError('Vault name can\'t contain any of < > : " / \\ | ? *')
    if name.split(".")[0].upper() in RESERVED_NAMES:
        raise OpsError(f"'{name}' is a reserved name on Windows.")


# ---------- layout, log ----------

def init_layout(vault: Path) -> list[str]:
    created = []
    for d in LAYOUT_DIRS:
        p = vault / d
        if not p.exists():
            p.mkdir(parents=True)
            created.append(d + "/")
    log = vault / "_system" / "capture-log.md"
    if not log.exists():
        log.write_text(LOG_HEADER, encoding="utf-8")
        created.append("_system/capture-log.md")
    return created


def append_log(vault: Path, message: str) -> None:
    init_layout(vault)
    one_line = " ".join(message.split())  # no newlines: one entry per line, nothing injected
    line = f"- {datetime.now().strftime('%Y-%m-%d %H:%M')} | {one_line}\n"
    with open(vault / "_system" / "capture-log.md", "a", encoding="utf-8") as f:
        f.write(line)


def obsidian_uri(path: Path) -> str:
    return "obsidian://open?path=" + urllib.parse.quote(str(path), safe="")


# ---------- commands ----------

def cmd_list(_args) -> dict:
    return {"vaults": known_vaults()}


def cmd_resolve(args) -> dict:
    return {"name": args.vault, "path": str(resolve_vault(args.vault))}


def cmd_init(args) -> dict:
    vault = resolve_vault(args.vault)
    return {"vault": str(vault), "created": init_layout(vault)}


def cmd_create(args) -> dict:
    validate_vault_name(args.name)
    settings = load_settings()
    if args.name.lower() in {n.lower() for n in settings.get("hidden_vaults", [])}:
        raise OpsError(f"'{args.name}' is the name of a hidden vault. Choose another name.")
    chosen = args.parent or settings.get("new_vault_parent")
    if not chosen:  # Path("") would mean the current folder
        raise OpsError("Choose a folder to create the vault in.")
    parent = Path(chosen)
    if not parent.is_dir():
        raise OpsError(f"Parent folder doesn't exist: {parent}")
    if any(v["name"].lower() == args.name.lower() for v in known_vaults()):
        raise OpsError(f"A vault named '{args.name}' already exists.")
    target = parent / args.name
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise OpsError(f"Folder already exists and isn't empty: {target}")
    target.mkdir(parents=True, exist_ok=True)
    (target / ".obsidian").mkdir(exist_ok=True)
    created = init_layout(target)

    def register(settings):
        extras = settings.setdefault("extra_vaults", [])
        if str(target) not in extras:
            extras.append(str(target))
        if args.make_default:
            settings.update(default_vault=args.name, use_default_vault=True)
    update_settings(register)
    append_log(target, "Vault created by Notes Capture")

    uri = obsidian_uri(target)
    opened = False
    if args.open:
        os.startfile(uri)  # type: ignore[attr-defined]  # Windows only
        opened = True
    return {"name": args.name, "path": str(target), "created": created, "obsidian_uri": uri, "opened": opened}


def cmd_set_last(args) -> dict:
    resolve_vault(args.vault)
    update_settings(lambda s: s.update(last_used_vault=args.vault))
    return {"last_used_vault": args.vault}


def set_default(name: str) -> None:
    """New captures start in this vault from now on, whichever vault was used last."""
    resolve_vault(name)
    update_settings(lambda s: s.update(default_vault=name, use_default_vault=True))


def _push_undo(entry: dict, job: str | None = None) -> None:
    """Entries with the same job id belong to one filing and are undone together."""
    with exclusive():
        stack = load_json(state_path(), [])
        stack.append(entry | ({"job": job} if job else {}))
        save_json(state_path(), stack)


def cmd_backup(args) -> dict:
    vault = resolve_vault(args.vault)
    note = note_path(vault, args.note)
    if not note.is_file():
        raise OpsError(f"Note doesn't exist (use record-new for new notes): {args.note}")
    init_layout(vault)
    rel = note.relative_to(vault.resolve()).as_posix()
    backup = vault / ".capture-backups" / f"{now_stamp()}__{rel.replace('/', '__')}"
    shutil.copy2(note, backup)
    _push_undo({"action": "modified", "vault": str(vault), "note": rel, "backup": str(backup),
                "time": datetime.now().isoformat(timespec="seconds")}, getattr(args, "job", None))
    return {"backup": str(backup), "note": rel}


def cmd_record_new(args) -> dict:
    vault = resolve_vault(args.vault)
    note = note_path(vault, args.note)
    if not note.is_file():
        raise OpsError(f"Note doesn't exist yet; write it before recording: {args.note}")
    rel = note.relative_to(vault.resolve()).as_posix()
    _push_undo({"action": "created", "vault": str(vault), "note": rel, "backup": None,
                "time": datetime.now().isoformat(timespec="seconds")}, getattr(args, "job", None))
    return {"recorded": rel}


def _vault_for_entry(entry: dict) -> Path:
    """The undo stack is a plain file; only act on folders that are usable vaults right now."""
    try:
        wanted = Path(entry["vault"]).resolve()
    except (KeyError, TypeError, OSError):
        raise OpsError("Undo entry is damaged (no vault).")
    for v in known_vaults():  # hidden vaults are already excluded
        if v["exists"] and Path(v["path"]).resolve() == wanted:
            return Path(v["path"])
    raise OpsError(f"Undo entry points to a folder that isn't a usable vault: {entry.get('vault')}")


def _backup_for_entry(vault: Path, entry: dict) -> Path:
    backups_dir = (vault / ".capture-backups").resolve()
    try:
        backup = Path(entry["backup"]).resolve()
    except (KeyError, TypeError, OSError):
        raise OpsError("Undo entry is damaged (no backup).")
    if backup.parent != backups_dir:
        raise OpsError(f"Backup isn't in the vault's .capture-backups folder: {entry['backup']}")
    if not backup.is_file():
        raise OpsError(f"Backup file is missing: {backup}")
    return backup


@exclusive()
def cmd_undo(_args) -> dict:
    stack = load_json(state_path(), [])
    if not stack:
        raise OpsError("Nothing to undo.")
    entry = stack[-1]
    vault = _vault_for_entry(entry)
    note = note_path(vault, entry["note"])
    backup = _backup_for_entry(vault, entry) if entry.get("action") == "modified" else None
    safe_dir = vault / ".capture-backups" / "undone"
    safe_dir.mkdir(parents=True, exist_ok=True)

    if entry["action"] == "modified":
        if note.is_file():  # keep the current version too, in case the undo was a mistake
            shutil.copy2(note, safe_dir / f"{now_stamp()}__{entry['note'].replace('/', '__')}")
        shutil.copy2(backup, note)
        result = f"Restored {entry['note']} to its version from {entry['time']}"
    elif entry["action"] == "created":
        if note.is_file():
            shutil.move(str(note), str(safe_dir / f"{now_stamp()}__{entry['note'].replace('/', '__')}"))
        result = f"Removed new note {entry['note']} (kept a copy in .capture-backups/undone)"
    else:
        raise OpsError(f"Unknown undo action: {entry['action']}")

    stack.pop()
    save_json(state_path(), stack)
    append_log(vault, "Undo: " + result)
    return {"undone": entry, "result": result, "remaining": len(stack)}


def cmd_settings(_args) -> dict:
    return {"file": str(settings_path()), "settings": load_settings()}


def cmd_last_undo(_args) -> dict:
    stack = load_json(state_path(), [])
    return {"entry": stack[-1] if stack else None, "count": len(stack)}


def cmd_move_data(_args) -> dict:
    from notes_capture.config import migrate
    if migrate.app_running():
        raise OpsError("Notes Capture is running. Quit it from its tray icon first.")
    return migrate.move_data()


def cmd_log(args) -> dict:
    vault = resolve_vault(args.vault)
    append_log(vault, args.message)
    return {"logged": args.message}


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_LINK_BREAKERS = re.compile(r"[\[\]#^|`]")  # not allowed in Obsidian link targets


def safe_title(title: str, max_len: int = 120) -> str:
    """A file-name-safe note title derived from untrusted text."""
    name = INVALID_NAME_CHARS.sub(" ", _LINK_BREAKERS.sub(" ", _CONTROL.sub(" ", title)))
    name = " ".join(name.split())[:max_len].strip(" .")
    if not name:
        return "Untitled"
    if name.split(".")[0].upper() in RESERVED_NAMES:
        name = name + " note"
    return name


def safe_slug(title: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:max_len].strip("-")
    return slug or "untitled"


def contained_path(vault: Path, rel: str, inside: str | None = None) -> Path:
    """Resolve rel inside the vault (optionally inside one top-level folder); refuse escapes."""
    base = vault.resolve()
    if inside:
        base = (base / inside).resolve()
    target = (vault.resolve() / rel).resolve()
    if not target.is_relative_to(base) or target == base:
        where = f"the vault's {inside}/ folder" if inside else "the vault"
        raise OpsError(f"Path is outside {where}: {rel}")
    refuse_hidden(vault.resolve(), target)
    return target


def cmd_safe_name(args) -> dict:
    return {"title": safe_title(args.title), "slug": safe_slug(args.title)}


def cmd_check_path(args) -> dict:
    vault = resolve_vault(args.vault)
    return {"path": str(contained_path(vault, args.rel))}


def cmd_discard(args) -> dict:
    """Move a staged draft (and its attachments folder) aside; nothing is deleted.

    With `missing_ok` (used by the app), parts the user already moved or deleted are skipped.
    """
    vault = resolve_vault(args.vault)
    missing_ok = getattr(args, "missing_ok", False)
    draft = contained_path(vault, args.draft, inside="Inbox") if args.draft or not missing_ok else None
    targets = []
    if draft and draft.suffix.lower() == ".md" and draft.is_file():
        targets.append(draft)
    elif not missing_ok:
        raise OpsError(f"No draft note at {args.draft}")
    if args.attachments and not (missing_ok and not contained_path(vault, args.attachments, inside="Attachments").exists()):
        folder = contained_path(vault, args.attachments, inside="Attachments")
        if folder.parent != (vault / "Attachments").resolve() or not folder.is_dir():
            raise OpsError(f"Not a capture's attachments folder: {args.attachments}")
        targets.append(folder)
    safe_dir = vault / ".capture-backups" / "undone"
    safe_dir.mkdir(parents=True, exist_ok=True)
    moved = []
    for t in targets:
        dest = safe_dir / f"{now_stamp()}__discarded__{t.name}"
        shutil.move(str(t), str(dest))
        moved.append(str(dest))
    append_log(vault, f"Discarded draft {draft.name if draft else args.attachments}")
    return {"moved_to": moved}


_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
_INLINE_TAG = re.compile(r"(?<![\w#/])#([A-Za-z][\w/-]*)")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_LINK = re.compile(r"\[\[([^\]|#]+)")
_CODE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`", re.DOTALL)


def parse_note(text: str) -> dict:
    tags: list[str] = []
    body = text
    m = _FRONTMATTER.match(text)
    if m:
        body = text[m.end():]
        fm = m.group(1).splitlines()
        for i, line in enumerate(fm):
            if line.strip().startswith("tags:"):
                value = line.split(":", 1)[1].strip()
                if value.startswith("["):
                    tags += [t.strip().strip("'\"") for t in value.strip("[]").split(",") if t.strip()]
                elif value:
                    tags.append(value.strip("'\""))
                else:
                    for nxt in fm[i + 1:]:
                        if not nxt.strip().startswith("- "):
                            break
                        tags.append(nxt.strip()[2:].strip().strip("'\""))
    prose = _CODE.sub("", body)  # Obsidian ignores tags, links and headings inside code
    tags += _INLINE_TAG.findall(prose)
    first_line = next((ln.strip() for ln in prose.splitlines() if ln.strip() and not ln.lstrip().startswith("#")), "")
    return {
        "tags": sorted({t.lower() for t in tags if t}),
        "headings": [h[1] for h in _HEADING.findall(prose)],
        "links": sorted({link.strip() for link in _LINK.findall(prose)}),
        "first_line": first_line[:200],
    }


def cmd_index(args) -> dict:
    vault = resolve_vault(args.vault)
    notes, hidden = [], hidden_names()
    for path in sorted(vault.rglob("*.md")):
        rel = path.relative_to(vault)
        if rel.parts[0] in INDEX_SKIP_DIRS or hidden & {part.lower() for part in rel.parts}:
            continue
        info = parse_note(path.read_text(encoding="utf-8", errors="replace"))
        notes.append({"path": rel.as_posix(), "title": path.stem, **info})
    return {"vault": str(vault), "count": len(notes), "notes": notes}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vault_ops", description="Vault operations for Notes Capture.")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List usable vaults (hidden ones excluded)").set_defaults(func=cmd_list)
    for name, func, help_ in (("resolve", cmd_resolve, "Print a vault's folder"),
                              ("init", cmd_init, "Create Inbox, Attachments, log and backup folders"),
                              ("set-last", cmd_set_last, "Remember the vault as last used"),
                              ("index", cmd_index, "Titles, headings, tags and links of every note")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("vault")
        s.set_defaults(func=func)
    s = sub.add_parser("create", help="Create a new vault")
    s.add_argument("name")
    s.add_argument("--parent", help="Folder to create it in (default: settings new_vault_parent)")
    s.add_argument("--open", action="store_true", help="Open it in Obsidian afterwards")
    s.add_argument("--make-default", action="store_true", help="Use it as the default vault")
    s.set_defaults(func=cmd_create)
    for name, func, help_ in (("backup", cmd_backup, "Back up a note before changing it"),
                              ("record-new", cmd_record_new, "Record a newly created note for undo")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("vault")
        s.add_argument("note", help="Path inside the vault, e.g. AI/Agents.md")
        s.set_defaults(func=func)
    sub.add_parser("undo", help="Undo the last filed change").set_defaults(func=cmd_undo)
    sub.add_parser("settings", help="Print the settings and where they are").set_defaults(func=cmd_settings)
    sub.add_parser("last-undo", help="Print the change that undo would take back").set_defaults(func=cmd_last_undo)
    sub.add_parser("move-data", help="Move the data out of the project folder").set_defaults(func=cmd_move_data)
    s = sub.add_parser("log", help="Append a line to the vault's capture log")
    s.add_argument("vault")
    s.add_argument("message")
    s.set_defaults(func=cmd_log)
    s = sub.add_parser("safe-name", help="File-safe title and slug from untrusted text")
    s.add_argument("title")
    s.set_defaults(func=cmd_safe_name)
    s = sub.add_parser("check-path", help="Check a path stays inside the vault before writing it")
    s.add_argument("vault")
    s.add_argument("rel")
    s.set_defaults(func=cmd_check_path)
    s = sub.add_parser("discard", help="Move an Inbox draft and its attachments aside")
    s.add_argument("vault")
    s.add_argument("draft", help="e.g. Inbox/2026-12-16 Title.md")
    s.add_argument("--attachments", help="e.g. Attachments/2026-12-16-title")
    s.set_defaults(func=cmd_discard)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except OpsError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
