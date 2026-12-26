"""Tests for the capture app: shortcuts, cropping, the controller, and web and PDF reading. No windows open."""

import ctypes
import io
import sys
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_engine_pipeline as fixtures  # noqa: E402
from PIL import Image  # noqa: E402
from notes_capture.app import controller, hotkeys, main  # noqa: E402
from notes_capture.capture import region, selection, windows  # noqa: E402
from notes_capture.extract import article, dispatch, pdf  # noqa: E402
from notes_capture.vault import ops  # noqa: E402


class RegionTest(unittest.TestCase):
    def test_crop_uses_real_pixels_on_a_scaled_display(self):
        screen = Image.new("RGB", (2240, 1400), "white")
        screen.paste((255, 0, 0), (150, 300, 450, 450))
        png = region.crop(screen, {"x": 100, "y": 200, "w": 200, "h": 100}, 2240 / 1.5)
        got = Image.open(io.BytesIO(png))
        self.assertEqual(got.size, (300, 150))
        self.assertEqual(got.getcolors(), [(300 * 150, (255, 0, 0))])

    def test_clicks_are_ignored_and_edges_are_clamped(self):
        screen = Image.new("RGB", (100, 100))
        self.assertIsNone(region.crop(screen, {"x": 5, "y": 5, "w": 2, "h": 2}, 100))
        png = region.crop(screen, {"x": 50, "y": 50, "w": 500, "h": 500}, 100)
        self.assertEqual(Image.open(io.BytesIO(png)).size, (50, 50))


class HotkeyTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(hotkeys.parse("Ctrl+Alt+N"), (3, ord("N")))
        self.assertEqual(hotkeys.parse("win + shift + 4"), (12, ord("4")))
        for bad in ("N", "Ctrl+", "Hyper+N", "Ctrl+Enter", ""):
            with self.subTest(bad), self.assertRaises(ValueError):
                hotkeys.parse(bad)

    def test_taken_and_invalid_shortcuts_are_reported(self):
        keys = "Ctrl+Alt+Shift+Win+9"
        first = hotkeys.Hotkeys({"region": keys}, print)
        second = hotkeys.Hotkeys({"region": keys, "text": "nonsense"}, print)
        for h in (first, second):
            h.start()
            self.assertTrue(h.ready.wait(5))
        for h in (first, second):
            h.stop()
            h.join(5)
            self.assertFalse(h.is_alive())
        self.assertEqual(first.problems, [])
        self.assertEqual(len(second.problems), 2)
        self.assertIn("already used", second.problems[0])

    def test_only_one_app_at_a_time(self):
        name = f"Local\\NotesCaptureTest-{uuid.uuid4()}"
        handle = main.claim_single_instance(name)
        self.assertTrue(handle)
        self.assertIsNone(main.claim_single_instance(name))
        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))


class ControllerTest(unittest.TestCase):
    tearDown = fixtures.PipelineTest.tearDown

    def setUp(self):
        fixtures.PipelineTest.setUp(self)
        self.ui, self.worker, self.notes = mock.Mock(), mock.Mock(), []
        self.c = controller.Controller(self.store, self.worker, self.ui, lambda *a: self.notes.append(a))
        self.vault_name = self.c.panel_state()["vault"]
        patch = mock.patch.object(windows, "visible", return_value=[])  # not whatever is open right now
        patch.start()
        self.addCleanup(patch.stop)

    def shoot(self):
        with mock.patch.object(region, "grab_screen", return_value=Image.new("RGB", (400, 300), "blue")):
            self.c.start("region")
        return self.c.region_selected({"x": 0, "y": 0, "w": 100, "h": 50}, 400)

    def test_two_shots_become_one_queued_job(self):
        self.assertTrue(self.shoot())
        self.assertTrue(self.shoot())
        self.assertEqual(len(self.ui.show_panel.call_args[0][0]["shots"]), 2)
        self.assertIsNone(self.c.send(self.vault_name, "brief", " focus on X "))
        job = self.store.get(self.worker.submit.call_args[0][0])
        self.assertEqual((job["capture_type"], job["template"], job["instructions"]), ("screenshot", "brief", "focus on X"))
        self.assertEqual(len(list(Path(job["source_ref"]).glob("shot-*.png"))), 2)
        self.assertIsNotNone(self.c.send(self.vault_name, "brief"))  # a double click can't send it twice
        self.assertEqual(self.worker.submit.call_count, 1)

    def test_cancelled_second_shot_keeps_the_first(self):
        self.shoot()
        with mock.patch.object(region, "grab_screen", return_value=Image.new("RGB", (400, 300))):
            self.c.start("region")
        self.assertFalse(self.ui.show_panel.call_args[0][0]["keep"])
        self.c.region_cancelled()
        self.assertTrue(self.ui.show_panel.call_args[0][0]["keep"])  # typed instructions stay
        self.assertEqual(len(self.ui.show_panel.call_args[0][0]["shots"]), 1)

    def test_click_during_another_action_waits_instead_of_being_lost(self):
        holding, release = threading.Event(), threading.Event()

        def busy():
            with self.c._lock:
                holding.set()
                release.wait(5)
        threading.Thread(target=busy, daemon=True).start()
        holding.wait(5)
        threading.Timer(0.1, release.set).start()
        self.c.start("link")
        self.ui.show_panel.assert_called_once()

    def test_other_shortcuts_do_not_drop_an_open_capture(self):
        self.shoot()
        with mock.patch.object(selection, "selected_text") as copy:
            self.c.start("text")
            copy.assert_not_called()
        self.assertEqual(self.ui.show_panel.call_args[0][0]["kind"], "shots")

    def test_hidden_and_unknown_vaults_are_not_offered_or_accepted(self):
        hidden = {n.lower() for n in ops.load_settings().get("hidden_vaults", [])}
        self.assertTrue(hidden)
        self.assertFalse(hidden & {v.lower() for v in self.c.panel_state()["vaults"]})
        self.shoot()
        for name in (*hidden, "Nope"):
            self.assertIsNotNone(self.c.send(name, "brief"))
        self.worker.submit.assert_not_called()
        self.assertFalse((self.store.path.parent / "captures").exists())  # nothing saved for a refused send
        self.assertIsNone(self.c.send(self.vault_name, "brief"))  # the capture is still there to resend

    def test_text_capture_and_empty_selection(self):
        with mock.patch.object(selection, "selected_text", return_value="https://example.com/a"):
            self.c.start("text")
        self.assertIsNone(self.c.send(self.vault_name, "detailed"))
        self.assertEqual(self.store.get(self.worker.submit.call_args[0][0])["capture_type"], "text")
        with mock.patch.object(selection, "selected_text", side_effect=selection.SelectionError("No selected text")):
            self.c.start("text")
        self.assertIn("No selected text", self.notes[-1][1])

    def test_link_panel_accepts_links_and_files_only(self):
        self.c.start("link")
        for bad in ("", "just words", "http://", "C:\\nope\\x.pdf", self.tmp.name):
            self.assertIsNotNone(self.c.send(self.vault_name, "detailed", link=bad), bad)
        self.assertEqual(self.c.style_for("https://youtu.be/abcdefghijk"), "study")
        self.assertIsNone(self.c.send(self.vault_name, "detailed", link=f'"{self.image}"'))

    def test_pause_and_retry(self):
        self.c.paused = True
        self.c.start("link")
        self.ui.show_panel.assert_not_called()
        job = self.store.create("text", "hello", self.vault_name, "brief", "")
        self.store.update(job["id"], status="failed", error="plan limit")
        self.c.retry_failed()
        self.worker.submit.assert_called_once_with(job["id"])
        self.assertEqual(self.store.with_status("failed"), [])


def make_pdf(path: Path, pages: list[str], password: str = "") -> Path:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    w = PdfWriter()
    for text in pages:
        page = w.add_blank_page(400, 400)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = w._add_object(stream)
    if password:
        w.encrypt(password)
    w.write(path)
    return path


ARTICLE = ("<html><head><title>Tides explained</title></head><body><nav>Home About</nav><article><h1>Tides explained</h1>"
           + "".join(f"<p>Paragraph {i}: the Moon pulls on the oceans, which raises the water by about {i} metres.</p>"
                     for i in range(8)) + "</article></body></html>").encode()


class DocumentTest(unittest.TestCase):
    tearDown = fixtures.PipelineTest.tearDown

    def setUp(self):
        fixtures.PipelineTest.setUp(self)
        self.dir = Path(self.tmp.name)
        self.body = {"/a": ("text/html; charset=utf-8", ARTICLE), "/empty": ("text/html", b"<html><body>Sign in</body></html>"),
                     "/zip": ("application/zip", b"PK"),
                     "/r.pdf": ("application/pdf", make_pdf(self.dir / "r.pdf", ["Remote page with enough text to be read here"]).read_bytes())}
        case = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                kind, body = case.body.get(self.path, (None, b""))
                self.send_response(200 if kind else 404)
                self.send_header("Content-Type", kind or "text/plain")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def get(self, ref):
        return dispatch.extract(ref, dispatch.detect(ref), self.dir / "work")

    def test_article_text_and_title(self):
        got = self.get(self.url + "/a")
        self.assertEqual((got["title"], got["url"]), ("Tides explained", self.url + "/a"))
        self.assertIn("raises the water by about 7 metres", got["text"])
        self.assertNotIn("Home About", got["text"])

    def test_pages_that_cannot_be_read_say_why(self):
        for path, words in (("/empty", "readable text"), ("/zip", "application/zip"), ("/gone", "404")):
            with self.subTest(path), self.assertRaisesRegex(dispatch.ExtractError, words):
                self.get(self.url + path)
        with mock.patch.object(article, "MAX_BYTES", 100), self.assertRaisesRegex(dispatch.ExtractError, "larger"):
            self.get(self.url + "/a")

    def test_pdf_keeps_page_numbers(self):
        got = self.get(str(make_pdf(self.dir / "book.pdf", ["First page about tides and the Moon", "", "Third page about the Sun and gravity"])))
        self.assertEqual(got["title"], "book")
        self.assertRegex(got["text"], r"## p\. 1\nFirst page[\s\S]*## p\. 2\n\[unclear[\s\S]*## p\. 3\nThird page")
        self.assertIn("## p. 1\nRemote page", self.get(self.url + "/r.pdf")["text"])

    def test_unreadable_pdfs_say_why(self):
        (self.dir / "bad.pdf").write_bytes(b"not a pdf")
        make_pdf(self.dir / "scan.pdf", ["", ""])
        make_pdf(self.dir / "locked.pdf", ["Secret text that is long enough to count as text"], "pw")
        for name, words in (("bad.pdf", "Couldn't read"), ("scan.pdf", "scan"), ("locked.pdf", "password")):
            with self.subTest(name), self.assertRaisesRegex(dispatch.ExtractError, words):
                self.get(str(self.dir / name))


if __name__ == "__main__":
    unittest.main()
