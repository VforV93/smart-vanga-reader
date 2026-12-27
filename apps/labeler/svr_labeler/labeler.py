"""The operations the page and the command line share.

Every answer is written to disk as soon as it arrives, because each one used up
part of the plan's limits. That also makes an interrupted run resumable.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from svr.core.schema import Annotation, Box, load_dir, load_predictions
from svr.detect.io import annotation_to_json
from svr_labeler.claude import Ask, ask_claude_code, detect
from svr_labeler.config import LabelerSettings
from svr_labeler.masks import BalloonSegmenter
from svr_labeler.prompt import prompt_id
from svr_labeler.review import suggest
from svr_labeler.scoring import compare
from svr_labeler.tails import TAIL_PROMPT_ID, find_tails

_IMAGE_SUFFIXES = {".webp", ".png", ".jpg", ".jpeg"}


@dataclass(frozen=True)
class Options:
    """What a labelling request depends on."""

    model: str
    effort: str
    classes: Sequence[str]
    instructions: str
    outlines: bool
    find_tails: bool  # a second request per panel, see svr_labeler.tails

    def run_name(self) -> str:
        """Folder name for an eval run.

        Includes a hash of the prompt and classes, so results from two prompts are
        never mixed in one score. Outlines and the tail search add to a saved answer
        without changing it, so they are left out.
        """
        return f"{self.model}_{self.effort}_{prompt_id(self.instructions, self.classes)}"


class Labeler:
    def __init__(
        self,
        settings: LabelerSettings,
        segmenter: BalloonSegmenter,
        ask: Ask = ask_claude_code,
    ) -> None:
        self._settings = settings
        self._segmenter = segmenter
        self._ask = ask
        self._originals = load_dir(settings.eval_labels_dir, kind="labelme")
        # What pages are scored against: the reviewed labels once a page is finished.
        self.truth = dict(self._originals)
        self.reviewed: set[str] = set()
        for name in self._originals:
            path = self._review_path(name)
            if path.exists() and json.loads(path.read_text())["done"]:
                self.truth[name] = load_predictions(path)
                self.reviewed.add(name)
        # The rest of the chapter, for training. Kept out of ``truth``: these are never
        # scored, and the hand-labelled pages never become training data.
        self.new_pages: dict[str, Annotation] = {}
        for path in sorted(settings.eval_pages_dir.iterdir()):
            if path.suffix.lower() in _IMAGE_SUFFIXES and path.name not in self._originals:
                with Image.open(path) as image:
                    self.new_pages[path.name] = Annotation(path.name, *image.size, [])
                review = self._review_path(path.name)
                if review.exists() and json.loads(review.read_text())["done"]:
                    self.reviewed.add(path.name)

    def page_path(self, name: str) -> Path:
        """Path of a page of the chapter. ``KeyError`` for any other name."""
        return self._settings.eval_pages_dir / self._blank(name).image

    def labels(self, name: str) -> Annotation:
        """The labels to show for a page; a new page has none until it is reviewed."""
        if name in self.truth:
            return self.truth[name]
        path = self._review_path(name)
        return load_predictions(path) if path.exists() else self.new_pages[name]

    def run_dir(self, options: Options) -> Path:
        root = self._settings.predictions_dir / "claude" / options.run_name()
        return root / self._settings.eval_labels_dir.name

    def label_file(self, image: Image.Image, filename: str, options: Options) -> dict:
        """Label a page and store it in the ``images/`` + ``labels/`` training layout."""
        rgb = image.convert("RGB")
        # Pages from different chapters share names like 004.jpg.
        digest = hashlib.sha256(rgb.tobytes()).hexdigest()[:8]
        stem = re.sub(r"[^\w.-]+", "_", Path(filename).stem)
        name = f"{stem}-{digest}.png"

        images = self._settings.output_dir / "images"
        images.mkdir(parents=True, exist_ok=True)
        rgb.save(images / name)
        return self.label_into(rgb, name, self._settings.output_dir / "labels", options, force=True)

    def label_page(self, name: str, options: Options, *, force: bool = False) -> dict:
        """Label one page of the chapter, reusing the saved answer unless ``force``."""
        run_dir = self.run_dir(options)
        page = self.label_into(
            Image.open(self.page_path(name)), name, run_dir, options, force=force
        )
        if not page["reused"]:
            settings = {
                "model": options.model,
                "effort": options.effort,
                "classes": list(options.classes),
                "instructions": options.instructions,
            }
            (run_dir.parent / "run.json").write_text(json.dumps(settings, indent=2))
        return page

    def label_into(
        self, image: Image.Image, name: str, folder: Path, options: Options, *, force: bool = False
    ) -> dict:
        """Label a page into ``folder``, asking only for what a saved answer lacks."""
        saved = folder / f"{Path(name).stem}.json"
        if saved.exists() and not force:
            page = _load_answer(saved)
            result = {**page, "saved_to": str(saved), "reused": True}
            has_outlines = any("polygon" in b for b in page["boxes"] if b["cls"] == "balloon")
            if options.outlines and not has_outlines:
                self._add_outlines(page, image)
                self._save(page, folder)
        else:
            page = self._label(image, name, options)
            # Before looking for tails, so reaching the plan's limit there does not lose it.
            result = self._save(page, folder)
        if self._needs_tails(page, options):
            panels = [box for box in page["boxes"] if box["cls"] == "panel"]
            self._add_tails(page, image, panels, options)
            result = self._save(page, folder)
        return result

    def tails_into(
        self, image: Image.Image, labels: Annotation, folder: Path, options: Options
    ) -> dict:
        """Save only a page's tails, searching the panels its own labels already have.

        For a corpus with good labels for everything else: the result is an overlay to
        train on beside it, and the corpus itself is not touched.
        """
        page = annotation_to_json(
            Annotation(
                labels.image, labels.width, labels.height, [], frozenset({"pseudo_labeled"})
            )
        )
        panels = [{"xyxy": box.xyxy} for box in labels.boxes if box.cls == "panel"]
        self._add_tails(page, image, panels, options)
        return self._save(page, folder)

    def is_labelled(self, name: str, folder: Path, options: Options) -> bool:
        """Whether ``folder`` holds a complete answer for a page."""
        saved = folder / f"{Path(name).stem}.json"
        return saved.exists() and not self._needs_tails(_load_answer(saved), options)

    def export_new_pages(self, out: Path, prefix: str, skip: set[str], options: Options) -> int:
        """Copy the chapter's new pages into a corpus; a finished review wins over Claude."""
        count = 0
        for name in self.new_pages:
            stem = Path(name).stem
            path = self.run_dir(options) / f"{stem}.json"
            if stem in skip or (name not in self.reviewed and not path.exists()):
                continue
            reviewed = name in self.reviewed
            page = (
                json.loads(self._review_path(name).read_text()) if reviewed else _load_answer(path)
            )
            image = f"{prefix}__{name}"
            self._save({**page, "image": image}, out / "labels")
            link(self.page_path(name), out / "images" / image)
            count += 1
        return count

    def saved_page(self, name: str, options: Options) -> dict | None:
        """The answer already on disk for a page, without asking Claude.

        Prefers these exact settings, then the newest run with any. The page forgets
        everything on a reload, so this is what brings earlier answers back.
        """
        for run_dir in [self.run_dir(options), *self._runs()]:
            path = run_dir / f"{Path(name).stem}.json"
            if path.exists():
                current = run_dir == self.run_dir(options)
                page = _load_answer(path)
                return {**page, "saved_to": str(path), "reused": True, "current": current}
        return None

    def saved_scores(self) -> dict | None:
        """Scores of the newest run that covers every hand-labelled page."""
        for run_dir in self._runs():
            scores = self._score_run(run_dir)
            if scores["pages"] == len(self.truth):
                return scores
        return None

    def scores(self, options: Options) -> dict:
        return self._score_run(self.run_dir(options))

    def review(self, name: str, options: Options) -> dict:
        """Labels of a page as they stand, plus what Claude found that they lack."""
        path = self._review_path(name)
        saved = json.loads(path.read_text()) if path.exists() else None
        labels = load_predictions(path) if saved else self._blank(name)
        rejected = [Box(r["cls"], tuple(r["xyxy"])) for r in saved["rejected"]] if saved else []

        page = self.saved_page(name, options)
        suggestions = []
        if page is not None:
            # Built here rather than with load_predictions to keep positions aligned
            # with ``page["boxes"]``, which carries the outlines.
            boxes = [Box(b["cls"], tuple(b["xyxy"])) for b in page["boxes"]]
            found = Annotation(labels.image, labels.width, labels.height, boxes)
            for s in suggest(labels, found, rejected):
                raw = page["boxes"][s.index]
                polygon = {"polygon": raw["polygon"]} if "polygon" in raw else {}
                suggestions.append(
                    {"cls": s.box.cls, "xyxy": s.box.xyxy, "replaces": s.replaces, **polygon}
                )
        return {
            "labels": saved["boxes"] if saved else annotation_to_json(labels)["boxes"],
            "suggestions": suggestions,
            "rejected": saved["rejected"] if saved else [],
            "done": bool(saved and saved["done"]),
            "has_claude": page is not None,
        }

    def waiting(self, options: Options) -> dict[str, dict[str, int]]:
        """How many suggestions of each class every page still has."""
        return {
            name: Counter(s["cls"] for s in self.review(name, options)["suggestions"])
            for name in [*self._originals, *self.new_pages]
        }

    def save_review(
        self, name: str, labels: Sequence[dict], rejected: Sequence[dict], *, done: bool
    ) -> None:
        """Store a review, finished or not. Only finished test pages are used for scoring."""
        original = self._blank(name)
        annotation = Annotation(
            image=original.image,
            width=original.width,
            height=original.height,
            boxes=[Box(b["cls"], tuple(b["xyxy"])) for b in labels],
            flags=original.flags,
        )
        page = annotation_to_json(annotation)
        for box, label in zip(page["boxes"], labels, strict=True):
            if label.get("polygon"):
                box["polygon"] = label["polygon"]
        path = self._review_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**page, "rejected": list(rejected), "done": done}, indent=2))
        if done:
            self.reviewed.add(name)
        else:
            self.reviewed.discard(name)
        if name in self.truth:
            self.truth[name] = annotation if done else original

    def _blank(self, name: str) -> Annotation:
        """What a page's review starts from: the hand labels, or nothing."""
        return self._originals[name] if name in self._originals else self.new_pages[name]

    def _review_path(self, name: str) -> Path:
        labels = self._settings.eval_labels_dir
        kind = "reviewed" if name in self._originals else "train"
        return labels.with_name(f"{labels.name}-{kind}") / f"{Path(name).stem}.json"

    def _runs(self) -> list[Path]:
        """Page folders of every saved run, newest first."""
        infos = (self._settings.predictions_dir / "claude").glob("*/run.json")
        newest = sorted(infos, key=lambda p: p.stat().st_mtime, reverse=True)
        return [p.parent / self._settings.eval_labels_dir.name for p in newest]

    def _score_run(self, run_dir: Path) -> dict:
        result = compare(self.truth, run_dir, self._settings.predictions_dir)
        return {
            **result,
            "run_dir": str(run_dir),
            "reviewed": len(self.reviewed & self.truth.keys()),
        }

    def _label(self, image: Image.Image, name: str, options: Options) -> dict:
        found = detect(
            self._ask,
            image,
            name,
            classes=options.classes,
            instructions=options.instructions,
            model=options.model,
            effort=options.effort,
        )
        page = annotation_to_json(found.annotation)
        for box, polygon in zip(page["boxes"], found.polygons, strict=True):
            if polygon is not None:
                box["polygon"] = polygon
        page["boxes"] = _without_tails(page["boxes"])
        page["claude"] = {
            "model": options.model,
            "effort": options.effort,
            "input_tokens": found.input_tokens,
            "output_tokens": found.output_tokens,
            "seconds": round(found.seconds, 1),
            "dropped": found.dropped,
        }
        if options.outlines:
            self._add_outlines(page, image)
        return page

    @staticmethod
    def _needs_tails(page: dict, options: Options) -> bool:
        return options.find_tails and "tail" in options.classes and "tails" not in page

    def _add_tails(
        self, page: dict, image: Image.Image, panels: Sequence[dict], options: Options
    ) -> None:
        found = find_tails(
            self._ask,
            image,
            [tuple(panel["xyxy"]) for panel in panels],
            model=options.model,
            effort=options.effort,
        )
        tails = Annotation(page["image"], page["width"], page["height"], found.boxes)
        page["boxes"] += annotation_to_json(tails)["boxes"]
        page["tails"] = {
            "prompt": TAIL_PROMPT_ID,
            "input_tokens": found.input_tokens,
            "output_tokens": found.output_tokens,
            "seconds": round(found.seconds, 1),
        }

    def _add_outlines(self, page: dict, image: Image.Image) -> None:
        """Add a ``polygon`` next to ``xyxy``; the training loaders ignore the key."""
        balloons = [box for box in page["boxes"] if box["cls"] == "balloon"]
        polygons = self._segmenter.polygons(image, [tuple(box["xyxy"]) for box in balloons])
        for box, polygon in zip(balloons, polygons, strict=True):
            if polygon is not None:
                box["polygon"] = polygon

    @staticmethod
    def _save(page: dict, folder: Path) -> dict:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{Path(page['image']).stem}.json"
        # Replaced in one step: a run stopped halfway must not leave half a file.
        partial = path.with_suffix(".partial")
        partial.write_text(json.dumps(page, indent=2))
        partial.replace(path)
        return {**page, "saved_to": str(path), "reused": False}


def link(image: Path, target: Path) -> None:
    """Point ``target`` at a page image instead of copying it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.symlink_to(image.resolve())


def _without_tails(boxes: list[dict]) -> list[dict]:
    """Tails from the whole-page request are mostly wrong, so they are never used."""
    return [box for box in boxes if box["cls"] != "tail"]


def _load_answer(path: Path) -> dict:
    """A saved answer, keeping its tails only if the current tail search found them."""
    page = json.loads(path.read_text())
    if page.get("tails", {}).get("prompt") != TAIL_PROMPT_ID:
        page["boxes"] = _without_tails(page["boxes"])
        page.pop("tails", None)
    return page
