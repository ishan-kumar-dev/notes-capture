"""Starts the capture app without a console window. Says so if it can't start, instead of closing silently."""

try:
    from notes_capture.app.main import main
except Exception as e:
    import ctypes
    ctypes.windll.user32.MessageBoxW(
        None, f"Notes Capture couldn't start, because part of it isn't installed.\n\n{type(e).__name__}: {e}",
        "Notes Capture", 0x10)
else:
    main()
