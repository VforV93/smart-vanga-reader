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
  download/    # Fetch manga chapters (per-source scrapers)
  labels/      # Ground-truth schema + LabelMe <-> internal converters
  eval/        # IoU / precision / recall / mAP metrics + CLI
data/          # Raw pages, labels, predictions  (gitignored)
tests/
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[label,eval,dev]"
```

## Commands

```bash
# Download a chapter (see src/svr/download for available sources)
svr-download mha --chapter 1 --out data/raw/mha/chapter-1

# Launch LabelMe on downloaded pages
labelme data/raw/mha/chapter-1 \
        --labels src/svr/labels/classes.txt \
        --flags src/svr/labels/page-flags.txt \
        --labelflags "$(cat src/svr/labels/labelflags.json)" \
        --output data/labels/mha/chapter-1 \
        --nodata --autosave

# Evaluate predictions against ground truth
svr-eval --gt data/labels/mha/chapter-1 --pred data/predictions/<run>
```

### Labeling conventions

- **Classes (draw a box)**: `panel`, `speech_balloon`, `thought_balloon`,
  `narration_box`, `sfx`, `character`.
- **Per-box flag `bleed`**: tick when the element crosses a panel border or
  extends off the page.
- **Page-level flags**: `splash` (one panel dominates the page),
  `double_spread` (page is half of a two-page spread).
- **Not annotated**: panel borders (== the panel box outline), gutters
  (derivable from panel complement).

## Data & copyright

Raw manga scans are **not** committed. `data/` is gitignored. Use the
downloader locally against sources you have the right to access.
