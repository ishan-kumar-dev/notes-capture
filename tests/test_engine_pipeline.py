"""End-to-end tests of the engine CLI with a fake Claude client and a temporary vault."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from notes_capture import cli  # noqa: E402
from notes_capture.ai.client import AIError, FakeClient  # noqa: E402
from notes_capture.extract import get_video_transcript, get_youtube_transcript  # noqa: E402
from notes_capture.jobs.store import JobStore  # noqa: E402

SAMPLE_NOTES = {
    "AI/AI Agents.md": "---\ntags: [ai, agents]\n---\n# AI Agents\n\nAgents use tools in a loop.\n\n## Tool use\n- tools\n",
    "AI/Prompting.md": "---\ntags: [ai, prompting]\n---\n# Prompting\n\nHow to write prompts.\n",
    "Productivity/Pomodoro.md": "# Pomodoro\n\n25 minute focus blocks. #productivity\n",
    "Programming/Python basics.md": "# Python basics\n\nVariables and loops. #python\n",
    "Programming/Git.md": "# Git\n\nCommits and branches. #git\n",
}


def summary(title="Tool design for agents", extra_point=None):
    points = [{"text": "Tools need clear names `get_weather` and [[Fake Link]] <script>x</script>", "ref": "screenshot 1"},
              {"text": "Inline `$= dv.pages()` must not run", "ref": ""}]
    if extra_point:
        points.append({"text": extra_point, "ref": "screenshot 1"})
    return {"title": title, "tldr": "How to design tools that agents can use.",
            "sections": [{"heading": "Naming", "points": points}],
            "definitions": [{"term": "Tool", "definition": "A function the model can call", "ref": "screenshot 1"}],
            "steps": [], "examples": [], "warnings": [{"text": "Avoid vague names", "ref": "screenshot 1"}],
            "takeaways": ["Name tools well"], "review_questions": [], "flashcards": [], "next_actions": [],
            "open_questions": ["[unclear] footnote"], "diagrams": [], "tags": ["ai", "Agents", "tool design"],
            "links": ["AI Agents", "Model Context Protocol"]}


def answers(**over):
    base = {
        "summarize": summary(),
        "verify": {"summary": summary(extra_point="Return concise errors"), "added_points": ["Return concise errors"],
                   "removed_statements": [], "unclear": ["footnote"]},
        "route": {"options": [
            {"action": "append", "note": "AI/AI Agents.md", "folder": "", "title": "", "score": 80, "reason": "Same topic"},
            {"action": "append", "note": "Secret/Not a candidate.md", "folder": "", "title": "", "score": 70, "reason": "x"},
            {"action": "new", "note": "", "folder": "AI", "title": "Tool design for agents", "score": 75, "reason": "New"}],
            "links": ["AI Agents", "Ghost note"], "tags": ["ai", "agents", "tool-design"]},
    }
    base.update(over)
    return base


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.vault = root / "Notes" / "Main"
        for rel, text in SAMPLE_NOTES.items():
            (self.vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / rel).write_text(text, encoding="utf-8")
        hidden = root / "Notes" / "Private"
        hidden.mkdir()
        (root / "obsidian.json").write_text(json.dumps({"vaults": {
            "a": {"path": str(self.vault)}, "b": {"path": str(hidden)}}}), encoding="utf-8")
        (root / "settings.json").write_text(json.dumps({
            "default_vault": "Main", "hidden_vaults": ["Private"], "new_vault_parent": str(root / "Notes")}),
            encoding="utf-8")
        self.env = {"NOTES_CAPTURE_OBSIDIAN_JSON": str(root / "obsidian.json"),
                    "NOTES_CAPTURE_SETTINGS": str(root / "settings.json"),
                    "NOTES_CAPTURE_STATE": str(root / "undo.json")}
        self.old_env = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.store = JobStore(root / "jobs.db")
        self.image = root / "shot.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        self.client = FakeClient(answers())

    def tearDown(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def run_cli(self, *argv, answer="yes", client=None):
        out = io.StringIO()
        code = cli.main(list(argv), client=client or self.client, store=self.store, out=out, ask=lambda _: answer)
        return code, out.getvalue()

    def capture(self, *extra):
        code, out = self.run_cli("capture", str(self.image), *extra)
        self.assertEqual(code, 0, out)
        return self.store.recent(1)[0]["id"], out

    def test_screenshot_capture_stages_draft_and_stops_for_review(self):
        job_id, out = self.capture("focus on naming")
        job = self.store.get(job_id)
        self.assertEqual(job["status"], "awaiting_review")
        draft = self.vault / job["step_results"]["stage"]["draft"]
        text = draft.read_text(encoding="utf-8")
        self.assertTrue(job["step_results"]["stage"]["draft"].startswith("Inbox/"))
        self.assertIn("status: inbox", text)
        self.assertIn("capture_type: screenshot", text)
        shot = job["step_results"]["stage"]["screenshots"][0]
        self.assertIn(f"![[{shot}]]", text)
        self.assertTrue((self.vault / shot).is_file())
        self.assertIn("Return concise errors", text)  # verifier's corrected summary is the one used
        # Claude got the image, the template and the instructions; the routing call got candidates only
        summarize_call = self.client.calls[0]
        self.assertEqual([c["type"] for c in summarize_call["content"]], ["text", "text", "image", "text"])
        self.assertIn("focus on naming", summarize_call["content"][-1]["text"])
        self.assertIn("Template: Detailed notes", summarize_call["system"])
        route = job["step_results"]["route"]
        self.assertEqual([o.get("note") for o in route["options"]], ["AI/AI Agents.md", ""])  # unknown note dropped
        self.assertEqual(route["links"], ["AI Agents"])
        self.assertEqual(route["stubs"], ["Ghost note", "Model Context Protocol"])
        self.assertIn("1. append to AI/AI Agents.md", out)
        # nothing outside Inbox/Attachments/_system was written
        self.assertEqual(sorted(p.relative_to(self.vault).as_posix() for p in self.vault.rglob("*.md")
                                if p.parts[len(self.vault.parts)] not in ("Inbox", "Attachments", "_system")),
                         sorted(SAMPLE_NOTES))

    def test_file_new_note_then_undo(self):
        job_id, _ = self.capture()
        code, out = self.run_cli("file", job_id, "--new")
        self.assertEqual(code, 0, out)
        note = self.vault / "AI" / "Tool design for agents.md"
        text = note.read_text(encoding="utf-8")
        self.assertIn("status: processed", text)
        self.assertIn("tags: [agents, ai, tool-design]", text)
        self.assertIn("- [[AI Agents]]", text)
        self.assertNotIn("[[Fake Link]]", text)
        self.assertNotIn("Ghost note", text)
        self.assertNotIn("<script>", text)
        self.assertNotIn("`$=", text)
        self.assertIn("'get_weather'", text)  # no inline code from untrusted text
        self.assertIn("=== CREATE AI/Tool design for agents.md ===", out)
        job = self.store.get(job_id)
        self.assertEqual(job["status"], "filed")
        self.assertFalse((self.vault / job["step_results"]["stage"]["draft"]).exists())
        self.assertIn("New note AI/Tool design for agents.md", (self.vault / "_system" / "capture-log.md").read_text("utf-8"))

        code, out = self.run_cli("undo")
        self.assertEqual(code, 0, out)
        self.assertFalse(note.exists())

    def test_append_keeps_existing_text_and_undo_restores_exactly(self):
        target = self.vault / "AI" / "AI Agents.md"
        before = target.read_bytes()
        job_id, _ = self.capture()
        code, out = self.run_cli("file", job_id, "--append", "AI/AI Agents.md")
        self.assertEqual(code, 0, out)
        after = target.read_bytes()
        self.assertTrue(after.startswith(before))
        added = after[len(before):].decode("utf-8")
        self.assertRegex(added, r"^\n## Update \d{4}-\d{2}-\d{2} \(from: Tool design for agents\)\n")
        self.assertIn("### Naming", added)
        self.assertNotIn("[[AI Agents]]", added)  # a note never links to itself
        self.assertTrue(Path(self.store.get(job_id)["backup_path"]).is_file())

        code, out = self.run_cli("undo")
        self.assertEqual(code, 0, out)
        self.assertEqual(target.read_bytes(), before)

    def test_stubs_are_created_linked_and_undone_together(self):
        job_id, _ = self.capture()
        code, out = self.run_cli("file", job_id, "--new", "--with-stubs")
        self.assertEqual(code, 0, out)
        text = (self.vault / "AI" / "Tool design for agents.md").read_text(encoding="utf-8")
        self.assertIn("- [[Ghost note]]", text)
        self.assertIn("- [[Model Context Protocol]]", text)
        stub = self.vault / "AI" / "Model Context Protocol.md"
        self.assertIn("[[Tool design for agents]]", stub.read_text(encoding="utf-8"))
        self.run_cli("undo")
        self.assertFalse(stub.exists())
        self.assertFalse((self.vault / "AI" / "Ghost note.md").exists())
        self.assertFalse((self.vault / "AI" / "Tool design for agents.md").exists())

    def test_saying_no_writes_nothing(self):
        job_id, _ = self.capture()
        code, out = self.run_cli("file", job_id, "--new", answer="no")
        self.assertEqual(code, 1)
        self.assertIn("Nothing written.", out)
        self.assertFalse((self.vault / "AI" / "Tool design for agents.md").exists())
        self.assertEqual(self.store.get(job_id)["status"], "awaiting_review")

    def test_new_note_never_overwrites(self):
        job_id, _ = self.capture()
        code, out = self.run_cli("file", job_id, "--new", "--folder", "AI", "--title", "AI Agents")
        self.assertEqual(code, 1)
        self.assertIn("already exists", out)
        self.assertEqual((self.vault / "AI" / "AI Agents.md").read_text("utf-8"), SAMPLE_NOTES["AI/AI Agents.md"])

    def test_paths_cannot_escape_the_vault(self):
        job_id, _ = self.capture()
        code, out = self.run_cli("file", job_id, "--append", "../outside.md")
        self.assertEqual(code, 1)
        self.assertIn("outside the vault", out)
        code, out = self.run_cli("file", job_id, "--new", "--folder", "..", "--title", "x")
        self.assertEqual(code, 0, out)  # '..' is not a folder name: it is dropped, note goes to the root
        self.assertTrue((self.vault / "x.md").exists())

    def test_discard_moves_draft_and_attachments_aside(self):
        job_id, _ = self.capture()
        staged = self.store.get(job_id)["step_results"]["stage"]
        code, out = self.run_cli("file", job_id, "--discard")
        self.assertEqual(code, 0, out)
        self.assertFalse((self.vault / staged["draft"]).exists())
        self.assertFalse((self.vault / staged["attachments"]).exists())
        self.assertEqual(self.store.get(job_id)["status"], "discarded")

    def test_hidden_vault_is_refused(self):
        code, out = self.run_cli("capture", str(self.image), "--vault", "Private")
        self.assertEqual(code, 1)
        self.assertIn("hidden", out)
        self.assertEqual(self.client.calls, [])

    def test_vault_choice_becomes_the_next_default(self):
        other = Path(self.tmp.name) / "Notes" / "Second"
        code, out = self.run_cli("new-vault", "Second")
        self.assertEqual(code, 0, out)
        self.assertTrue((other / "Inbox").is_dir())
        self.capture("--vault", "Second")
        job_id, _ = self.capture()
        self.assertEqual(self.store.get(job_id)["vault"], "Second")

    def test_failed_step_retries_from_where_it_stopped(self):
        failing = FakeClient(answers(verify=AIError("Can't reach the Claude API")))
        code, out = self.run_cli("capture", "Some pasted text about agents", client=failing)
        self.assertEqual(code, 1)
        job_id = self.store.recent(1)[0]["id"]
        self.assertIn(f"retry {job_id}", out)
        self.assertEqual(self.store.get(job_id)["status"], "failed")

        working = FakeClient(answers())
        code, out = self.run_cli("retry", job_id, client=working)
        self.assertEqual(code, 0, out)
        self.assertEqual([c["task"] for c in working.calls], ["verify", "route"])  # summary is not re-sent
        self.assertEqual(self.store.get(job_id)["capture_type"], "text")

    def test_untrusted_text_cannot_set_frontmatter(self):
        evil = summary(title='Evil"\ntags: [x]\n---\n# Owned')
        client = FakeClient(answers(verify={"summary": evil, "added_points": [], "removed_statements": [], "unclear": []}))
        code, out = self.run_cli("capture", "text", client=client)
        self.assertEqual(code, 0, out)
        draft = self.vault / self.store.get(self.store.recent(1)[0]["id"])["step_results"]["stage"]["draft"]
        fm = draft.read_text("utf-8").split("---\n")[1]
        self.assertEqual(sum(1 for ln in fm.splitlines() if ln.startswith("tags:")), 1)

    def fake_video_result(self, url=None):
        def fake(ref, out_dir, language, frames):
            frames_dir = out_dir / "frames"
            frames_dir.mkdir(parents=True)
            for name in ("frame-00m00s.png", "frame-01m00s.png"):
                (frames_dir / name).write_bytes(b"\x89PNG\r\n\x1a\nframe")
            (frames_dir / "frames.json").write_text(json.dumps({"frames": [
                {"file": "frame-00m00s.png", "time": 0, "timestamp": "00:00"},
                {"file": "frame-01m00s.png", "time": 60, "timestamp": "01:00"}]}), encoding="utf-8")
            (out_dir / "transcript.md").write_text("# Lecture\n[01:05] the cost function\n", encoding="utf-8")
            result = {"transcript_md": str(out_dir / "transcript.md"), "captions": True, "duration": "02:00"}
            if url:
                result.update(title="Neural nets", url=url)
            return result
        return fake

    def video_answers(self):
        s = summary(title="Neural nets")
        s["sections"][0]["points"].append({"text": "Cost function measures error", "ref": "01:05"})
        s["diagrams"] = [{"image": "frame-01m00s.png", "ref": "01:00", "caption": "The cost curve",
                          "after_section": "Naming"},
                         {"image": "not-a-frame.png", "ref": "", "caption": "made up", "after_section": "Naming"}]
        return answers(verify={"summary": s, "added_points": [], "removed_statements": [], "unclear": []})

    def test_youtube_capture_links_moments_and_embeds_chosen_frames(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        client = FakeClient(self.video_answers())
        with mock.patch.object(get_youtube_transcript, "get_transcript", side_effect=self.fake_video_result(url)):
            code, out = self.run_cli("capture", url, client=client)
        self.assertEqual(code, 0, out)
        job = self.store.get(self.store.recent(1)[0]["id"])
        self.assertEqual((job["capture_type"], job["template"]), ("youtube", "study"))
        self.assertIn("Template: Study notes", client.calls[0]["system"])
        self.assertEqual(sum(1 for c in client.calls[0]["content"] if c["type"] == "image"), 2)  # both frames sent
        raw = Path(job["step_results"]["extract"]["frames"]["frame-01m00s.png"])
        self.assertTrue(raw.is_relative_to(self.store.path.parent), raw)  # raw media stays beside the job database
        staged = job["step_results"]["stage"]
        self.assertEqual(list(staged["frames"]), ["frame-01m00s.png"])  # only the frame the summary uses
        self.assertEqual(sorted(p.name for p in (self.vault / staged["attachments"]).iterdir()),
                         ["frame-01m00s.png", "source.md"])
        self.assertIn("the cost function", (self.vault / staged["source_md"]).read_text("utf-8"))
        code, out = self.run_cli("file", job["id"], "--new")
        self.assertEqual(code, 0, out)
        text = (self.vault / "AI" / "Tool design for agents.md").read_text("utf-8")
        self.assertIn(f"[▶ 01:05]({url}&t=65s)", text)
        self.assertIn(f"![[{staged['attachments']}/frame-01m00s.png]]", text)
        self.assertIn(f"*Diagram at [▶ 01:00]({url}&t=60s): The cost curve*", text)
        self.assertNotIn("not-a-frame", text)
        self.assertIn(f"[[{staged['source_md']}|source.md]]", text)
        self.assertIn(f"source: \"{url}\"", text)

    def test_video_file_uses_plain_timestamps(self):
        video = Path(self.tmp.name) / "lecture.mp4"
        video.write_bytes(b"not really a video")
        client = FakeClient(self.video_answers())
        with mock.patch.object(get_video_transcript, "get_transcript", side_effect=self.fake_video_result()):
            code, out = self.run_cli("capture", str(video), client=client)
        self.assertEqual(code, 0, out)
        job = self.store.get(self.store.recent(1)[0]["id"])
        self.assertEqual(job["capture_type"], "video")
        draft = (self.vault / job["step_results"]["stage"]["draft"]).read_text("utf-8")
        self.assertIn("Cost function measures error [01:05]", draft)
        self.assertNotIn("▶", draft)

    def test_link_and_stub_titles_cannot_carry_code(self):
        evil_link = "x]] `$=dv.io.load('a')` [[y"
        client = FakeClient(answers(route={**answers()["route"], "links": [evil_link]}))
        job_id = None
        code, out = self.run_cli("capture", "text", client=client)
        self.assertEqual(code, 0, out)
        job_id = self.store.recent(1)[0]["id"]
        code, out = self.run_cli("file", job_id, "--new", "--with-stubs")
        self.assertEqual(code, 0, out)
        for note in (self.vault / "AI").glob("*.md"):
            self.assertNotIn("`", note.read_text("utf-8"), note.name)

    def test_reserved_folders_are_refused_in_any_case(self):
        job_id, _ = self.capture()
        code, out = self.run_cli("file", job_id, "--new", "--folder", "inbox", "--title", "x")
        self.assertEqual(code, 1)
        self.assertIn("can't be filed into", out)

    def test_clean_blocks_hidden_dataview_and_local_links(self):
        from notes_capture.vault.render import clean
        self.assertNotIn("`", clean("`\ufeff$=dv.el('p', 1)`"))
        self.assertNotIn("\u200b", clean("a\u200bb"))
        self.assertNotIn("](file:", clean("[docs](file:///C:/x.exe) and [o](obsidian://open?vault=x)"))
        self.assertNotIn("](obsidian:", clean("[o](obsidian://open?vault=x)"))
        self.assertIn("[site](https://example.com)", clean("[site](https://example.com)"))

    def test_both_prompts_limit_next_actions_to_the_source(self):
        self.capture()
        for call in self.client.calls[:2]:  # summarize, verify
            self.assertIn("`next_actions`: only tasks the source itself", call["system"], call["task"])

    def test_vault_ops_script_still_works(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "vault_ops.py"), "safe-name", "a/b: c"],
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"title": "a b c", "slug": "a-b-c"})


if __name__ == "__main__":
    unittest.main()
