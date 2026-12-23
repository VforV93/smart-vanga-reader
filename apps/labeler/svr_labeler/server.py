"""The local page: drop a manga page, or run the hand-labelled ones, and look."""

from __future__ import annotations

import base64
import binascii
import io
import shutil
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, field_validator, model_validator

from svr.core.schema import CLASSES as LABEL_CLASSES
from svr.eval.collapse import collapse_balloon_like
from svr_labeler.claude import EFFORTS, MODELS, LabelerError
from svr_labeler.config import LabelerSettings
from svr_labeler.labeler import Labeler, Options
from svr_labeler.prompt import CLASSES, DEFAULT_INSTRUCTIONS
from svr_labeler.scoring import SCORED_CLASSES

_INDEX = Path(__file__).with_name("static") / "index.html"


class OptionsIn(BaseModel):
    model: Literal[tuple(MODELS)]  # type: ignore[valid-type]
    effort: Literal[EFFORTS]  # type: ignore[valid-type]
    classes: list[Literal[CLASSES]] = Field(min_length=1)  # type: ignore[valid-type]
    instructions: str = Field(min_length=1)
    outlines: bool
    find_tails: bool

    @field_validator("classes")
    @classmethod
    def _canonical_order(cls, value: list[str]) -> list[str]:
        return [c for c in CLASSES if c in value]

    def to_options(self) -> Options:
        return Options(**self.model_dump())


class LabelFileIn(BaseModel):
    filename: str
    image_base64: str
    options: OptionsIn


class SavedPageIn(BaseModel):
    page: str
    options: OptionsIn


class ShapeIn(BaseModel):
    # Hand labels keep their finer balloon types, so both vocabularies are valid.
    cls: Literal[tuple(dict.fromkeys(CLASSES + LABEL_CLASSES))]  # type: ignore[valid-type]
    xyxy: tuple[float, float, float, float]
    polygon: list[tuple[float, float]] | None = None

    @model_validator(mode="after")
    def _has_area(self) -> ShapeIn:
        x1, y1, x2, y2 = self.xyxy
        if x2 <= x1 or y2 <= y1:
            raise ValueError("a box needs x2 > x1 and y2 > y1")
        return self


class ReviewIn(BaseModel):
    page: str
    labels: list[ShapeIn]
    rejected: list[ShapeIn]
    done: bool


class LabelEvalIn(BaseModel):
    page: str
    options: OptionsIn
    force: bool = False


def create_app(settings: LabelerSettings, labeler: Labeler) -> FastAPI:
    app = FastAPI(title="svr labeler", docs_url=None, redoc_url=None)

    @app.exception_handler(LabelerError)
    def _labeler_error(_request: Request, exc: LabelerError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=502)

    def known_page(name: str) -> str:
        if name not in labeler.truth and name not in labeler.new_pages:
            raise HTTPException(404, f"{name} is not a page of this chapter")
        return name

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(_INDEX)

    @app.get("/api/config")
    def config() -> dict:
        return {
            "has_claude": shutil.which("claude") is not None,
            "models": list(MODELS),
            "model": settings.model,
            "efforts": list(EFFORTS),
            "effort": settings.effort,
            "classes": list(CLASSES),
            "scored_classes": list(SCORED_CLASSES),
            "instructions": DEFAULT_INSTRUCTIONS,
            "eval_pages": sorted(labeler.truth),
            "new_pages": sorted(labeler.new_pages),
            "reviewed": sorted(labeler.reviewed),
        }

    @app.get("/api/eval/{name}/image")
    def eval_image(name: str) -> FileResponse:
        return FileResponse(labeler.page_path(known_page(name)))

    @app.get("/api/eval/{name}/labels")
    def eval_labels(name: str) -> dict:
        truth = collapse_balloon_like(labeler.labels(known_page(name)))
        return {
            "width": truth.width,
            "height": truth.height,
            "boxes": [{"cls": b.cls, "xyxy": b.xyxy} for b in truth.boxes],
        }

    @app.post("/api/label")
    def label_file(body: LabelFileIn) -> dict:
        try:
            image = Image.open(io.BytesIO(base64.b64decode(body.image_base64, validate=True)))
            image.load()
        except (binascii.Error, UnidentifiedImageError, OSError) as exc:
            raise HTTPException(422, "That file is not an image I can read.") from exc
        return labeler.label_file(image, body.filename, body.options.to_options())

    @app.post("/api/eval/label")
    def label_eval_page(body: LabelEvalIn) -> dict:
        return labeler.label_page(
            known_page(body.page), body.options.to_options(), force=body.force
        )

    @app.post("/api/eval/saved")
    def saved_page(body: SavedPageIn) -> dict | None:
        return labeler.saved_page(known_page(body.page), body.options.to_options())

    @app.post("/api/review/open")
    def open_review(body: SavedPageIn) -> dict:
        return labeler.review(known_page(body.page), body.options.to_options())

    @app.post("/api/review/waiting")
    def waiting(options: OptionsIn) -> dict[str, dict[str, int]]:
        return labeler.waiting(options.to_options())

    @app.post("/api/review/save")
    def save_review(body: ReviewIn) -> dict:
        labeler.save_review(
            known_page(body.page),
            [shape.model_dump() for shape in body.labels],
            [shape.model_dump(include={"cls", "xyxy"}) for shape in body.rejected],
            done=body.done,
        )
        return {"reviewed": sorted(labeler.reviewed)}

    @app.get("/api/eval/saved-scores")
    def saved_scores() -> dict | None:
        return labeler.saved_scores()

    @app.post("/api/eval/scores")
    def scores(options: OptionsIn) -> dict:
        return labeler.scores(options.to_options())

    return app
