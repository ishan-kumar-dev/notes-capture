# PyInstaller recipe for the installed app: one folder, no console window.
# Built by packaging/build.ps1. ENTRY can name another start script for testing.
import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH).parent
entry = os.environ.get("NOTES_CAPTURE_ENTRY", str(root / "start_app.pyw"))
name = os.environ.get("NOTES_CAPTURE_EXE", "NotesCapture")

a = Analysis(
    [entry],
    pathex=[str(root)],
    datas=[(str(root / "notes_capture" / "ui" / "*.html"), "notes_capture/ui"), (str(root / "templates" / "*.md"), "templates"),
           *collect_data_files("trafilatura")],
    hiddenimports=["pystray._win32", "webview.platforms.edgechromium", "webview.platforms.winforms"],
    excludes=["anthropic", "keyring", "tkinter", "unittest.mock", "pytest"],  # the paid API isn't part of the app
)
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=name, console=False, icon=str(root / "build" / "NotesCapture.ico"))
COLLECT(exe, a.binaries, a.datas, name=name)
