"""What Claude is asked for: the classes, the instructions and the response schema.

The definitions follow the conventions of the hand labels in
``data/labels/mha/chapter-1``. If they drift apart, the score measures the wording
of the prompt rather than how well Claude sees the page. One known gap: sound words
inside balloons are sfx here, while the hand labels of page 015 still call them text.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

# ``balloon`` is the fine-tune vocabulary (svr.core.schema): speech and thought
# balloons and narration boxes together, which is also what magi_v2_ultra trains on.
CLASSES: tuple[str, ...] = ("panel", "balloon", "text", "sfx", "character", "face", "tail")

DEFAULT_INSTRUCTIONS = """\
You are annotating a manga page to train an object detector. Find every instance of \
each class below and mark it tightly.

- panel: one comic panel, given by its corner points along its border. Many panels are \
not rectangles: follow slanted borders exactly instead of squaring them off. Where a \
balloon or a figure covers the border or a corner, continue the border line underneath. \
If the art has no border, outline the area the panel occupies. A full-page illustration \
is one panel.
- balloon: the outline of a speech balloon, a thought balloon or a narration box. Box \
the whole container without its tail. Balloons that merge but have separate lobes get \
one box each. Lettering placed straight on the art has no balloon.
- text: one block of dialogue, narration or caption lettering, boxed tightly around \
the letters only. Text inside a balloon gets its own text box as well as the balloon \
box. Leave out sound effects.
- sfx: one sound effect or onomatopoeia, in any script, wherever it is drawn. A sound \
word inside a balloon is still sfx, not text; its balloon gets a balloon box as usual. \
Box each separate effect once.
- character: the visible part of one person or creature inside one panel, including \
hair, clothes and limbs. Find everyone, not only the people who matter to the scene: \
include crowds, passers-by and people who are partly hidden, cropped by the panel, seen \
from behind or small in the background, as long as they can be told apart. The same \
person in two panels gets two boxes.
- face: the face of a character, from hairline to chin and ear to ear. Skip heads seen \
from behind.
- tail: the pointed part of a speech balloon that leads to the speaker.

Work panel by panel in reading order so nothing is missed, then check the small and \
partly hidden items again. Do not box the same item twice. Return an empty list for a \
class that is not on the page."""


def build_prompt(instructions: str, classes: Sequence[str], width: int, height: int) -> str:
    """Add the parts the user should not have to keep in sync by hand.

    Absolute pixels of the image as sent: Claude is measurably worse at normalised
    coordinates, and says so in its own docs.
    """
    corners = (
        "\nGive every panel as its corners, [x1, y1, x2, y2, x3, y3, x4, y4], clockwise from "
        "the top-left corner. Use more points only for a panel with more than four corners."
        if "panel" in classes
        else ""
    )
    return (
        f"{instructions.strip()}\n\n"
        f"Return only these classes: {', '.join(classes)}.\n"
        f"The image is {width} pixels wide and {height} pixels high. Use absolute pixel "
        "coordinates of this image. Give every box as [x1, y1, x2, y2], where (x1, y1) is "
        f"the top-left corner and (x2, y2) the bottom-right corner.{corners}"
    )


def response_schema(classes: Sequence[str]) -> dict:
    """One required list of number lists per class.

    The schema cannot express how many numbers each one needs, so
    :func:`svr_labeler.claude.parse_boxes` checks that.
    """
    boxes = {
        "type": "array",
        "items": {"type": "array", "items": {"type": "integer"}},
    }
    return {
        "type": "object",
        "properties": {cls: boxes for cls in classes},
        "required": list(classes),
        "additionalProperties": False,
    }


def prompt_id(instructions: str, classes: Sequence[str]) -> str:
    """Short hash of everything asked for, so answers to different prompts stay apart."""
    asked = [build_prompt(instructions, classes, 0, 0), response_schema(classes)]
    return hashlib.sha256(json.dumps(asked).encode()).hexdigest()[:8]
