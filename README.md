# smart-vanga-reader

A smart online manga reader. Instead of scrolling raw scans, the app parses each
page into its structural pieces (panels, speech balloons, narration boxes,
SFX, …) and renders them one at a time — think guided reading with fade-in
bubbles, no manual scrolling required.

![Opening a CBZ in the web app, then reading it panel by panel as the speech balloons fade in](docs/assets/reader-demo.gif)

<sub>Shown: *Pepper&Carrot* episode 1 by [David Revoy](https://www.peppercarrot.com),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), cropped and animated by
the reader. It is one of the chapters in [`samples/`](samples/).</sub>

You bring the comics: the web app opens a CBZ or a folder of images
entirely in your browser, uploads only the pages the detector hasn't seen
before, and renders the chapter from your own copy.

## Try it locally

You need Python 3.10+, Node 20+, `make`, and about 5 GB of disk
(dependencies plus the detector weights).

```bash
git clone https://github.com/VforV93/smart-vanga-reader.git
cd smart-vanga-reader
make setup   # .venv, CPU-only torch, all Python apps, npm deps, both .env files
make dev     # API on :8000, ML worker, web app on :5173 (Ctrl+C stops all three)
```

If your `python3` is older than 3.10, point setup at a newer interpreter:
`make setup PYTHON=python3.12`, or with [uv](https://docs.astral.sh/uv/),
`make setup PYTHON="$(uv python find --system 3.12)"`.

Open <http://localhost:5173> and open one of the sample chapters in
[`samples/`](samples/), or connect the `samples/` folder itself to see the
library shelf. The worker downloads the stock Magi v2 detector from Hugging
Face on its first start (about 2 GB), so `make dev` takes a few minutes
the first time before the worker is ready. Detection runs on the CPU at a few seconds per page;
the reader opens after the first batch of five.

`make setup` writes `apps/api/.env` and `apps/worker/.env` from their
`.env.example` files with a freshly generated shared `SVR_INTERNAL_TOKEN`,
and never overwrites an existing `.env`. The defaults store everything under
`data/` on local disk; nothing needs a cloud account. The examples document
every other setting.

To run the test suites and linter as well, install the dev extras with
`.venv/bin/pip install -e '.[dev]'`, then use `make test` and `make lint`.

## Layout

```
src/svr/
  core/        # Torch-free schema, reading order, geometry, paths
  detect/      # Detector backends behind one Predictor protocol
  labels/      # Ground-truth schema + LabelMe <-> internal converters
  eval/        # IoU / precision / recall / mAP metrics + CLI
  finetune/    # Dataset prep and training loops for the detectors
  reader/      # Manifest builder + the standalone `svr-reader serve` CLI
apps/
  api/         # FastAPI service: job negotiation, uploads, SSE progress
  worker/      # ML worker: claims jobs from the API, runs detection
  web/         # React web app + the vanilla-JS reader it embeds
  labeler/     # Local-only labelling tool (never deployed)
samples/       # Openly licensed comics to try the app with
data/          # Raw pages, labels, predictions  (mostly gitignored)
docs/          # Design doc (webapp-architecture.md) and deployment
tests/
```

The design is in [`docs/webapp-architecture.md`](docs/webapp-architecture.md).

`src/svr/download/` used to sit in this list. It is gone: the scrapers were
deleted with the pivot to user-supplied content, and the typed source errors
that outlived them by one increment went when the worker's assembly stage
replaced their last caller. Nothing in this repo fetches third-party content.

## Detection research pipeline

The command-line tools behind the model work, independent of the web app.
They need the labelling and eval extras on top of `make setup`:

```bash
.venv/bin/pip install -e ".[label,eval,dev]"
```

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
right to hold locally. The comics in [`samples/`](samples/) are the
exception: they are published under a Creative Commons licence that
allows redistribution, and their attribution is in
[`samples/README.md`](samples/README.md).
