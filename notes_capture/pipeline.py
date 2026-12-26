"""The capture pipeline: capture, extract, summarize, verify, stage, route (then preview and file)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

from notes_capture.ai import tasks
from notes_capture.ai.client import Client
from notes_capture.config import settings
from notes_capture.extract import dispatch
from notes_capture.jobs.lock import job_lock
from notes_capture.jobs.runner import run_steps
from notes_capture.jobs.store import JobStore
from notes_capture.vault import ops, render, writer


def _captured_at(job: dict) -> datetime:
    return datetime.fromisoformat(job["created_at"])


def summary_of(job: dict) -> dict:
    return job["step_results"]["verify"]["summary"]


def context(job: dict) -> dict:
    """What the renderer needs to know about the source and the staged attachments."""
    src, staged = job["step_results"]["extract"], job["step_results"].get("stage", {})
    ctx = {"capture_type": job["capture_type"], "source": src.get("url") or src.get("source", ""),
           "video_url": src.get("video_url"), "frames": staged.get("frames", {})}
    lines = []
    if src.get("url"):
        lines.append(f"- [{render.clean(src.get('title', 'Source'))}]({src['url']})")
    else:
        lines.append(f"- {render.clean(src.get('source', 'source'))}, captured {job['created_at'][:10]}")
    lines += [f"![[{p}]]" for p in staged.get("screenshots", [])]
    if staged.get("source_md") and job["capture_type"] != "screenshot":
        lines.append(f"- Full source: [[{staged['source_md']}|source.md]]")
    ctx["source_lines"] = lines
    return ctx


def create(store: JobStore, source_ref: str, vault: str | None = None, template: str | None = None,
           instructions: str = "") -> dict:
    """Validate a capture and record it as a job, without running it."""
    capture_type = dispatch.detect(source_ref)
    vault_name = settings.pick_vault(vault)
    template = template or settings.default_template(capture_type)
    settings.template_text(template)  # validates the name before anything runs
    job = store.create(capture_type, source_ref, vault_name, template, instructions)
    ops.cmd_set_last(NS(vault=vault_name))
    return job


def start(store: JobStore, client: Client, source_ref: str, vault: str | None = None,
          template: str | None = None, instructions: str = "") -> dict:
    """Create a job and run it up to the review step."""
    return resume(store, client, create(store, source_ref, vault, template, instructions)["id"])


def resume(store: JobStore, client: Client, job_id: str) -> dict:
    """Run a job's remaining steps up to review. Raises JobBusy if another process is running it."""
    with job_lock(store, job_id):
        return _run(store, client, job_id)


def _run(store: JobStore, client: Client, job_id: str) -> dict:
    work_dir = store.path.parent / "captures" / job_id  # state/captures/<job> by default

    def extract(job):
        return dispatch.extract(job["source_ref"], job["capture_type"], work_dir)

    def summarize(job):
        return tasks.summarize(client, job["step_results"]["extract"], settings.template_text(job["template"]),
                               job["instructions"])

    def verify(job):
        return tasks.verify(client, job["step_results"]["extract"], job["step_results"]["summarize"])

    def reserve(job):  # its own step, so a crash while staging resumes into the same folder
        return writer.reserve_attachments(job["vault"], summary_of(job)["title"], _captured_at(job))

    def stage(job):
        s = summary_of(job)
        day = _captured_at(job)
        source = dict(job["step_results"]["extract"])
        chosen = {d["image"] for d in s["diagrams"]}  # only frames the summary uses go into the vault
        source["frames"] = {k: v for k, v in source.get("frames", {}).items() if k in chosen}
        staged = writer.stage(job["vault"], job["step_results"]["reserve"], source)
        job["step_results"]["stage"] = staged
        draft = render.render_note(s, job["template"], context(job), s["tags"], "inbox", day)
        staged["draft"] = writer.write_draft(job["vault"], s["title"], draft, day)
        staged["draft_hash"] = ops.file_hash(ops.resolve_vault(job["vault"]) / staged["draft"])
        return staged

    def route(job):
        s = summary_of(job)
        index = writer.vault_index(job["vault"])
        cands = writer.candidates(index, s)
        vault_tags = sorted({t for n in index for t in n["tags"]})
        ranked = tasks.rank_routes(client, {k: s[k] for k in ("title", "tldr", "tags", "links")}
                                   | {"headings": [x["heading"] for x in s["sections"]]}, cands, vault_tags)
        paths = {c["path"] for c in cands}
        options = [o for o in ranked["options"] if o["action"] == "new" or o["note"] in paths][:3]
        if not any(o["action"] == "new" for o in options):
            options.append({"action": "new", "note": "", "folder": "", "title": s["title"], "score": 0,
                            "reason": "Default: a new note at the vault root."})
        links, stubs = writer.split_links([*ranked["links"], *s["links"]], index, exclude=s["title"])
        return {"options": options, "links": links, "stubs": stubs,
                "tags": ranked["tags"] or s["tags"], "candidates": [c["path"] for c in cands]}

    steps = [("extract", "extracting", extract), ("summarize", "summarizing", summarize),
             ("verify", "verifying", verify), ("reserve", "staging", reserve),
             ("stage", "staging", stage), ("route", "routing", route)]
    return run_steps(store, job_id, steps, "awaiting_review")


# ---------- preview and file ----------

REVIEWABLE = ("awaiting_review", "kept")


def _require(job: dict, statuses: tuple[str, ...]) -> None:
    if job["status"] not in statuses:
        raise ops.OpsError(f"Job {job['id']} is '{job['status']}', not awaiting review.")


def _folder(folder: str) -> str:
    parts = [ops.safe_title(p) for p in folder.replace("\\", "/").split("/") if p.strip(" .")]
    return "/".join(parts)


def plan_filing(job: dict, action: str, note: str = "", folder: str | None = None, title: str | None = None,
                with_stubs: bool = False, tags: list[str] | None = None) -> dict:
    """Exactly what filing would write, without writing anything. `title` and `tags` replace the suggested ones."""
    _require(job, REVIEWABLE)
    s, route = summary_of(job), job["step_results"]["route"]
    title = " ".join((title or "").split())
    if title:
        s = s | {"title": title}
    target_hash = None
    vault = ops.resolve_vault(job["vault"])
    index = writer.vault_index(job["vault"])
    ctx, day = context(job), datetime.now()
    titles = {n["title"].lower() for n in index}

    if action == "new":
        default = next((o for o in route["options"] if o["action"] == "new"), {})
        name = ops.safe_title(title or default.get("title") or s["title"])
        rel_folder = _folder(default.get("folder", "") if folder is None else folder)
        rel = f"{rel_folder}/{name}.md" if rel_folder else f"{name}.md"
        own_title = name
    elif action == "append":
        rel = ops.note_path(vault, note).relative_to(vault.resolve()).as_posix()
        if not (vault / rel).is_file():
            raise ops.OpsError(f"No note at {rel} to append to.")
        target_hash = ops.file_hash(vault / rel)
        rel_folder, own_title = rel.rpartition("/")[0], Path(rel).stem
    else:
        raise ValueError(action)

    stub_titles = [t for t in route["stubs"] if t.lower() != own_title.lower()] if with_stubs else []
    stubs = {(f"{rel_folder}/{t}.md" if rel_folder else f"{t}.md"): writer.stub_text(t, own_title, day)
             for t in stub_titles}
    related = [t for t in route["links"] if t.lower() != own_title.lower()] + stub_titles
    if action == "new":
        text = render.render_note(s, job["template"], ctx, route["tags"] if tags is None else tags, "processed", _captured_at(job), related)
    else:
        text = render.render_update(s, job["template"], ctx, s["title"], day, related)
    text, removed = writer.strip_dangling(text, vault, titles | {own_title.lower()} | {t.lower() for t in stub_titles})
    return {"job": job["id"], "action": action, "note": rel, "text": text, "stubs": stubs, "removed_links": removed,
            "target_hash": target_hash}


def file(store: JobStore, job: dict, plan: dict) -> dict:
    """Write an approved plan exactly once, log it, and move the Inbox draft aside."""
    if plan["job"] != job["id"]:
        raise ops.OpsError("This preview belongs to another capture.")
    with job_lock(store, job["id"]), ops.exclusive():
        job = store.get(job["id"])
        _require(job, REVIEWABLE)
        if writer.undo_entries(job["id"]):  # the app was closed after writing but before noting it
            store.update(job["id"], status="filed", target_note=writer.undo_entries(job["id"])[0]["note"])
            raise ops.OpsError("This capture was already filed. Undo that first to file it again.")
        vault_name, staged = job["vault"], job["step_results"]["stage"]
        vault, backup = ops.resolve_vault(vault_name), None
        try:
            if plan["action"] == "new":
                writer.file_new(vault_name, plan["note"], plan["text"], plan["stubs"], job["id"])
                what = f"New note {plan['note']}"
            else:
                backup = writer.file_append(vault_name, plan["note"], plan["text"], plan["stubs"], job["id"],
                                            plan["target_hash"])
                what = f"Appended update to {plan['note']}"
        except Exception:
            if writer.undo_entries(job["id"]):  # partly written: take it all back
                writer.undo_last(job["id"])
            raise
        filed = {"hashes": {rel: ops.file_hash(vault / rel) for rel in (plan["note"], *plan["stubs"])}}
        store.update(job["id"], status="filed", target_note=plan["note"], backup_path=backup,
                     step_results=job["step_results"] | {"filed": filed})
        if plan["stubs"]:
            what += f" + stubs {', '.join(plan['stubs'])}"
        ops.append_log(vault, f"{what} (job {job['id']}, attachments {staged['attachments']})")
        moved = ops.cmd_discard(NS(vault=vault_name, draft=staged["draft"], attachments=None, missing_ok=True))["moved_to"]
        store.save_step(job["id"], "filed", filed | {"draft_copy": moved[0] if moved else None})
        return store.get(job["id"])


def edited_since_filing(job: dict) -> list[str]:
    """Filed notes that were changed afterwards; undo would replace or remove those edits."""
    vault = ops.resolve_vault(job["vault"])
    hashes = job["step_results"].get("filed", {}).get("hashes", {})
    return [rel for rel, h in hashes.items()
            if ops.note_path(vault, rel).is_file() and ops.file_hash(ops.note_path(vault, rel)) != h]


def draft_edited(job: dict) -> bool:
    """The Inbox draft was changed by hand. Filing uses the saved summary, so those edits would be left out."""
    staged = job["step_results"].get("stage", {})
    draft = ops.resolve_vault(job["vault"]) / staged.get("draft", "")
    return bool(staged.get("draft_hash")) and draft.is_file() and ops.file_hash(draft) != staged["draft_hash"]


def undo(store: JobStore, job_id: str | None = None) -> list[dict]:
    """Undo the latest filing and put its capture back in the Inbox, ready to file again."""
    with ops.exclusive():
        results = writer.undo_last(job_id)
        try:
            job = store.get(results[0]["undone"].get("job") or "")
        except KeyError:  # filed by /capture, which has no job here
            return results
        if job["status"] == "filed":
            steps = dict(job["step_results"])
            copy = steps.pop("filed", {}).get("draft_copy")
            stage = dict(steps["stage"])
            stage["draft"] = writer.restore_draft(job["vault"], stage["draft"], copy) or _new_draft(job)
            if not copy:
                stage["draft_hash"] = ops.file_hash(ops.resolve_vault(job["vault"]) / stage["draft"])
            store.update(job["id"], status="awaiting_review", target_note=None, backup_path=None,
                         step_results=steps | {"stage": stage})
        return results


def _new_draft(job: dict) -> str:
    s, day = summary_of(job), _captured_at(job)
    text = render.render_note(s, job["template"], context(job), s["tags"], "inbox", day)
    return writer.write_draft(job["vault"], s["title"], text, day)


def _set_aside(job: dict) -> None:
    done = job["step_results"]
    staged = done.get("stage") or {}
    attachments = staged.get("attachments") or done.get("reserve")
    if staged.get("draft") or attachments:
        ops.cmd_discard(NS(vault=job["vault"], draft=staged.get("draft"), attachments=attachments, missing_ok=True))


def keep(store: JobStore, job: dict) -> dict:
    with job_lock(store, job["id"]):
        _require(store.get(job["id"]), REVIEWABLE)
        store.update(job["id"], status="kept")
        return store.get(job["id"])


def discard(store: JobStore, job: dict) -> dict:
    with job_lock(store, job["id"]):
        job = store.get(job["id"])
        _require(job, (*REVIEWABLE, "failed"))
        _set_aside(job)
        store.update(job["id"], status="discarded")
        return store.get(job["id"])


def move(store: JobStore, job_id: str, vault_name: str) -> dict:
    """Point a capture at another vault. Run `resume` afterwards to stage and route it there (no new summary)."""
    with job_lock(store, job_id):
        job = store.get(job_id)
        _require(job, REVIEWABLE)
        ops.resolve_vault(vault_name)
        if vault_name == job["vault"]:
            raise ops.OpsError(f"It is already in {vault_name}.")
        source = job["step_results"]["extract"]
        missing = [p for p in (*source.get("images", []), *source.get("frames", {}).values()) if not Path(p).is_file()]
        if missing:
            raise ops.OpsError(f"Can't move it: the original image {Path(missing[0]).name} is gone.")
        steps = {k: v for k, v in job["step_results"].items() if k in ("extract", "summarize", "verify")}
        store.update(job_id, vault=vault_name, status="staging", step_results=steps)
        _set_aside(job)
        return store.get(job_id)
