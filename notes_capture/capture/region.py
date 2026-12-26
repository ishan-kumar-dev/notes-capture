"""Screen grabs and region cropping. Everything here is in physical pixels unless it says otherwise."""

from __future__ import annotations

import base64
import io

from PIL import Image, ImageDraw, ImageFont, ImageGrab

MIN_SIDE = 8  # smaller selections are accidental clicks
LABEL_FONT = ImageFont.load_default(24)


def grab_screen() -> Image.Image:
    return ImageGrab.grab()  # the primary screen


def pixels(image: Image.Image, rect: dict, view_width: float) -> tuple[int, int, int, int] | None:
    """`rect` (x, y, w, h in the overlay's CSS pixels) in real pixels, or None if the selection is too small."""
    scale = image.width / view_width  # covers display scaling such as 150%
    left, top = max(0, round(rect["x"] * scale)), max(0, round(rect["y"] * scale))
    right = min(image.width, round((rect["x"] + rect["w"]) * scale))
    bottom = min(image.height, round((rect["y"] + rect["h"]) * scale))
    if right - left < MIN_SIDE or bottom - top < MIN_SIDE:
        return None
    return left, top, right, bottom


def crop(image: Image.Image, rect: dict, view_width: float) -> bytes | None:
    """PNG of `rect`, or None if the selection is too small."""
    box = pixels(image, rect, view_width)
    if box is None:
        return None
    out = io.BytesIO()
    image.crop(box).convert("RGB").save(out, "PNG")
    return out.getvalue()


def cover(image: Image.Image, areas: list[tuple[tuple[int, int, int, int], str]]) -> Image.Image:
    """Paint over blocked areas, so their content is never shown, saved or sent. Returns a mask of what was covered."""
    mask, draw = Image.new("L", image.size, 0), ImageDraw.Draw(image)
    for box, why in areas:
        image.paste("#2b2d31", box)
        mask.paste(255, box)
        label = f"Blocked: {why}"
        if draw.textlength(label, LABEL_FONT) + 32 < box[2] - box[0] and box[3] - box[1] > 60:
            draw.text((box[0] + 16, box[1] + 16), label, "#c8ccd2", LABEL_FONT)
    return mask


def data_url(image: Image.Image, max_width: int | None = None, quality: int = 85) -> str:
    image = image.convert("RGB")
    if max_width and image.width > max_width:
        image.thumbnail((max_width, max_width * 4))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()
