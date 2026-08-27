# smart-vanga-reader

A smart online manga reader. Instead of scrolling raw scans, the app parses each
page into its structural pieces (panels, speech balloons, narration boxes,
SFX, …) and renders them one at a time — think guided reading with fade-in
bubbles, no manual scrolling required.

## Status

Early scaffolding. Building the detection pipeline first — the whole product
depends on how reliably we can extract panels + text regions from a page.

## Roadmap (short-term)

1. **Detection spike** (current)
   - Download a real chapter of *My Hero Academia* for eval.
   - Hand-label ~5 pages as ground truth.
   - Try zero-shot / off-the-shelf tools first:
     - `kumiko` (classical CV) for panels.
     - `magi` / `comic-text-detector` for text regions.
   - Evaluate against the labeled set.
2. **Fine-tune only if needed** (DETR + synthetic dataset from
   [`artificial_manga_panel_dataset`](https://github.com/aasimsani/artificial_manga_panel_dataset)).
3. **Reader UI** built on whatever detector wins.

## Layout

```
src/svr/
  core/        # Torch-free schema, reading order, geometry, paths
  detect/      # Detector backends behind one Predictor protocol
  labels/      # Ground-truth schema + LabelMe <-> internal converters
  eval/        # IoU / precision / recall / mAP metrics + CLI
  reader/      # Manifest builder + the standalone `svr-reader serve` CLI
data/          # Raw pages, labels, predictions  (gitignored)
tests/
```

`src/svr/download/` used to sit in this list. It is gone: the scrapers were
deleted with the pivot to user-supplied content, and the typed source errors
that outlived them by one increment went when the worker's assembly stage
replaced their last caller. Nothing in this repo fetches third-party content.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[label,eval,dev]"
```

## End-to-end pipeline

```bash
# 1. Start from pages you already have (one image per page, in reading
#    order). Vanga does not fetch content; see CLAUDE.md invariant 0.
#    e.g. data/raw/my-series/chapter-1/0001.png ...

# 2. Label a handful of pages (LabelMe)
labelme data/raw/mha/chapter-1 \
        --labels src/svr/labels/classes.txt \
        --flags src/svr/labels/page-flags.txt \
        --output data/labels/mha/chapter-1 \
        --nodata --autosave

# 3. Run a detector (Magi v2, with the full postprocess stack)
svr-detect magi_v2 \
        --pages data/raw/mha/chapter-1 \
        --out data/predictions/magi_v2_pp/chapter-1 \
        --character-nms-iou 0.4 --text-nms-iou 0.4 --reclassify-balloons \
        --upsample 1.5

# 4. Evaluate against ground truth
svr-eval --gt data/labels/mha/chapter-1 --pred data/predictions/magi_v2_pp/chapter-1
svr-eval --gt data/labels/mha/chapter-1 --pred data/predictions/magi_v2_pp/chapter-1 --text-any

# 5. Render GT vs prediction overlays for eyeballing
svr-viz --pages data/raw/mha/chapter-1 \
        --gt data/labels/mha/chapter-1 \
        --pred data/predictions/magi_v2_pp/chapter-1 \
        --out data/overlays/magi_v2_pp/chapter-1

# 6. Build a reader manifest and open the guided reader
svr-reader build \
        --pred data/predictions/magi_v2_pp/chapter-1 \
        --pages data/raw/mha/chapter-1 \
        --out data/reader/mha-chapter-1/manifest.json \
        --chapter "MHA chapter 1"

svr-reader serve \
        --manifest data/reader/mha-chapter-1/manifest.json \
        --pages data/raw/mha/chapter-1
# opens http://localhost:8000/reader.html
```

### Reader keybindings

| key | action |
|---|---|
| `→` / `Space` / `↓` / click | next bubble (or next panel, or next page) |
| `←` / `↑` | previous |
| `F` | toggle full-page view |
| `R` | restart current panel |

### Labeling conventions

- **Classes (draw a box)**: `panel`, `speech_balloon`, `thought_balloon`,
  `narration_box`, `sfx`, `character`.
- **Page-level flags**: `splash` (one panel dominates the page),
  `double_spread` (page is half of a two-page spread).
- **Not annotated**: panel borders (== the panel box outline), gutters
  (derivable from panel complement), and bleed (derivable from the
  intersection of element boxes with panel/page geometry).

## Data & copyright

Raw manga scans are **not** committed. `data/` is gitignored. Nothing
in this repo downloads content; work only with pages you have the
right to hold locally.
