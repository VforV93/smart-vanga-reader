"""Resize a page to exactly what Claude will see.

Claude scales large images down before looking at them and answers in pixels of the
scaled image. Doing the same resize first means the coordinates belong to an image we
hold, and mapping them back is one multiplication.
"""

from __future__ import annotations

import base64
import io
import math

from PIL import Image

# Limits of the high-resolution tier (Claude 4.7 and later), which covers every model
# in svr_labeler.claude.MODELS.
MAX_EDGE = 2576
MAX_TOKENS = 4784
_PATCH = 28


def _fits(width: int, height: int) -> bool:
    cols, rows = math.ceil(width / _PATCH), math.ceil(height / _PATCH)
    return max(cols, rows) * _PATCH <= MAX_EDGE and cols * rows <= MAX_TOKENS


def resized_size(width: int, height: int) -> tuple[int, int]:
    """Largest size with the same aspect ratio that Claude accepts unscaled.

    Port of the reference implementation in Anthropic's coordinates guide.
    """
    if _fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width)
        return w, h
    ratio = width / height
    low, high = 1, width
    while low + 1 < high:
        mid = (low + high) // 2
        if _fits(mid, max(round(mid / ratio), 1)):
            low = mid
        else:
            high = mid
    return low, max(round(low / ratio), 1)


def prepare(image: Image.Image, enlarge: int = 1) -> tuple[str, int, int]:
    """Return ``(base64 JPEG, width, height)`` of the image as Claude will see it.

    ``enlarge`` is how much to scale up, as far as Claude's size limits allow.
    """
    width, height = resized_size(image.width * enlarge, image.height * enlarge)
    page = image.convert("RGB")
    if page.size != (width, height):
        page = page.resize((width, height), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    page.save(buffer, format="JPEG", quality=95)
    return base64.b64encode(buffer.getvalue()).decode(), width, height
