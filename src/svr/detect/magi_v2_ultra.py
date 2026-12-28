"""magi_v2_ultra detector — inference adapter for the fine-tuned model.

Loads the ``ConditionalDetrForObjectDetection`` checkpoint written by
``svr-finetune train-magiv2`` (a standard HF save directory) and
emits predictions on our native schema.

Native output classes (7): ``panel``, ``text``, ``character``, ``tail``,
``face``, ``balloon``, ``sfx``. Mapped to SVR canonical classes at the
adapter boundary:

    model output   -> SVR canonical class
    panel          -> panel
    text           -> text                   (canonical since v3 schema)
    character      -> character
    tail           -> tail                   (finetune pseudo)
    face           -> face                   (finetune pseudo)
    balloon        -> speech_balloon         (v1 default; a follow-up
                                              essential/thought/narration
                                              classifier will refine this)
    sfx            -> sfx

Unlike :class:`svr.detect.magi_v2.MagiV2Predictor`, this adapter does
NOT run TrOCR or the crop-embedding ViT — the fine-tuned model only
owns the detection head. Skipping those two ~450 MB sub-models is what
makes this materially faster on CPU than stock Magi v2.

Post-processing knobs:

* ``score_threshold`` — either a single float applied to every class,
  or a ``{class: threshold}`` mapping. Classes missing from a mapping
  fall back to :data:`_DEFAULT_SCORE_THRESHOLD`. DETR scores are not
  equally well-calibrated across classes (rare classes like ``tail``
  need a lower cutoff than dominant ``panel``), so per-class calibration
  is worth the extra config surface.
* ``nms_iou`` — same shape (float / mapping / None). Per-class NMS
  after threshold filtering. DETR's Hungarian training makes exact
  duplicates rare, but low thresholds can leak overlapping candidates,
  so this is a defensive filter. Default off. Panel typically wants
  a much higher IoU (0.85) than character/face/text (0.5) because
  adjacent panels naturally overlap at low IoU.
* ``calibration_file`` — path to a JSON of ``{"score_thresholds": {…},
  "nms_iou": {…}}`` — see :func:`load_calibration`. When ``None``
  (default), the loader auto-discovers ``calibration.json`` sitting
  next to ``weights_dir``. Explicit kwargs on the predictor override
  anything in the calibration file.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from svr.core.schema import Annotation, Box
from svr.detect.device import resolve_device
from svr.detect.double_page import detect_page
from svr.detect.postprocess import nms_per_class
from svr.detect.tall_page import detect_tall_page, is_tall_page

# Model output class name -> SVR canonical class name. See module
# docstring for the rationale. Keep in sync with
# svr.finetune.train.magiv2_format.CLASS_ORDER.
_CLASS_REMAP: dict[str, str] = {
    "panel": "panel",
    "text": "text",
    "character": "character",
    "tail": "tail",
    "face": "face",
    "balloon": "speech_balloon",
    "sfx": "sfx",
}

# Fallback used when the effective threshold/NMS spec is a mapping and
# doesn't have an entry for a given class. Chosen to match the training
# eval default (``eval_score_threshold=0.3`` in the trainer).
_DEFAULT_SCORE_THRESHOLD: float = 0.3


def hf_output_to_boxes(
    post: dict, id2label: dict[int, str]
) -> list[Box]:
    """Convert one page's ``post_process_object_detection`` output to Boxes.

    HF's post-process returns ``{"scores": [K], "labels": [K], "boxes": [K,4]}``
    where boxes are in absolute xyxy in the ORIGINAL image size and
    labels are raw class ids. We remap the class id through the
    checkpoint's ``id2label`` (which was baked in at fine-tune time via
    :data:`svr.finetune.train.magiv2_format.ID2LABEL`) and then through
    :data:`_CLASS_REMAP` to reach canonical SVR class names.

    Boxes whose model class isn't in :data:`_CLASS_REMAP` are dropped —
    prevents an unrecognised class from leaking into downstream code
    that only knows the canonical schema.
    """
    scores = post["scores"].tolist()
    labels = post["labels"].tolist()
    boxes = post["boxes"].tolist()
    out: list[Box] = []
    for score, label_id, xyxy in zip(scores, labels, boxes, strict=True):
        raw_cls = id2label.get(int(label_id))
        if raw_cls is None:
            continue
        cls = _CLASS_REMAP.get(raw_cls)
        if cls is None:
            continue
        x1, y1, x2, y2 = xyxy
        if x2 - x1 < 1 or y2 - y1 < 1:
            continue
        out.append(
            Box(cls=cls, xyxy=(float(x1), float(y1), float(x2), float(y2)), score=float(score))
        )
    return out


def load_calibration(path: Path) -> dict:
    """Read a calibration JSON file. Missing/empty/unreadable -> empty dict.

    Callers pass ``Path("/dev/null")`` (or similar) to opt out of auto-
    discovery — treating an empty or non-JSON file as "no calibration"
    keeps that pattern robust without needing a separate opt-out flag.
    """
    if not path.exists() or not path.is_file():
        return {}
    try:
        text = path.read_text()
    except OSError:
        return {}
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def _threshold_for(cls: str, spec: float | Mapping[str, float]) -> float:
    """Resolve the score cutoff for ``cls`` from a float-or-mapping spec."""
    if isinstance(spec, Mapping):
        return float(spec.get(cls, _DEFAULT_SCORE_THRESHOLD))
    return float(spec)


def _nms_iou_for(cls: str, spec: float | Mapping[str, float] | None) -> float | None:
    """Resolve the NMS IoU threshold for ``cls`` from a float-or-mapping spec."""
    if spec is None:
        return None
    if isinstance(spec, Mapping):
        val = spec.get(cls)
        return float(val) if val is not None else None
    return float(spec)


def _apply_score_thresholds(
    boxes: list[Box], spec: float | Mapping[str, float]
) -> list[Box]:
    """Keep boxes at or above their per-class threshold."""
    if not isinstance(spec, Mapping):
        cutoff = float(spec)
        return [b for b in boxes if b.score >= cutoff]
    return [b for b in boxes if b.score >= _threshold_for(b.cls, spec)]


def _apply_per_class_nms(
    boxes: list[Box], spec: float | Mapping[str, float] | None
) -> list[Box]:
    """Run ``nms_per_class`` group-by-group so each class gets its own IoU."""
    if spec is None:
        return boxes
    if not isinstance(spec, Mapping):
        return nms_per_class(boxes, float(spec))
    # Split by class, NMS each subset at its own IoU, unify.
    by_class: dict[str, list[Box]] = {}
    for b in boxes:
        by_class.setdefault(b.cls, []).append(b)
    kept: list[Box] = []
    for cls, cls_boxes in by_class.items():
        iou = _nms_iou_for(cls, spec)
        kept.extend(nms_per_class(cls_boxes, iou) if iou is not None else cls_boxes)
    return kept


@dataclass
class MagiV2UltraPredictor:
    """Predictor for a fine-tuned magi_v2_ultra checkpoint.

    ``weights_dir`` is the HF save directory written by
    ``svr-finetune train-magiv2`` (contains ``config.json``,
    ``model.safetensors``, and the image processor config).

    Post-processing:

    * ``score_threshold`` (float or ``{class: float}``) — passed as the
      floor cutoff to HF's post-process; per-class values further filter
      afterwards.
    * ``nms_iou`` (float, ``{class: float}``, or ``None``) — per-class
      NMS applied after thresholding. Defaults to ``None`` (off).
    * ``calibration_file`` — points at a JSON of ``{score_thresholds,
      nms_iou}``. When ``None``, the loader auto-discovers
      ``calibration.json`` next to ``weights_dir``. Explicit
      ``score_threshold`` / ``nms_iou`` kwargs on this dataclass take
      precedence over calibration values.
    """

    weights_dir: Path
    device: str = "auto"
    score_threshold: float | Mapping[str, float] = _DEFAULT_SCORE_THRESHOLD
    nms_iou: float | Mapping[str, float] | None = None
    calibration_file: Path | None = None
    _model: object = field(default=None, init=False, repr=False)
    _processor: object = field(default=None, init=False, repr=False)
    _device: object = field(default=None, init=False, repr=False)
    _effective_score: float | Mapping[str, float] = field(
        default=_DEFAULT_SCORE_THRESHOLD, init=False, repr=False
    )
    _effective_nms: float | Mapping[str, float] | None = field(default=None, init=False, repr=False)

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        from transformers import (
            ConditionalDetrForObjectDetection,
            ConditionalDetrImageProcessor,
        )

        device = resolve_device(self.device)
        # fp32 on CPU (only supported), fp16 on GPU if the checkpoint
        # was saved in fp16 — HF's from_pretrained honours the config's
        # ``torch_dtype`` when it's set, so we don't override here.
        model = ConditionalDetrForObjectDetection.from_pretrained(str(self.weights_dir))
        processor = ConditionalDetrImageProcessor.from_pretrained(str(self.weights_dir))
        model = model.to(device).eval()
        self._model = model
        self._processor = processor
        self._device = device
        self._resolve_effective_postprocess()

    def _resolve_effective_postprocess(self) -> None:
        """Fold explicit kwargs with a calibration file into effective specs.

        Precedence: user kwargs > calibration file > code default. This
        way, a caller who explicitly passes ``score_threshold=0.5`` on
        the predictor gets 0.5, even if the checkpoint ships a
        calibration.json with per-class values.
        """
        cal_path = self.calibration_file
        if cal_path is None:
            cal_path = self.weights_dir / "calibration.json"
        cal = load_calibration(cal_path)

        # score_threshold — user kwarg wins unless it's exactly the default;
        # in that case, prefer the calibration file's per-class map.
        default_score = _DEFAULT_SCORE_THRESHOLD
        if self.score_threshold == default_score and "score_thresholds" in cal:
            self._effective_score = dict(cal["score_thresholds"])
        else:
            self._effective_score = self.score_threshold

        # nms_iou — same story; user kwarg wins unless it's None (off).
        if self.nms_iou is None and "nms_iou" in cal:
            self._effective_nms = dict(cal["nms_iou"])
        else:
            self._effective_nms = self.nms_iou

    def predict_pages(
        self,
        pages: Iterable[Path],
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[Annotation]:
        """Run the fine-tuned detector on each page. Single-image batches.

        Kept single-page for now: DETR memory scales quadratically with
        the padded batch dimension (via 2D positional encodings), and
        our pages vary widely in size — batching without sorting by
        aspect ratio would balloon memory. Single-page keeps the CPU
        working set predictable.

        A double page is detected one half at a time (:mod:`svr.detect.double_page`),
        a tall one through a sliding window (:mod:`svr.detect.tall_page`).

        Because pages are independent here, ``on_progress`` fires after
        each one.
        """
        self._ensure_loaded()
        page_list = list(pages)
        total = len(page_list)
        anns: list[Annotation] = []
        for done, path in enumerate(page_list, start=1):
            image = Image.open(path).convert("RGB")
            if is_tall_page(*image.size):
                boxes = detect_tall_page(image, self._detect)
            else:
                boxes = detect_page(image, self._detect)
            anns.append(
                Annotation(image=path.name, width=image.width, height=image.height, boxes=boxes)
            )
            if on_progress is not None:
                on_progress(done, total)
        return anns

    def _detect(self, image: Image.Image) -> list[Box]:
        import torch

        # Pass HF the FLOOR of the effective per-class thresholds as its
        # single cutoff, so its post-process still short-circuits on
        # obviously-noise queries; we then apply the tighter per-class
        # filter on the remaining boxes.
        if isinstance(self._effective_score, Mapping):
            hf_cutoff = min(self._effective_score.values(), default=_DEFAULT_SCORE_THRESHOLD)
        else:
            hf_cutoff = float(self._effective_score)

        with torch.no_grad():
            proc = self._processor(images=[image], return_tensors="pt")
            proc = {k: v.to(self._device) for k, v in proc.items()}
            out = self._model(**proc)
            target_sizes = torch.tensor([[image.height, image.width]], device=self._device)
            post = self._processor.post_process_object_detection(
                out, threshold=hf_cutoff, target_sizes=target_sizes
            )[0]
        boxes = hf_output_to_boxes(post, self._model.config.id2label)
        # Apply per-class threshold + NMS on the mapped boxes.
        boxes = _apply_score_thresholds(boxes, self._effective_score)
        return _apply_per_class_nms(boxes, self._effective_nms)
