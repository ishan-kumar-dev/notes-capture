"""The readable text of a web page."""

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
import warnings
from pathlib import Path

from notes_capture.extract import pdf

MAX_BYTES, MIN_CHARS, TIMEOUT = 20_000_000, 200, 30
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; article reader)", "Accept": "text/html,application/pdf,text/plain"}


class ArticleError(Exception):
    pass


def fetch(url: str) -> tuple[bytes, str]:
    """(body, content type)"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=TIMEOUT) as r:
            body = r.read(MAX_BYTES + 1)
            kind = r.headers.get_content_type()
    except urllib.error.HTTPError as e:
        raise ArticleError(f"The site refused the page (error {e.code}). Open it and capture the text instead.") from e
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ArticleError(f"Couldn't open the page: {e}") from e
    if len(body) > MAX_BYTES:
        raise ArticleError("The page is larger than 20 MB.")
    return body, kind


def extract_article(url: str, work_dir: Path) -> dict:
    body, kind = fetch(url)
    if kind == "application/pdf" or body[:5] == b"%PDF-":
        work_dir.mkdir(parents=True, exist_ok=True)
        path = work_dir / "download.pdf"
        path.write_bytes(body)
        out = pdf.extract_pdf(path)
        return out | {"title": url.rsplit("/", 1)[-1] or url} if out["title"] == "download" else out
    if kind == "text/plain":
        text, title = body.decode("utf-8", errors="replace"), url
    elif kind in ("text/html", "application/xhtml+xml"):
        with warnings.catch_warnings():  # urllib3 warns about a missing proxy package that isn't used here
            warnings.simplefilter("ignore")
            import trafilatura
        text = trafilatura.extract(body, url=url, output_format="markdown", include_comments=False,
                                   include_tables=True, include_formatting=True) or ""
        meta = trafilatura.extract_metadata(body, default_url=url)
        title = (meta.title if meta else None) or url
    else:
        raise ArticleError(f"That link is a {kind} file, which can't be read as a page.")
    if len(text) < MIN_CHARS:
        raise ArticleError("Couldn't find readable text on that page (it may need a sign-in). "
                           "Open it, select the text and capture that instead.")
    return {"title": title, "text": text}
