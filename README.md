# Notes Capture

A Windows app that captures a screenshot, selected text, a web page, a PDF, a YouTube link or a video file, summarizes it with Claude, and files the note into your Obsidian vault after you review it.

## Install
1. Download `NotesCaptureSetup-1.0.0.exe` from the Releases page and run it. It needs no admin rights.
2. The installer isn't signed, so Windows may show a warning. Choose **More info**, then **Run anyway**.

You also need:
- 64-bit Windows 10 or 11, and [Obsidian](https://obsidian.md)
- [Claude Code](https://claude.com/claude-code), signed in with your own paid Claude plan
- For videos and YouTube links: `winget install Gyan.FFmpeg` and `winget install yt-dlp.yt-dlp`

The app's setup screen shows what is missing.

## Use
| Shortcut | Action |
|---|---|
| Ctrl+Alt+N | Capture part of the screen |
| Ctrl+Alt+T | Capture selected text |
| Ctrl+Alt+F | Add a file or link |

Click the purple tray icon to review, file or undo a note.

## Your data
- What you capture is sent to Claude through your own Claude Code sign-in. The app has no server of its own.
- Settings, captures and undo history stay on your computer in `~/.notes-capture`. Notes go into your own vaults.
- Uninstalling keeps your notes and settings.

## Build from source
Needs Python 3.13 and Inno Setup 6.

```powershell
powershell -ExecutionPolicy Bypass -File packaging/build.ps1
python -m unittest discover -s tests
```
