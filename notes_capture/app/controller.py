"""What the app does when you capture, send or retry. Knows nothing about windows, so it can be tested."""

from __future__ import annotations

import io
import logging
import threading

from PIL import Image

from notes_capture import pipeline
from notes_capture.capture import intake, region, selection, windows
from notes_capture.config import settings
from notes_capture.extract import dispatch
from notes_capture.vault import ops

log = logging.getLogger(__name__)
PREVIEW_CHARS = 2000


class Controller:
    """`ui` provides show_overlay(image), hide_overlay(), show_panel(state) and hide_panel()."""

    def __init__(self, store, worker, ui, notify):
        self.store, self.worker, self.ui, self.notify = store, worker, ui, notify
        self.paused = False
        self._lock = threading.RLock()
        self._pending: dict | None = None  # {"kind": "shots" | "text" | "link", "shots": [...], "text": "..."}
        self._screen: Image.Image | None = None  # set while the overlay is open
        self._blocked: Image.Image | None = None  # white where the screen shows a blocked window

    # ---------- starting a capture ----------

    def start(self, action: str) -> None:
        if self.paused:
            self.notify("Capturing is paused", "Turn it back on from the tray menu.")
            return
        if not self._lock.acquire(timeout=5):  # waits for a click or shortcut that is still being handled
            return
        try:
            if self._screen:
                return
            if self._pending and not (action == "region" and self._pending["kind"] == "shots"):
                self._show_panel()
                self.notify("Finish this capture first", "Send it, or press Esc in the panel to drop it.")
                return
            {"region": self._start_region, "text": self._start_text, "link": self._start_link}[action]()
        except selection.SelectionError as e:
            self.notify("Nothing captured", str(e))
        except Exception as e:
            log.exception("Capture failed")
            self._screen = None
            self.notify("Capture failed", str(e))
        finally:
            self._lock.release()

    def _start_region(self) -> None:
        self.ui.hide_panel()  # so it isn't in the picture
        before = windows.visible()
        screen = region.grab_screen()
        rules = settings.blocklist()
        # Windows can move or open during the grab, so what was there before and after both count.
        areas = [a for seen in (before, windows.visible()) for a in windows.blocked_areas(seen, screen.size, rules)]
        self._blocked = region.cover(screen, areas)
        self._screen = screen
        self.ui.show_overlay(self._screen)

    def _start_text(self) -> None:
        text = selection.selected_text(self._check_front)
        if len(text.encode("utf-8")) > dispatch.MAX_TEXT_BYTES:
            raise selection.SelectionError("The selection is larger than 5 MB.")
        self._open({"kind": "text", "text": text})

    @staticmethod
    def _check_front() -> None:
        window = windows.front()
        why = window and windows.blocked_as(window, settings.blocklist())
        if why:
            raise selection.SelectionError(f"This is {why}, which is blocked. You can change that in Settings.")
        now = windows.front()
        if (now and now.handle) != (window and window.handle):
            raise selection.SelectionError("Another window came to the front. Try again.")

    def _start_link(self) -> None:
        self._open({"kind": "link"})

    def _open(self, pending: dict) -> None:
        self._pending = pending
        self._show_panel()

    def _show_panel(self) -> None:
        """Showing the same capture again keeps what was already typed or chosen."""
        state = self.panel_state() | {"keep": self._pending.get("shown", False)}
        self._pending["shown"] = True
        self.ui.show_panel(state)

    # ---------- overlay ----------

    def region_selected(self, rect: dict, view_width: float) -> bool:
        """False keeps the overlay open because the selection was too small."""
        with self._lock:
            if not self._screen:
                return True
            png = region.crop(self._screen, rect, view_width)
            if png is None:
                return False
            hidden = self._blocked.crop(region.pixels(self._screen, rect, view_width)).getextrema()[0] == 255
            self._screen = None
            self.ui.hide_overlay()
            if hidden:
                self.notify("Nothing captured", "That window is blocked. You can change that in Settings.")
                if self._pending:
                    self._show_panel()
                return True
            if self._pending:
                self._pending["shots"].append(png)
                self._show_panel()
            else:
                self._open({"kind": "shots", "shots": [png]})
            return True

    def region_cancelled(self) -> None:
        with self._lock:
            self._screen = None
            self.ui.hide_overlay()
            if self._pending:  # "Add another" was cancelled: keep the earlier shots
                self._show_panel()

    # ---------- panel ----------

    def panel_state(self) -> dict:
        p = self._pending or {"kind": "link"}
        capture_type = {"shots": "screenshot", "text": "text", "link": "url"}[p["kind"]]
        try:
            vault = settings.pick_vault(None)
        except ops.OpsError:
            vault = ""
        return {"kind": p["kind"], "text": p.get("text", "")[:PREVIEW_CHARS], "chars": len(p.get("text", "")),
                "shots": [region.data_url(Image.open(io.BytesIO(s)), 700) for s in p.get("shots", [])],
                "vaults": [v["name"] for v in ops.known_vaults()], "vault": vault,
                "styles": list(settings.TEMPLATE_NAMES), "style": settings.default_template(capture_type)}

    def style_for(self, link: str) -> str:
        try:
            return settings.default_template(dispatch.detect(link))
        except dispatch.ExtractError:
            return settings.default_template("url")

    def cancel(self) -> None:
        with self._lock:
            self._pending = None
            self.ui.hide_panel()

    def send(self, vault: str, style: str, instructions: str = "", link: str = "") -> str | None:
        """Queue the capture. Returns an error to show in the panel, or None."""
        with self._lock:
            p = self._pending
            if not p:
                return "There is nothing to send."
            try:
                settings.pick_vault(vault or None)  # check before saving anything
                if p["kind"] == "shots":
                    ref = intake.save_shots(self.store, p["shots"])
                elif p["kind"] == "text":
                    ref = intake.save_text(self.store, p["text"])
                else:
                    ref = link.strip().strip('"')
                    if not dispatch.is_link_or_file(ref):
                        return "Enter a web link that starts with http, or the full path of a file."
                job = pipeline.create(self.store, ref, vault or None, style, instructions.strip())
            except (ops.OpsError, dispatch.ExtractError, OSError) as e:
                return str(e)
            self._pending = None
            self.ui.hide_panel()
        self.worker.submit(job["id"])
        return None

    # ---------- jobs ----------

    def job_done(self, job: dict) -> None:
        if job["status"] == "failed":
            self.notify("A capture needs attention", f"{job['error']} Retry it from the tray menu.")
        else:
            self.notify("Ready to review", f"{pipeline.summary_of(job)['title']} is in the {job['vault']} Inbox. Click the tray icon to review it.")

    def retry_failed(self) -> None:
        for job in self.store.with_status("failed"):
            self.store.update(job["id"], status="captured", error=None)
            self.worker.submit(job["id"])
