"""One page in, labelled boxes out, through Claude Code on the owner's subscription.

Runs ``claude -p`` instead of calling the API, so pages count against the plan's limits
and nothing is billed per page.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PIL import Image

from svr.core.schema import Annotation, Box
from svr_labeler.imaging import prepare
from svr_labeler.masks import Polygon
from svr_labeler.prompt import build_prompt, response_schema

MODELS: tuple[str, ...] = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-fable-5-2")
EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

_TIMEOUT_SECONDS = 600


class LabelerError(RuntimeError):
    """A failure worth showing to the user as it is."""


class PlanLimitReached(LabelerError):
    """The plan refuses more work until ``resets_at`` (Unix seconds)."""

    def __init__(self, message: str, resets_at: float) -> None:
        super().__init__(message)
        self.resets_at = resets_at


@dataclass(frozen=True)
class PlanWindow:
    """How full one of the plan's limits is, as Claude Code reports it."""

    used: float  # 0 to 1
    resets_at: float


@dataclass(frozen=True)
class Answer:
    data: dict
    input_tokens: int
    output_tokens: int
    plan: tuple[PlanWindow, ...]


@dataclass(frozen=True)
class Detection:
    annotation: Annotation
    polygons: list[Polygon | None]  # one per box; only panels have one
    input_tokens: int
    output_tokens: int
    seconds: float
    dropped: int  # shapes Claude returned that were not usable


# (image as base64 JPEG, prompt, schema, model, effort) -> answer
Ask = Callable[[str, str, dict, str, str], Answer]


def plan_environment() -> dict[str, str]:
    """This process's environment without anything that overrides the plan login.

    ``claude -p`` prefers ``ANTHROPIC_API_KEY`` and ``ANTHROPIC_AUTH_TOKEN`` over the
    subscription, which would quietly bill the API.
    """
    return {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}


def ask_claude_code(image: str, prompt: str, schema: dict, model: str, effort: str) -> Answer:
    """Ask once, with no tools, no project context and nothing saved to the history."""
    claude = shutil.which("claude")
    if claude is None:
        raise LabelerError("Claude Code is not installed, or `claude` is not on the PATH.")
    # The image travels inline. Letting Claude open a file would need the Read tool, and
    # any resize on the way would shift every coordinate.
    source = {"type": "base64", "media_type": "image/jpeg", "data": image}
    content = [{"type": "image", "source": source}, {"type": "text", "text": prompt}]
    message = {"type": "user", "message": {"role": "user", "content": content}}
    command = [
        claude, "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json", "--verbose",
        "--model", model,
        "--effort", effort,
        "--json-schema", json.dumps(schema),
        "--system-prompt", "You annotate manga pages for an object detector.",
        # Not --bare: that mode ignores the subscription login.
        "--safe-mode", "--strict-mcp-config", "--tools", "",
        "--permission-mode", "dontAsk",
        "--no-session-persistence",
    ]  # fmt: skip
    with tempfile.TemporaryDirectory() as empty:
        try:
            run = subprocess.run(
                command,
                input=json.dumps(message) + "\n",
                cwd=empty,
                env=plan_environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise LabelerError("Claude Code took too long to answer.") from exc
    return read_result(run.stdout, run.stderr)


def read_result(stdout: str, stderr: str) -> Answer:
    """The final ``result`` event. Login and limit errors arrive there too."""
    events = [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is None:
        raise LabelerError(f"Claude Code failed: {stderr.strip() or 'no answer'}")
    limits = next(
        (e["rate_limit_info"] for e in reversed(events) if e.get("type") == "rate_limit_event"),
        {},
    )
    if result.get("is_error"):
        reason = str(result.get("result") or result.get("subtype"))
        if "authenticate" in reason.lower() or "login" in reason.lower():
            raise LabelerError(
                f"Claude Code is not signed in ({reason}). Run `claude auth login` in a "
                "terminal with your subscription account, then try again."
            )
        if limits.get("status") == "rejected":
            raise PlanLimitReached(f"Claude Code: {reason}", limits["resetsAt"])
        raise LabelerError(f"Claude Code: {reason}")
    data = result.get("structured_output")
    if not isinstance(data, dict):
        raise LabelerError("Claude answered without usable boxes. Try the page again.")
    usage = result["usage"]
    read = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    return Answer(
        data, sum(usage.get(k) or 0 for k in read), usage["output_tokens"], _plan_windows(limits)
    )


def _plan_windows(limits: dict) -> tuple[PlanWindow, ...]:
    """The 5-hour and weekly limits, then any narrower one, such as for one model."""
    windows = [
        PlanWindow(w["utilization"], w["resetsAt"])
        for w in limits.get("unifiedWindows", {}).values()
    ]
    scopes = limits.get("usageScopes", {}).get("others", {}).values()
    return (*windows, *(PlanWindow(s["utilization"], s["resets_at"]) for s in scopes))


def parse_boxes(
    raw: dict, classes: Sequence[str], sent: tuple[int, int], page: tuple[int, int]
) -> tuple[list[Box], list[Polygon | None], int]:
    """Convert Claude's lists to page pixels; count the unusable ones.

    Panels arrive as corner points and keep them as a polygon beside their bounding box.
    """
    scale_x, scale_y = page[0] / sent[0], page[1] / sent[1]
    boxes: list[Box] = []
    polygons: list[Polygon | None] = []
    dropped = 0
    for cls in classes:
        for coords in raw[cls]:
            count = len(coords)
            if (count < 6 or count % 2) if cls == "panel" else count != 4:
                dropped += 1
                continue
            xs = [min(max(0.0, x * scale_x), float(page[0])) for x in coords[::2]]
            ys = [min(max(0.0, y * scale_y), float(page[1])) for y in coords[1::2]]
            if cls == "panel":
                x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
            else:
                (x1, x2), (y1, y2) = xs, ys
            if x2 <= x1 or y2 <= y1:
                dropped += 1
                continue
            boxes.append(Box(cls=cls, xyxy=(x1, y1, x2, y2)))
            corners = [[x, y] for x, y in zip(xs, ys, strict=True)]
            polygons.append(corners if cls == "panel" else None)
    return boxes, polygons, dropped


def detect(
    ask: Ask,
    image: Image.Image,
    name: str,
    *,
    classes: Sequence[str],
    instructions: str,
    model: str,
    effort: str,
) -> Detection:
    """Label one page. ``name`` becomes the annotation's image name."""
    data, width, height = prepare(image)
    started = time.monotonic()
    answer = ask(
        data,
        build_prompt(instructions, classes, width, height),
        response_schema(classes),
        model,
        effort,
    )
    boxes, polygons, dropped = parse_boxes(answer.data, classes, (width, height), image.size)
    return Detection(
        annotation=Annotation(
            image=name,
            width=image.width,
            height=image.height,
            boxes=boxes,
            flags=frozenset({"pseudo_labeled"}),
        ),
        polygons=polygons,
        input_tokens=answer.input_tokens,
        output_tokens=answer.output_tokens,
        seconds=time.monotonic() - started,
        dropped=dropped,
    )
