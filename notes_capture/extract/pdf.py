"""Text from a PDF, page by page, so points can cite "p. 4"."""

from __future__ import annotations

from pathlib import Path

MAX_BYTES, MAX_CHARS, MIN_CHARS = 100_000_000, 2_000_000, 40


class PdfError(Exception):
    pass


def extract_pdf(path: Path) -> dict:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError
    if path.stat().st_size > MAX_BYTES:
        raise PdfError(f"{path.name} is larger than 100 MB.")
    try:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise PdfError(f"{path.name} is password protected.")
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        title = str((reader.metadata or {}).get("/Title") or "").strip()
    except PdfError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as e:
        raise PdfError(f"Couldn't read {path.name}: {e}") from e
    total = sum(map(len, pages))
    if total < MIN_CHARS:
        raise PdfError(f"{path.name} has no readable text (it may be a scan). Capture its pages as screenshots instead.")
    if total > MAX_CHARS:
        raise PdfError(f"{path.name} has too much text for one note. Split it into parts first.")
    text = "\n\n".join(f"## p. {n}\n{t or '[unclear: no readable text on this page]'}" for n, t in enumerate(pages, 1))
    return {"title": title or path.stem, "text": text}
