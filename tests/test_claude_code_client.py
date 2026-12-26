"""Tests for notes_capture.ai.claude_code (Claude Code headless as the AI backend). The CLI is faked."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.ai import claude_code  # noqa: E402
from notes_capture.ai.client import AIError  # noqa: E402

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
CONTENT = [{"type": "text", "text": "hello"},
           {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}]


def events(*items):
    return "\n".join(json.dumps(i) for i in items) + "\n"


def result(**over):
    base = {"type": "result", "subtype": "success", "is_error": False, "result": '{"a": "x"}',
            "structured_output": {"a": "x"}, "num_turns": 2}
    base.update(over)
    return base


class ClaudeCodeClientTest(unittest.TestCase):
    def setUp(self):
        which = mock.patch.object(claude_code.shutil, "which", return_value="C:/bin/claude.exe")
        which.start()
        self.addCleanup(which.stop)

    def run_with(self, stdout="", returncode=0, stderr="", side_effect=None):
        completed = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
        with mock.patch.object(claude_code.subprocess, "run", return_value=completed,
                               side_effect=side_effect) as run:
            client = claude_code.ClaudeCodeClient(model="claude-opus-5-5")
            answer = client.complete_json("summarize", "SYSTEM RULES", CONTENT, SCHEMA)
        return answer, run

    def test_returns_structured_output(self):
        answer, run = self.run_with(events({"type": "system", "subtype": "init"}, result()))
        self.assertEqual(answer, {"a": "x"})

    def test_runs_headless_with_no_tools_and_no_customizations(self):
        _, run = self.run_with(events(result()))
        args = run.call_args.args[0]
        self.assertEqual(args[0], "C:/bin/claude.exe")
        for flag in ("-p", "--safe-mode", "--strict-mcp-config", "--disable-slash-commands",
                     "--no-session-persistence"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--tools") + 1], "")  # Claude can't read, write or run anything
        self.assertEqual(args[args.index("--system-prompt") + 1], "SYSTEM RULES")
        self.assertEqual(json.loads(args[args.index("--json-schema") + 1]), SCHEMA)
        self.assertEqual(args[args.index("--input-format") + 1], "stream-json")
        self.assertEqual(args[args.index("--output-format") + 1], "stream-json")
        self.assertEqual(args[args.index("--model") + 1], "claude-opus-5-5")
        self.assertNotIn("ANTHROPIC_API_KEY", run.call_args.kwargs["env"])  # always the Pro sign-in, never a key

    def test_sends_text_and_images_as_one_user_message(self):
        _, run = self.run_with(events(result()))
        lines = run.call_args.kwargs["input"].splitlines()
        self.assertEqual(len(lines), 1)
        msg = json.loads(lines[0])
        self.assertEqual(msg["type"], "user")
        self.assertEqual(msg["message"], {"role": "user", "content": CONTENT})

    def test_falls_back_to_json_in_result_text(self):
        answer, _ = self.run_with(events(result(structured_output=None, result='{"a": "y"}')))
        self.assertEqual(answer, {"a": "y"})

    def test_error_result_becomes_ai_error(self):
        with self.assertRaisesRegex(AIError, "usage limit"):
            self.run_with(events(result(subtype="error_during_execution", is_error=True,
                                        result="Claude usage limit reached")))

    def test_no_result_event_or_bad_exit(self):
        with self.assertRaisesRegex(AIError, "boom"):
            self.run_with("", returncode=1, stderr="boom")
        with self.assertRaisesRegex(AIError, "no result"):
            self.run_with(events({"type": "system", "subtype": "init"}))

    def test_unparseable_answer(self):
        with self.assertRaisesRegex(AIError, "invalid JSON"):
            self.run_with(events(result(structured_output=None, result="not json")))

    def test_timeout_and_missing_cli(self):
        with self.assertRaisesRegex(AIError, "too long"):
            self.run_with(side_effect=subprocess.TimeoutExpired("claude", 1))
        with mock.patch.object(claude_code.shutil, "which", return_value=None):
            with self.assertRaisesRegex(AIError, "Claude Code"):
                claude_code.ClaudeCodeClient()


class BackendChoiceTest(unittest.TestCase):
    def test_default_backend_is_claude_code(self):
        from notes_capture import cli
        from notes_capture.config import settings
        with mock.patch.object(settings, "load", return_value={}), \
             mock.patch.object(claude_code.shutil, "which", return_value="claude"):
            self.assertIsInstance(cli._client(), claude_code.ClaudeCodeClient)


if __name__ == "__main__":
    unittest.main()
