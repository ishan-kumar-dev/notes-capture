"""Command line for the engine (no UI yet).

  python -m notes_capture capture <source> [--vault V] [--template T] ["instructions"]
  python -m notes_capture review <job>
  python -m notes_capture file <job> (--new [--folder F] [--title T] | --append NOTE | --keep | --discard)
                                     [--with-stubs] [--yes]
  python -m notes_capture undo | jobs | vaults | retry <job> | new-vault <name> [--parent P] [--open]
  python -m notes_capture set-key        (stores the Claude API key in Windows Credential Manager)

`capture` stops before anything outside the Inbox is written. `file` prints the exact change and
writes it only after you type yes (or pass --yes after reviewing it).
"""

from __future__ import annotations

import argparse
import json
import sys
from types import SimpleNamespace as NS

from notes_capture import pipeline
from notes_capture.ai.client import AIError
from notes_capture.config import settings
from notes_capture.extract.dispatch import ExtractError
from notes_capture.jobs.lock import JobBusy
from notes_capture.jobs.runner import StepFailed
from notes_capture.jobs.store import JobStore
from notes_capture.vault import ops


def _client():
    """Claude Code on the Pro plan by default; the paid API only if settings.json says "ai_backend": "api"."""
    if settings.load().get("ai_backend") == "api":
        from notes_capture.ai.client import AnthropicClient
        return AnthropicClient()
    from notes_capture.ai.claude_code import ClaudeCodeClient
    return ClaudeCodeClient()


def show_review(job: dict, out) -> None:
    s, route, staged = pipeline.summary_of(job), job["step_results"]["route"], job["step_results"]["stage"]
    verify = job["step_results"]["verify"]
    print(f"Job {job['id']} ({job['capture_type']}) in vault {job['vault']}: {job['status']}", file=out)
    print(f"Draft: {staged['draft']}", file=out)
    print(f"Title: {s['title']}", file=out)
    print(f"TL;DR: {s['tldr']}", file=out)
    print(f"Verifier: {len(verify['added_points'])} points added, {len(verify['removed_statements'])} removed, "
          f"{len(verify['unclear'])} unclear", file=out)
    print("\nWhere to file it:", file=out)
    for i, o in enumerate(route["options"], 1):
        where = f"append to {o['note']}" if o["action"] == "append" else \
            f"new note {(o['folder'] + '/') if o['folder'] else ''}{o['title']}"
        print(f"  {i}. {where}  [{o['score']}] {o['reason']}", file=out)
    print(f"\nLinks to existing notes: {', '.join(route['links']) or 'none'}", file=out)
    print(f"Missing notes (stubs with --with-stubs): {', '.join(route['stubs']) or 'none'}", file=out)
    print(f"Tags: {', '.join(route['tags'])}", file=out)
    print(f"\nNext: python -m notes_capture file {job['id']} --new | --append <note> | --keep | --discard", file=out)


def show_plan(plan: dict, out) -> None:
    verb = "CREATE" if plan["action"] == "new" else "APPEND TO"
    print(f"=== {verb} {plan['note']} ===", file=out)
    print(plan["text"], file=out)
    for path, text in plan["stubs"].items():
        print(f"=== CREATE STUB {path} ===\n{text}", file=out)
    if plan["removed_links"]:
        print(f"(Unlinked missing notes: {', '.join(plan['removed_links'])})", file=out)


def cmd_file(args, store, out, ask) -> int:
    job = store.get(args.job)
    if args.keep:
        pipeline.keep(store, job)
        print(f"Kept in Inbox: {job['step_results']['stage']['draft']}", file=out)
        return 0
    if args.discard:
        pipeline.discard(store, job)
        print("Draft and attachments moved to .capture-backups/undone.", file=out)
        return 0
    action = "append" if args.append else "new"
    plan = pipeline.plan_filing(job, action, note=args.append or "", folder=args.folder, title=args.title,
                                with_stubs=args.with_stubs)
    show_plan(plan, out)
    if not args.yes and ask("Write this to the vault? Type yes: ").strip().lower() != "yes":
        print("Nothing written.", file=out)
        return 1
    job = pipeline.file(store, job, plan)
    print(f"Filed: {job['target_note']}" + (f" (backup {job['backup_path']})" if job["backup_path"] else ""),
          file=out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="notes_capture", description="Notes Capture engine")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("capture", help="Capture a source up to the review step")
    s.add_argument("source", help="Image or text file path, or the text itself")
    s.add_argument("instructions", nargs="?", default="")
    s.add_argument("--vault")
    s.add_argument("--template", choices=settings.TEMPLATE_NAMES)
    s = sub.add_parser("review", help="Show a job's filing options")
    s.add_argument("job")
    s = sub.add_parser("retry", help="Resume a failed job at the step that failed")
    s.add_argument("job")
    s = sub.add_parser("file", help="File, keep or discard a reviewed job")
    s.add_argument("job")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--new", action="store_true")
    g.add_argument("--append", metavar="NOTE", help="Path inside the vault, e.g. AI/AI Agents.md")
    g.add_argument("--keep", action="store_true")
    g.add_argument("--discard", action="store_true")
    s.add_argument("--folder")
    s.add_argument("--title")
    s.add_argument("--with-stubs", action="store_true")
    s.add_argument("--yes", action="store_true", help="Skip the prompt (only after reviewing the change)")
    sub.add_parser("undo", help="Undo the last filing")
    sub.add_parser("jobs", help="Recent jobs")
    sub.add_parser("vaults", help="Usable vaults")
    s = sub.add_parser("new-vault", help="Create a vault")
    s.add_argument("name")
    s.add_argument("--parent")
    s.add_argument("--open", action="store_true")
    sub.add_parser("set-key", help="Store the Claude API key in Windows Credential Manager")
    return p


def main(argv: list[str] | None = None, client=None, store: JobStore | None = None, out=None, ask=input) -> int:
    out = out or sys.stdout
    if hasattr(out, "reconfigure"):
        out.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    store = store or JobStore()
    try:
        if args.command == "capture":
            job = pipeline.start(store, client or _client(), args.source, args.vault, args.template,
                                 args.instructions)
            show_review(job, out)
        elif args.command == "retry":
            show_review(pipeline.resume(store, client or _client(), args.job), out)
        elif args.command == "review":
            show_review(store.get(args.job), out)
        elif args.command == "file":
            return cmd_file(args, store, out, ask)
        elif args.command == "undo":
            for r in pipeline.undo(store):
                print(r["result"], file=out)
        elif args.command == "jobs":
            print(json.dumps(store.recent(), indent=2, ensure_ascii=False), file=out)
        elif args.command == "vaults":
            print(json.dumps(ops.known_vaults(), indent=2, ensure_ascii=False), file=out)
        elif args.command == "new-vault":
            result = ops.cmd_create(NS(name=args.name, parent=args.parent, open=args.open, make_default=False))
            print(json.dumps(result, indent=2, ensure_ascii=False), file=out)
        elif args.command == "set-key":
            import getpass
            import keyring
            key = getpass.getpass("Claude API key (input hidden): ").strip()
            if not key:
                print("No key entered; nothing stored.", file=out)
                return 1
            keyring.set_password(settings.KEYRING_SERVICE, settings.KEYRING_USER, key)
            print("Stored in Windows Credential Manager.", file=out)
    except StepFailed as e:
        job_id = store.recent(1)[0]["id"] if args.command == "capture" else args.job
        print(f"Failed at {e.step}: {e.cause}\nFix it, then: python -m notes_capture retry {job_id}", file=out)
        return 1
    except (ops.OpsError, ExtractError, AIError, JobBusy, KeyError) as e:
        print(f"Error: {e}", file=out)
        return 1
    return 0
