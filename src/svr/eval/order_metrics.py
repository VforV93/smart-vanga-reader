"""Reading-order evaluation.

Complements the detection-focused metrics in :mod:`svr.eval.metrics` by
scoring the reader's *sequencing* behaviour — i.e. how well
:func:`svr.core.order.order_page_panels` and
:func:`svr.core.order.assign_texts_to_panels` reproduce the
human-labelled reading path.

Ground truth is read from LabelMe files that carry three optional
annotations (see :func:`svr.core.schema.load_labelme` for the
convention):

    * panel ``group_id`` = its reading position on the page (1..P)
    * text  ``group_id`` = the containing panel's index
    * text  ``description`` = its reading position inside that panel

Predictions carry no ordering info — we derive it here by running the
reader's own ordering functions on the predicted boxes. This is the
whole point of the evaluator: we're grading the algorithm.

Three scores are reported (all averaged over pages that carry the
relevant GT annotations):

    panel_kendall_tau       — Kendall τ of panel reading order.
    text_panel_assignment   — accuracy of text→panel bucketing.
    text_kendall_tau        — Kendall τ of text order within panels
                              (averaged over panels with ≥2 texts).

Pages missing complete GT ordering are skipped for that score, so you
can incrementally re-label pages without breaking eval.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from svr.core.geometry import iou
from svr.core.order import assign_texts_to_panels, order_page_panels
from svr.core.schema import ORDER_TEXT_CLASSES, Annotation, Box

# ── Kendall τ ──────────────────────────────────────────────────────────

def kendall_tau(seq: list[int]) -> float:
    """Kendall τ-a of ``seq`` vs its sorted order.

    ``seq`` is a list of integers (typically the pred-derived positions
    of GT items iterated in GT order). Returns 1.0 for perfectly sorted
    sequences, -1.0 for perfectly reversed, and 1.0 for len ≤ 1 (no
    inversions possible).

    Simple O(n²) implementation — pages have well under a hundred
    panels and texts, so we don't need merge-sort machinery.
    """
    n = len(seq)
    if n < 2:
        return 1.0
    concordant = 0
    discordant = 0
    for i in range(n):
        for j in range(i + 1, n):
            a, b = seq[i], seq[j]
            if a < b:
                concordant += 1
            elif a > b:
                discordant += 1
            # Equal values (shouldn't happen with unique positions) skipped.
    total = n * (n - 1) // 2
    if total == 0:
        return 1.0
    return (concordant - discordant) / total


# ── GT/pred matching ───────────────────────────────────────────────────

def _greedy_match(
    gt_boxes: list[Box], pred_boxes: list[Box], iou_threshold: float
) -> dict[int, int]:
    """Greedy IoU matching. Returns {gt_index: pred_index}.

    Pairs are chosen best-IoU-first so a single high-quality pred can't
    be stolen by a marginal earlier GT. Predictions are matched at most
    once; unmatched GTs are simply absent from the mapping.
    """
    pairs: list[tuple[float, int, int]] = []
    for gi, g in enumerate(gt_boxes):
        for pi, p in enumerate(pred_boxes):
            v = iou(g.xyxy, p.xyxy)
            if v >= iou_threshold:
                pairs.append((v, gi, pi))
    pairs.sort(key=lambda t: -t[0])
    used_gt: set[int] = set()
    used_pred: set[int] = set()
    matched: dict[int, int] = {}
    for _v, gi, pi in pairs:
        if gi in used_gt or pi in used_pred:
            continue
        used_gt.add(gi)
        used_pred.add(pi)
        matched[gi] = pi
    return matched


# ── Report types ───────────────────────────────────────────────────────

@dataclass
class PageOrderMetrics:
    image: str
    # Panel order.
    n_gt_panels: int = 0
    n_matched_panels: int = 0
    panel_kendall_tau: float | None = None
    # Text→panel assignment.
    n_gt_texts_with_order: int = 0
    n_matched_texts: int = 0
    n_text_panel_correct: int = 0
    # Text order within panels.
    text_taus: list[float] = field(default_factory=list)  # one per panel with ≥2 matched texts

    @property
    def text_panel_assignment_acc(self) -> float | None:
        if self.n_matched_texts == 0:
            return None
        return self.n_text_panel_correct / self.n_matched_texts

    @property
    def text_kendall_tau_mean(self) -> float | None:
        if not self.text_taus:
            return None
        return sum(self.text_taus) / len(self.text_taus)


@dataclass
class OrderReport:
    per_page: dict[str, PageOrderMetrics]

    def _mean(self, values: list[float]) -> float | None:
        return sum(values) / len(values) if values else None

    @property
    def panel_kendall_tau(self) -> float | None:
        vals = [
            m.panel_kendall_tau for m in self.per_page.values()
            if m.panel_kendall_tau is not None
        ]
        return self._mean(vals)

    @property
    def text_panel_assignment_acc(self) -> float | None:
        total_matched = sum(m.n_matched_texts for m in self.per_page.values())
        if total_matched == 0:
            return None
        total_correct = sum(m.n_text_panel_correct for m in self.per_page.values())
        return total_correct / total_matched

    @property
    def text_kendall_tau(self) -> float | None:
        vals: list[float] = []
        for m in self.per_page.values():
            vals.extend(m.text_taus)
        return self._mean(vals)

    def format(self) -> str:
        def fmt(v: float | None) -> str:
            return f"{v:>6.3f}" if v is not None else "   n/a"

        pages_with_panels = sum(
            1 for m in self.per_page.values() if m.panel_kendall_tau is not None
        )
        pages_with_texts = sum(
            1 for m in self.per_page.values() if m.n_matched_texts > 0
        )
        lines = [
            f"{'metric':<32} {'value':>7}  pages",
            "-" * 52,
            f"{'panel order (Kendall τ)':<32} {fmt(self.panel_kendall_tau)}"
            f"  {pages_with_panels:>5}",
            f"{'text→panel assignment acc':<32} {fmt(self.text_panel_assignment_acc)}"
            f"  {pages_with_texts:>5}",
            f"{'text order (Kendall τ)':<32} {fmt(self.text_kendall_tau)}  {pages_with_texts:>5}",
        ]
        return "\n".join(lines)


# ── Evaluator ──────────────────────────────────────────────────────────

def evaluate_order(
    gt: Mapping[str, Annotation],
    pred: Mapping[str, Annotation],
    iou_threshold: float = 0.5,
    text_containment_threshold: float = 0.5,
) -> OrderReport:
    """Evaluate reading-order predictions against LabelMe ground truth.

    For each image present in both ``gt`` and ``pred``:

    1. Match GT panels to pred panels by IoU (greedy).
    2. Run :func:`order_page_panels` on pred panels to derive the predicted
       panel sequence. Score panel-order Kendall τ over matched panels
       by looking up each GT panel's rank in the predicted sequence and
       comparing to its GT rank.
    3. Match GT text boxes (any TEXT_CLASSES) to pred text boxes by
       IoU. For assignment accuracy: run
       :func:`assign_texts_to_panels` on pred; check the pred-panel a
       matched text landed in equals the pred-panel matched to the GT's
       ``panel_group``.
    4. For each GT panel, take the matched pred texts, look up their
       positions in the pred order within their pred panel, and compare
       (Kendall τ) to the GT text ordering.

    All comparisons are matched-only. Missing detections don't
    contribute to the τ denominator — the detection metrics already
    penalise those. Missing GT ordering annotations mean the affected
    step is skipped for that page.
    """
    per_page: dict[str, PageOrderMetrics] = {}
    for image, gt_ann in gt.items():
        if image not in pred:
            continue
        pm = _evaluate_page(
            image, gt_ann, pred[image], iou_threshold, text_containment_threshold
        )
        if pm is not None:
            per_page[image] = pm
    return OrderReport(per_page=per_page)


def _evaluate_page(
    image: str,
    gt_ann: Annotation,
    pred_ann: Annotation,
    iou_threshold: float,
    text_containment_threshold: float,
) -> PageOrderMetrics | None:
    """Score a single page. Returns None if no relevant GT ordering exists."""
    gt_panels = [b for b in gt_ann.boxes if b.cls == "panel"]
    pred_panels = [b for b in pred_ann.boxes if b.cls == "panel"]
    # SFX is intentionally excluded from ordering — see ORDER_TEXT_CLASSES.
    gt_texts = [b for b in gt_ann.boxes if b.cls in ORDER_TEXT_CLASSES]
    pred_texts = [b for b in pred_ann.boxes if b.cls in ORDER_TEXT_CLASSES]

    has_panel_order = any(p.order is not None for p in gt_panels)
    has_text_order = any(
        t.panel_group is not None and t.order is not None for t in gt_texts
    )
    if not has_panel_order and not has_text_order:
        return None

    pm = PageOrderMetrics(image=image, n_gt_panels=len(gt_panels))

    # ── Panel order ─────────────────────────────────────────────────
    panel_match = _greedy_match(gt_panels, pred_panels, iou_threshold)
    pm.n_matched_panels = len(panel_match)

    predicted_panel_sequence = order_page_panels(
        pred_panels, pred_ann.width, pred_ann.height
    )
    pred_panel_rank: dict[int, int] = {}
    for rank, box in enumerate(predicted_panel_sequence):
        # Map pred-panel index (in pred_panels list) via identity.
        for pi, orig in enumerate(pred_panels):
            if orig is box:
                pred_panel_rank[pi] = rank
                break

    if has_panel_order:
        gt_rank_of: list[tuple[int, int]] = [
            (gt_panels[gi].order, pred_panel_rank[pi])
            for gi, pi in panel_match.items()
            if gt_panels[gi].order is not None and pi in pred_panel_rank
        ]
        if len(gt_rank_of) >= 2:
            gt_rank_of.sort(key=lambda t: t[0])
            pm.panel_kendall_tau = kendall_tau([pr for _g, pr in gt_rank_of])
        elif len(gt_rank_of) == 1:
            pm.panel_kendall_tau = 1.0

    # ── Text→panel assignment + text order ──────────────────────────
    if not has_text_order:
        return pm

    text_match = _greedy_match(gt_texts, pred_texts, iou_threshold)

    # pred bucketing: assign_texts_to_panels returns one list per pred
    # panel (in the order we pass them). Iterate ordered pred_panels so
    # bucket index i corresponds to predicted_panel_sequence[i].
    pred_buckets = assign_texts_to_panels(
        predicted_panel_sequence, pred_texts, containment_threshold=text_containment_threshold
    )
    # Map: pred_text list-index → (bucket_index, position_in_bucket).
    pred_text_location: dict[int, tuple[int, int]] = {}
    for bi, bucket in enumerate(pred_buckets):
        for pos, box in enumerate(bucket):
            for ti, orig in enumerate(pred_texts):
                if orig is box:
                    pred_text_location[ti] = (bi, pos)
                    break

    # For each GT panel group, note which pred-panel *rank* (bucket
    # index) is the "correct" one — i.e. the pred panel matched to it.
    gt_panel_group_to_pred_bucket: dict[int, int] = {}
    for gi, pi in panel_match.items():
        g = gt_panels[gi]
        if g.panel_group is None:
            continue
        rank = pred_panel_rank.get(pi)
        if rank is not None:
            gt_panel_group_to_pred_bucket[g.panel_group] = rank

    # Assignment accuracy: for each matched GT text, is its pred landing
    # in the pred bucket corresponding to its GT panel_group?
    for gi, pi in text_match.items():
        g = gt_texts[gi]
        if g.panel_group is None or g.order is None:
            continue
        pm.n_gt_texts_with_order += 1
        pm.n_matched_texts += 1
        expected_bucket = gt_panel_group_to_pred_bucket.get(g.panel_group)
        actual = pred_text_location.get(pi)
        if expected_bucket is not None and actual is not None and actual[0] == expected_bucket:
            pm.n_text_panel_correct += 1

    # Count GT texts with order that were *not* matched, for reporting.
    matched_gt_indices = set(text_match)
    for gi, g in enumerate(gt_texts):
        if gi in matched_gt_indices:
            continue
        if g.panel_group is not None and g.order is not None:
            pm.n_gt_texts_with_order += 1

    # Per-panel text Kendall τ. For each GT panel with ≥2 matched texts
    # that landed in the *right* pred bucket, compare GT order to pred
    # order.
    by_gt_panel: dict[int, list[tuple[int, int]]] = {}
    for gi, pi in text_match.items():
        g = gt_texts[gi]
        if g.panel_group is None or g.order is None:
            continue
        expected_bucket = gt_panel_group_to_pred_bucket.get(g.panel_group)
        actual = pred_text_location.get(pi)
        if expected_bucket is None or actual is None or actual[0] != expected_bucket:
            continue
        by_gt_panel.setdefault(g.panel_group, []).append((g.order, actual[1]))

    for entries in by_gt_panel.values():
        if len(entries) < 2:
            continue
        entries.sort(key=lambda t: t[0])
        pm.text_taus.append(kendall_tau([pos for _o, pos in entries]))

    return pm
