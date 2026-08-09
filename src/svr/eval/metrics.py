"""Detection metrics: IoU, per-class precision/recall/AP, mAP.

Scope: axis-aligned boxes only, single-image or multi-image aggregate.
Follows the standard PASCAL VOC greedy-matching definition:

- For each class, sort predictions by score descending.
- A prediction is a true positive if its IoU with an unmatched ground-truth
  box of the same class exceeds ``iou_threshold``. Each GT can be matched at
  most once.
- Precision-recall curve → AP is the area under the *interpolated* PR curve
  computed via the "all-points" method (COCO / newer VOC).

Deliberately no third-party deps here so it can run in any Python env.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from svr.labels.schema import CLASSES, Annotation, Box


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Intersection-over-union of two xyxy boxes."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter == 0.0:
        return 0.0
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    return inter / (area_a + area_b - inter)


@dataclass
class ClassMetrics:
    cls: str
    n_gt: int
    n_pred: int
    tp: int
    fp: int
    precision: float
    recall: float
    ap: float


@dataclass
class EvalReport:
    per_class: dict[str, ClassMetrics]
    map: float  # mean AP over classes that had any GT

    def format(self, only: Iterable[str] | None = None) -> str:
        classes = tuple(only) if only is not None else CLASSES
        lines = [
            f"{'class':<16} {'gt':>5} {'pred':>5} {'tp':>5} {'fp':>5} "
            f"{'P':>6} {'R':>6} {'AP':>6}",
            "-" * 60,
        ]
        for cls in classes:
            m = self.per_class.get(cls)
            if m is None:
                continue
            lines.append(
                f"{cls:<16} {m.n_gt:>5} {m.n_pred:>5} {m.tp:>5} {m.fp:>5} "
                f"{m.precision:>6.3f} {m.recall:>6.3f} {m.ap:>6.3f}"
            )
        lines.append("-" * 60)
        lines.append(f"{'mAP':<16} {self.map:>44.3f}")
        return "\n".join(lines)


def _match_image(
    gt_boxes: list[Box],
    pred_boxes: list[Box],
    cls: str,
    iou_threshold: float,
) -> tuple[list[tuple[float, bool]], int]:
    """Match a single image's predictions of one class against its GTs.

    Returns (list of (score, is_tp) per prediction sorted desc by score,
    total GT count for the class in this image).
    """
    gts = [b for b in gt_boxes if b.cls == cls]
    preds = sorted((b for b in pred_boxes if b.cls == cls), key=lambda b: -b.score)
    matched = [False] * len(gts)
    results: list[tuple[float, bool]] = []
    for p in preds:
        best_iou = 0.0
        best_j = -1
        for j, g in enumerate(gts):
            if matched[j]:
                continue
            v = iou(p.xyxy, g.xyxy)
            if v > best_iou:
                best_iou, best_j = v, j
        is_tp = best_iou >= iou_threshold and best_j >= 0
        if is_tp:
            matched[best_j] = True
        results.append((p.score, is_tp))
    return results, len(gts)


def _ap_from_scored(scored: list[tuple[float, bool]], n_gt: int) -> tuple[float, int, int]:
    """Compute AP (all-points) plus (tp, fp) totals from scored predictions."""
    if n_gt == 0:
        return 0.0, 0, sum(1 for _, tp in scored if not tp)
    scored = sorted(scored, key=lambda x: -x[0])
    tp_cum = 0
    fp_cum = 0
    precisions: list[float] = []
    recalls: list[float] = []
    for _score, is_tp in scored:
        if is_tp:
            tp_cum += 1
        else:
            fp_cum += 1
        precisions.append(tp_cum / (tp_cum + fp_cum))
        recalls.append(tp_cum / n_gt)

    # All-points AP: for each recall r, take max precision at recall >= r,
    # integrate over unique recall levels including 0.
    ap = 0.0
    prev_r = 0.0
    # Precompute right-max of precisions (monotone decreasing envelope).
    right_max = list(precisions)
    for i in range(len(right_max) - 2, -1, -1):
        right_max[i] = max(right_max[i], right_max[i + 1])
    for r, p_env in zip(recalls, right_max, strict=True):
        if r > prev_r:
            ap += (r - prev_r) * p_env
            prev_r = r
    return ap, tp_cum, fp_cum


def evaluate(
    gt: Mapping[str, Annotation],
    pred: Mapping[str, Annotation],
    iou_threshold: float = 0.5,
    classes: Iterable[str] = CLASSES,
) -> EvalReport:
    """Evaluate predictions against ground truth.

    Both mappings are keyed by image basename. Images present only in ``pred``
    contribute false positives; images present only in ``gt`` contribute
    misses (their GTs count, no predictions).
    """
    per_class: dict[str, ClassMetrics] = {}
    ap_values: list[float] = []
    for cls in classes:
        scored: list[tuple[float, bool]] = []
        n_gt_total = 0
        n_pred_total = 0
        image_keys = set(gt) | set(pred)
        for key in image_keys:
            gt_boxes = gt[key].boxes if key in gt else []
            pred_boxes = pred[key].boxes if key in pred else []
            n_pred_total += sum(1 for b in pred_boxes if b.cls == cls)
            image_scored, n_gt = _match_image(gt_boxes, pred_boxes, cls, iou_threshold)
            n_gt_total += n_gt
            scored.extend(image_scored)
        ap, tp, fp = _ap_from_scored(scored, n_gt_total)
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / n_gt_total if n_gt_total > 0 else 0.0
        per_class[cls] = ClassMetrics(
            cls=cls,
            n_gt=n_gt_total,
            n_pred=n_pred_total,
            tp=tp,
            fp=fp,
            precision=precision,
            recall=recall,
            ap=ap,
        )
        if n_gt_total > 0:
            ap_values.append(ap)
    map_value = sum(ap_values) / len(ap_values) if ap_values else 0.0
    return EvalReport(per_class=per_class, map=map_value)
