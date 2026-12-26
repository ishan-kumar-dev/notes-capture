"""Claude through the Claude Code CLI in headless mode, so captures run on the Claude Pro plan.

Each call starts `claude -p` with no tools (Claude can't read, write or run anything), no CLAUDE.md,
plugins, hooks or MCP servers (--safe-mode), our own system prompt, and a JSON schema for the answer.
Text and images go in as one stream-json user message. ANTHROPIC_API_KEY is removed from the child's
environment so the call always uses the Claude Code sign-in, never paid API credits.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile

from notes_capture import NO_WINDOW
from notes_capture.ai.client import AIError
from notes_capture.config import settings

TIMEOUT_SECONDS = 15 * 60  # a long lecture with many key frames can take minutes


class ClaudeCodeClient:
    def __init__(self, model: str | None = None):
        self.exe = shutil.which("claude")
        if not self.exe:
            raise AIError("Claude Code (the `claude` command) isn't installed or isn't on PATH.")
        self.model = model or settings.model()

    def complete_json(self, task: str, system: str, content: list[dict], schema: dict) -> dict:
        args = [self.exe, "-p", "--safe-mode", "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
                "--no-session-persistence", "--model", self.model, "--system-prompt", system,
                "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--json-schema", json.dumps(schema)]
        message = {"type": "user", "message": {"role": "user", "content": content}}
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
        try:
            with tempfile.TemporaryDirectory(prefix="notes-capture-claude-") as cwd:  # no project files nearby
                proc = subprocess.run(args, input=json.dumps(message) + "\n", creationflags=NO_WINDOW, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS, cwd=cwd, env=env)
        except subprocess.TimeoutExpired as e:
            raise AIError(f"Claude Code took too long ({task}); run `retry` to try again.") from e
        except OSError as e:
            raise AIError(f"Couldn't start Claude Code: {e}") from e

        final = None
        for line in proc.stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                final = event
        if final is None:
            detail = (proc.stderr or "").strip()[-500:] or f"exit code {proc.returncode}"
            raise AIError(f"Claude Code returned no result ({task}): {detail}")
        if final.get("is_error") or final.get("subtype") != "success":
            raise AIError(f"Claude Code failed ({task}): {final.get('result') or final.get('subtype')}")
        if isinstance(final.get("structured_output"), dict):
            return final["structured_output"]
        try:
            answer = json.loads(final.get("result") or "")
        except json.JSONDecodeError as e:
            raise AIError(f"Claude Code returned invalid JSON ({task}): {e}") from e
        if not isinstance(answer, dict):
            raise AIError(f"Claude Code returned invalid JSON ({task}): not an object")
        return answer
