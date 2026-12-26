"""Claude clients. The engine only needs one call: content in, JSON of a fixed shape out.

Claude never writes files; it only returns proposals that the vault layer checks and writes.
"""

from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
from typing import Protocol

from notes_capture.config import settings

IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}


class AIError(Exception):
    """Claude could not produce a usable answer (refusal, cut off, bad JSON, API error)."""


class Client(Protocol):
    def complete_json(self, task: str, system: str, content: list[dict], schema: dict) -> dict: ...


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def image_block(path: Path) -> dict:
    media_type = mimetypes.guess_type(str(path))[0]
    if media_type == "image/jpg":
        media_type = "image/jpeg"
    if media_type not in IMAGE_TYPES:
        raise AIError(f"Unsupported image type for {path.name}: {media_type}")
    data = base64.standard_b64encode(Path(path).read_bytes()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}


class AnthropicClient:
    """Structured-output requests to the Claude API, streamed so long sources don't time out."""

    EFFORT = {"summarize": "high", "verify": "high", "route": "medium"}

    def __init__(self, model: str | None = None):
        import anthropic  # imported here so the rest of the engine works without the SDK

        self._anthropic = anthropic
        key = settings.api_key()
        self._client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
        self.model = model or settings.model()

    def complete_json(self, task: str, system: str, content: list[dict], schema: dict) -> dict:
        a = self._anthropic
        try:
            with self._client.beta.messages.stream(
                model=self.model,
                max_tokens=64000,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": self.EFFORT.get(task, "high"),
                               "format": {"type": "json_schema", "schema": schema}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                response = stream.get_final_message()
        except a.AuthenticationError as e:
            raise AIError("Claude API sign-in failed: store a key with `python -m notes_capture set-key` "
                          "or set ANTHROPIC_API_KEY.") from e
        except a.RateLimitError as e:
            raise AIError("Claude API rate limit reached; run `retry` later.") from e
        except a.APIStatusError as e:
            raise AIError(f"Claude API error {e.status_code}: {e.message}") from e
        except a.APIConnectionError as e:
            raise AIError("Can't reach the Claude API (no internet?); run `retry` when back online.") from e

        if response.stop_reason == "refusal":
            raise AIError("Claude declined to process this source.")
        if response.stop_reason == "max_tokens":
            raise AIError("Claude's answer was cut off (too long).")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise AIError("Claude returned no text.")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise AIError(f"Claude returned invalid JSON: {e}") from e


class FakeClient:
    """Replays canned answers by task name; records every call. For tests and offline runs."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls: list[dict] = []

    def complete_json(self, task: str, system: str, content: list[dict], schema: dict) -> dict:
        self.calls.append({"task": task, "system": system, "content": content, "schema": schema})
        answer = self.answers[task]
        if isinstance(answer, Exception):
            raise answer
        return json.loads(json.dumps(answer(content) if callable(answer) else answer))
