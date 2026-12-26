"""Notes Capture engine: capture, extract, summarize, verify, stage, route, preview, file."""

import subprocess

__version__ = "1.0.0"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashes when the app runs under pythonw
