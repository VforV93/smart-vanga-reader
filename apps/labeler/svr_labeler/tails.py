"""Find balloon tails with one enlarged crop per panel.

A tail is about 14 pixels wide on an 800 pixel page. Asked for with everything else on
the whole page, Claude placed 5 of 33 reviewed tails; with these crops, 28. Only tails
are asked for this way: enlarging the page made characters and faces worse.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from PIL import Image

from svr.core.geometry import iou
from svr.core.schema import Box
from svr_labeler.claude import Ask, parse_boxes
from svr_labeler.imaging import prepare
from svr_labeler.prompt import build_prompt, response_schema

TAIL_INSTRUCTIONS = """\
You are annotating a manga page to train an object detector. Find every speech balloon tail.

- tail: the small pointed spike where a balloon's outline leaves its round or straight \
edge and points towards the speaker. It is usually tiny compared with the balloon and can \
be on any side, including the left or right edge. Follow each balloon's outline all the \
way round to find it. Box only the spike, from where it leaves the outline to its tip: \
not the balloon, not the speaker, not the lettering.

Balloons with a sound word inside can have a tail too. Many balloons and all narration \
boxes have none: do not guess one. The spikes of a jagged shouting balloon are not tails, \
except one that is clearly longer and points at the speaker."""

# Stored with the answer, so tails found with older wording are looked for again.
TAIL_PROMPT_ID = hashlib.sha256(TAIL_INSTRUCTIONS.encode()).hexdigest()[:8]

_ENLARGE = 4
_MARGIN = 1 / 80  # of the page width, for balloons that poke out of their panel
_DUPLICATE_IOU = 0.3  # neighbouring crops overlap, so one tail can be found twice
_PARALLEL = 4

XYXY = tuple[float, float, float, float]


@dataclass(frozen=True)
class TailSearch:
    boxes: list[Box]
    input_tokens: int
    output_tokens: int
    seconds: float


def find_tails(
    ask: Ask, image: Image.Image, panels: Sequence[XYXY], *, model: str, effort: str
) -> TailSearch:
    """Ask about each panel on its own, or about the whole page if it has no panels."""
    margin = round(image.width * _MARGIN)
    crops = [
        (
            int(max(0, x1 - margin)),
            int(max(0, y1 - margin)),
            int(min(image.width, x2 + margin)),
            int(min(image.height, y2 + margin)),
        )
        for x1, y1, x2, y2 in panels
    ] or [(0, 0, image.width, image.height)]
    rgb = image.convert("RGB")

    def look(area: tuple[int, int, int, int]):
        crop = rgb.crop(area)
        data, width, height = prepare(crop, enlarge=_ENLARGE)
        prompt = build_prompt(TAIL_INSTRUCTIONS, ("tail",), width, height)
        answer = ask(data, prompt, response_schema(("tail",)), model, effort)
        boxes, _, _ = parse_boxes(answer.data, ("tail",), (width, height), crop.size)
        left, top = area[:2]
        return answer, [
            Box("tail", (x1 + left, y1 + top, x2 + left, y2 + top))
            for x1, y1, x2, y2 in (box.xyxy for box in boxes)
        ]

    started = time.monotonic()
    with ThreadPoolExecutor(_PARALLEL) as pool:
        results = list(pool.map(look, crops))
    tails: list[Box] = []
    for _, boxes in results:
        for box in boxes:
            if all(iou(box.xyxy, kept.xyxy) < _DUPLICATE_IOU for kept in tails):
                tails.append(box)
    return TailSearch(
        boxes=tails,
        input_tokens=sum(answer.input_tokens for answer, _ in results),
        output_tokens=sum(answer.output_tokens for answer, _ in results),
        seconds=time.monotonic() - started,
    )
