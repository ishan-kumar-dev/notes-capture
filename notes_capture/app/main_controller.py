"""What the main window does: Inbox, Review, Activity, Vaults, Templates, Settings and Setup. No windows here, so it can be tested.

The page only ever gets a token for a preview. The plan itself stays here, so what is filed is what was shown.
"""

from __future__ import annotations

import os
import threading
import uuid
import webbrowser
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Callable

from PIL import Image

from notes_capture import pipeline
from notes_capture.app import autostart, hotkeys, setup
from notes_capture.capture import region
from notes_capture.config import settings
from notes_capture.vault import ops, render, writer

SOURCE_CHARS = 200_000
STATUS = {"captured": "Waiting", "extracting": "Reading the source", "summarizing": "Summarizing",
          "verifying": "Checking the summary", "staging": "Saving the draft", "routing": "Finding a place",
          "awaiting_review": "Ready to review", "kept": "Kept in Inbox", "failed": "Needs attention"}
TYPES = {"screenshot": "Screenshot", "text": "Text", "url": "Web page", "pdf": "PDF", "youtube": "YouTube",
         "video": "Video"}


class MainController:
    """`apply_hotkeys(keys)` switches the shortcuts and returns a list of problems.
    `start_capture()` puts the window away and starts a screen capture."""

    def __init__(self, store, worker, apply_hotkeys: Callable[[dict], list[str]] = lambda keys: [],
                 start_capture: Callable[[], None] = lambda: None):
        self.store, self.worker, self.apply_hotkeys, self.start_capture = store, worker, apply_hotkeys, start_capture
        self._lock = threading.Lock()
        self._plan: tuple[str, dict] | None = None  # (token, plan) of the preview on screen

    def _job(self, job_id: str) -> dict:
        job = self.store.get(job_id)
        ops.resolve_vault(job["vault"])  # refuses hidden and missing vaults
        return job

    # ---------- Inbox ----------

    def inbox(self) -> dict:
        usable = {v["name"] for v in ops.known_vaults()}
        jobs = [{"id": j["id"], "title": j["title"] or _name(j), "type": TYPES.get(j["capture_type"], j["capture_type"]),
                 "vault": j["vault"], "created": j["created_at"], "status": j["status"],
                 "label": STATUS.get(j["status"], j["status"]), "error": j["error"] or "",
                 "ready": j["status"] in pipeline.REVIEWABLE}
                for j in self.store.inbox() if j["vault"] in usable]
        return {"jobs": jobs, "ready": sum(j["ready"] for j in jobs), "saving_to": self._saving_to()}

    @staticmethod
    def _saving_to() -> str:
        try:
            return settings.pick_vault(None)
        except ops.OpsError:
            return ""

    def retry(self, job_id: str) -> dict:
        job = self._job(job_id)
        if job["status"] != "failed":
            raise ops.OpsError("Only a failed capture can be retried.")
        self.store.update(job_id, status="captured", error=None)
        self.worker.submit(job_id)
        return self.inbox()

    # ---------- Review ----------

    def review(self, job_id: str) -> dict:
        job = self._job(job_id)
        if job["status"] not in pipeline.REVIEWABLE:
            raise ops.OpsError("This capture isn't ready to review.")
        done = job["step_results"]
        s, source, staged, route, checked = (pipeline.summary_of(job), done["extract"], done["stage"], done["route"],
                                             done["verify"])
        index = writer.vault_index(job["vault"])
        captions = {d["image"]: " ".join(filter(None, (d.get("ref"), d["caption"]))) for d in s["diagrams"]}
        images = [(p, f"Screenshot {i}") for i, p in enumerate(staged["screenshots"], 1)]
        images += [(p, captions.get(name, name)) for name, p in staged["frames"].items()]
        text = "" if job["capture_type"] == "screenshot" else source.get("text", "")  # only a note to Claude there
        new = next((o for o in route["options"] if o["action"] == "new"), {})
        return {"id": job_id, "title": s["title"], "tags": route["tags"], "type": TYPES.get(job["capture_type"], ""),
                "source": source.get("url") or source.get("source", ""), "url": source.get("url", ""),
                "text": text[:SOURCE_CHARS], "cut": len(text) > SOURCE_CHARS,
                "images": [i for i in (self._image(job["vault"], *pair) for pair in images) if i],
                "added": len(checked["added_points"]), "removed": len(checked["removed_statements"]),
                "unclear": checked["unclear"], "options": route["options"], "stubs": route["stubs"],
                "new_folder": new.get("folder", ""), "vault": job["vault"],
                "vaults": [v["name"] for v in ops.known_vaults() if v["exists"]],
                "notes": [n["path"] for n in index],
                "folders": sorted({n["path"].rpartition("/")[0] for n in index} - {""}),
                "draft_edited": pipeline.draft_edited(job)}

    @staticmethod
    def _image(vault: str, rel: str, caption: str) -> dict | None:
        path = ops.contained_path(ops.resolve_vault(vault), rel, inside="Attachments")
        try:
            with Image.open(path) as image:
                return {"url": region.data_url(image, 1000), "caption": caption}
        except OSError:  # moved, deleted or not an image any more
            return None

    def preview(self, job_id: str, choice: dict) -> dict:
        plan = pipeline.plan_filing(self._job(job_id), choice["action"], note=choice.get("note") or "",
                                    folder=choice.get("folder") or "", title=choice.get("title"),
                                    with_stubs=bool(choice.get("stubs")),
                                    tags=[str(t) for t in choice.get("tags") or []])
        exists = plan["action"] == "new" and ops.note_path(ops.resolve_vault(self.store.get(job_id)["vault"]),
                                                            plan["note"]).exists()
        with self._lock:
            token = uuid.uuid4().hex
            self._plan = (token, plan)
        return {"token": token, "action": plan["action"], "note": plan["note"], "text": plan["text"],
                "stubs": plan["stubs"], "removed_links": plan["removed_links"],
                "problem": f"A note already exists at {plan['note']}. Change the title or folder, or append to it."
                if exists else ""}

    def file(self, token: str) -> dict:
        with self._lock:
            if not self._plan or self._plan[0] != token:
                raise ops.OpsError("The preview changed. Check the new one, then file it.")
            plan, self._plan = self._plan[1], None  # a second click finds nothing to file
        job = pipeline.file(self.store, self._job(plan["job"]), plan)
        return {"note": job["target_note"], "vault": job["vault"], "undo": self.activity()["items"][0]["key"]}

    def keep(self, job_id: str) -> dict:
        pipeline.keep(self.store, self._job(job_id))
        return self.inbox()

    def discard(self, job_id: str) -> dict:
        pipeline.discard(self.store, self._job(job_id))
        return self.inbox()

    def move(self, job_id: str, vault: str) -> dict:
        self._job(job_id)
        pipeline.move(self.store, job_id, vault)
        self.worker.submit(job_id)
        return self.inbox()

    # ---------- Activity ----------

    def activity(self) -> dict:
        """Filings that can still be undone, newest first."""
        vaults = {str(Path(v["path"]).resolve()).lower(): v["name"] for v in ops.known_vaults()}
        groups: list[dict] = []
        for e in reversed(writer.undo_entries()):
            job, key = e.get("job"), f"{e.get('job') or ''}|{e['time']}|{e['note']}"
            change = {"note": e["note"], "action": e["action"]}
            if groups and job and groups[-1]["job"] == job:
                groups[-1]["changes"].insert(0, change)
                continue
            groups.append({"key": key, "job": job, "time": e["time"], "changes": [change], "latest": not groups,
                           "vault": vaults.get(str(Path(e["vault"]).resolve()).lower())})
        items = [g for g in groups if g["vault"]]
        for g in items:
            g["exists"] = (Path(ops.resolve_vault(g["vault"])) / g["changes"][0]["note"]).is_file()
        return {"items": items}

    def undo(self, key: str, confirmed: bool = False) -> dict:
        """Undo the latest filing, if it is still the one shown as `key`."""
        items = self.activity()["items"]
        if not items or items[0]["key"] != key or not items[0]["latest"]:
            raise ops.OpsError("Only the latest filing can be undone. The list has been refreshed.")
        job_id = items[0]["job"]
        if job_id and not confirmed:
            try:
                edited = pipeline.edited_since_filing(self.store.get(job_id))
            except KeyError:
                edited = []
            if edited:
                return {"confirm": f"You changed {', '.join(edited)} after filing. Undo takes those changes out of the "
                                   "note too. A copy is kept in .capture-backups/undone."}
        return {"results": [r["result"] for r in pipeline.undo(self.store, job_id)], "job": job_id}

    def open_note(self, vault: str, note: str) -> dict:
        path = ops.note_path(ops.resolve_vault(vault), note)
        if not path.is_file():
            raise ops.OpsError(f"{note} was moved or deleted.")
        os.startfile(ops.obsidian_uri(path))
        return {}

    def open_draft(self, job_id: str) -> dict:
        job = self._job(job_id)
        return self.open_note(job["vault"], job["step_results"]["stage"]["draft"])

    def open_link(self, url: str) -> dict:
        if not url.lower().startswith(("https://", "http://")):
            raise ops.OpsError("Only web links can be opened.")
        webbrowser.open(url)
        return {}

    # ---------- Vaults ----------

    def vaults(self) -> dict:
        saving_to = self._saving_to()
        waiting = [j["vault"] for j in self.store.inbox() if j["status"] in pipeline.REVIEWABLE]
        return {"vaults": [{"name": v["name"], "path": v["path"], "exists": v["exists"], "current": v["name"] == saving_to,
                            "notes": _count_notes(Path(v["path"])) if v["exists"] else 0, "waiting": waiting.count(v["name"])}
                           for v in ops.known_vaults()],
                "parent": ops.load_settings().get("new_vault_parent") or str(Path.home() / "Documents")}

    def set_default(self, vault: str) -> dict:
        ops.set_default(vault)
        return self.vaults()

    def create_vault(self, name: str, parent: str, make_default: bool) -> dict:
        made = ops.cmd_create(NS(name=name.strip(), parent=parent.strip() or None, make_default=bool(make_default), open=False))
        return self.vaults() | {"created": made["path"]}

    def open_vault(self, vault: str) -> dict:
        os.startfile(ops.obsidian_uri(ops.resolve_vault(vault)))
        return {}

    def show_folder(self, vault: str) -> dict:
        os.startfile(ops.resolve_vault(vault))
        return {}

    # ---------- Settings ----------

    def settings(self) -> dict:
        return {"hotkeys": hotkeys.configured(), "model": settings.model(), "models": settings.MODELS,
                "styles": {t: settings.default_template(t) for t in settings.FALLBACK_TEMPLATES},
                "style_names": list(settings.TEMPLATE_NAMES), "types": TYPES, "blocklist": settings.blocklist(),
                "autostart": autostart.enabled()}

    def save_settings(self, keys: dict, styles: dict, model: str, blocklist: dict | None = None,
                      start_with_windows: bool | None = None) -> dict:
        keys = {a: str(keys.get(a, "")).strip() for a in hotkeys.DEFAULTS}
        parsed = [hotkeys.parse(k) for k in keys.values()]
        if len(set(parsed)) < len(parsed):
            raise ops.OpsError("Two actions have the same shortcut.")
        if model not in settings.MODELS and model != settings.model():
            raise ops.OpsError(f"Unknown model: {model}")
        styles = {t: styles.get(t) for t in settings.FALLBACK_TEMPLATES}
        if any(s not in settings.TEMPLATE_NAMES for s in styles.values()):
            raise ops.OpsError("Unknown summary style.")
        blocked = settings.blocklist()
        if blocklist is not None:
            blocked = {k: list(dict.fromkeys(str(x).strip() for x in blocklist[k] if str(x).strip()))
                       for k in ("apps", "titles")} | {"private": bool(blocklist["private"])}
        old = hotkeys.configured()
        if keys != old:
            problems = self.apply_hotkeys(keys)
            if problems:
                self.apply_hotkeys(old)
                raise ops.OpsError(" ".join(problems) + " Nothing was saved.")
        if start_with_windows is not None:
            autostart.set_enabled(bool(start_with_windows))
        ops.update_settings(lambda s: s.update(hotkeys=keys, model=model, blocklist=blocked,
                                               default_templates=s.get("default_templates", {}) | styles))
        return self.settings()

    # ---------- Templates ----------

    def templates(self) -> dict:
        def sections(name):
            found = ["Main points" if k in ("sections", "brief_points") else
                     render.HEADINGS.get(k, {}).get(name, render.DEFAULT_HEADINGS[k]) for k in render.SECTION_ORDER[name]]
            return ["Short summary", *found, "Source"]
        return {"templates": [{"name": n, "sections": sections(n), "instructions": settings.template_instructions(n),
                               "used_for": [TYPES[t] for t in settings.FALLBACK_TEMPLATES if settings.default_template(t) == n]}
                              for n in settings.TEMPLATE_NAMES], "max": settings.MAX_TEMPLATE_INSTRUCTIONS}

    def save_template(self, name: str, instructions: str) -> dict:
        text = str(instructions).strip()
        if name not in settings.TEMPLATE_NAMES:
            raise ops.OpsError("Unknown summary style.")
        if len(text) > settings.MAX_TEMPLATE_INSTRUCTIONS:
            raise ops.OpsError(f"Keep the instructions under {settings.MAX_TEMPLATE_INSTRUCTIONS} characters.")
        ops.update_settings(lambda s: s.setdefault("template_instructions", {}).update({name: text}))
        return self.templates()

    # ---------- Setup ----------

    def setup(self) -> dict:
        return {"claude": setup.claude(), "tools": setup.tools(), "saving_to": self._saving_to(),
                "vaults": [v["name"] for v in ops.known_vaults() if v["exists"]],
                "help": setup.CLAUDE_HELP, "shortcut": hotkeys.configured()["region"]}

    def finish_setup(self) -> dict:
        ops.update_settings(lambda s: s.update(setup_done=True))
        return self.inbox()

    def try_capture(self) -> dict:
        self.finish_setup()
        self.start_capture()
        return {}


def _name(job: dict) -> str:
    """A label for a capture that has no title yet."""
    ref = job["source_ref"].strip()
    if ref.lower().startswith("http"):
        return ref[:120]
    if job["capture_type"] in ("screenshot", "text") and ("raw-" in ref or len(ref) > 200):
        return "New " + TYPES[job["capture_type"]].lower() + " capture"
    return Path(ref).name[:120] or "New capture"


def _count_notes(vault: Path) -> int:
    count, hidden = 0, ops.hidden_names()
    for folder, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in ops.INDEX_SKIP_DIRS and d.lower() not in hidden]
        count += sum(f.lower().endswith(".md") for f in files)
    return count
