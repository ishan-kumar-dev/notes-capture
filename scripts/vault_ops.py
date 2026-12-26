"""Vault operations for the Notes Capture prototype.

The code now lives in notes_capture/vault/ops.py; this file keeps the
`python scripts/vault_ops.py <command>` entry point the skills use.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.vault.ops import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
