# magi_v2_ultra — evaluation reference

Comparison of the stock Magi v2 baseline against successive fine-tuned
`magi_v2_ultra` checkpoints, scored on two held-out sets:

* **Manga109-s val slice** — 164 pages (2 % of the Manga109-s + MS92
  training set, `seed=0`, no tail-overlay so pseudo-labels don't leak
  back into GT). Same distribution as training.
* **MHA chapter-1** — 10 self-labelled pages in LabelMe format. Held out
  since day 1, never in training. Out-of-distribution (US-style modern
  manga) so a good indicator of real-world generalisation.

Views: super-class collapses used by the trainer's in-training det-eval —
`text_any` merges every text-carrying box into `text`, `balloon_any`
merges balloon shapes into `balloon`. `panel`/`character` are scored
raw. `face` is only meaningful when the GT set actually carries it.

## Training runs compared

| run | Manga109-s + MS92 | Western pseudo-labels (curated) | Western share | steps |
|-----|-------------------|---------------------------------|--------------:|------:|
| v1  | 8218 pages | 0 | 0 % | 10 580 |
| merged-v1 (mv1) | 8218 pages | 418 | 4.8 % | 10 580 |
| merged-v2 (mv2) | 8218 pages | 2653 | 24.4 % | 13 320 |

Western pseudo-labels are `magi_v3` (SVR adapter) outputs on 4-9 chapters
each of Berserk, Chainsaw Man, Attack on Titan, Tokyo Ghoul, One Piece,
Vagabond, Bleach, Kingdom, Jujutsu Kaisen, Dorohedoro (Solo Leveling
excluded — webtoon panels confuse the DETR panel head). Tail overlays
on both corpora come from stock Magi v2 self-distillation.

## Manga109-s val (in-distribution, n=164)

Only the two peak / final checkpoint per run shown for brevity; the
full sweep lives in `logs/eval_v1_mv1_mv2.log` on prefect-compute.

| model | text_any | balloon_any | panel | char | text | ball | face |
|-------|---------:|------------:|------:|-----:|-----:|-----:|-----:|
| magi_v2 baseline | 0.564 | 0.457 | 0.687 | 0.643 | 0.361 | 0.042 | 0.000 |
| v1_step-2000 | 0.839 | 0.820 | 0.918 | 0.814 | 0.785 | 0.729 | 0.583 |
| v1_final | 0.885 | 0.892 | 0.942 | 0.844 | 0.868 | 0.888 | 0.779 |
| mv1_step-8000 | 0.886 | 0.892 | 0.944 | 0.847 | 0.866 | 0.885 | 0.788 |
| mv1_final | 0.885 | 0.889 | 0.944 | 0.841 | 0.869 | 0.882 | **0.798** |
| mv2_step-12000 | 0.885 | 0.893 | 0.943 | 0.845 | 0.866 | 0.891 | 0.793 |
| **mv2_final** | **0.891** | **0.898** | **0.948** | **0.851** | **0.873** | **0.895** | 0.797 |

`mv2_final` is the new in-domain champion — beats every prior checkpoint
on every text/balloon/panel/character/face column. `mv1_final` still owns
`face` alone by a hair (0.798 vs 0.797) — within noise.

## MHA chapter-1 (out-of-distribution, n=10)

| model | text_any | balloon_any | panel | char | text | ball |
|-------|---------:|------------:|------:|-----:|-----:|-----:|
| magi_v2 baseline | 0.599 | 0.466 | **1.000** | 0.357 | 0.441 | 0.041 |
| v1_step-2000 | 0.514 | 0.605 | 0.925 | 0.316 | 0.300 | 0.574 |
| v1_final | 0.465 | 0.559 | 0.938 | 0.202 | 0.254 | 0.538 |
| mv1_step-8000 | 0.744 | 0.737 | 0.973 | 0.470 | 0.791 | **0.767** |
| mv1_final | 0.744 | 0.734 | 0.973 | 0.482 | 0.777 | 0.747 |
| **mv2_step-12000** | **0.772** | **0.746** | 0.997 | **0.550** | 0.771 | 0.690 |
| mv2_final | 0.765 | 0.745 | 0.998 | 0.542 | 0.755 | 0.696 |

`mv2_step-12000` is the new OOD champion on the collapsed super-classes
(`text_any`, `balloon_any`) and on `character`. `mv1_step-8000` still
owns tight `ball` (0.767 vs 0.690) — mv2 traded some tight-balloon
precision for better character detection and region-level recall.

### Key findings

* **v1 (Manga109-only) overfits to the Manga109 distribution.** Peak MHA
  is at step-2000, monotonically declining after. `v1_final` MHA text is
  *worse* than baseline (0.465 vs 0.599).
* **A small Western pseudo-label mix (mv1, ~5 %) eliminates the
  regression.** MHA scores climb monotonically then plateau — no decline.
  Mv1 delivers +0.28 text and +0.18 balloon on MHA vs `v1_final`.
* **A larger Western pseudo-label mix (mv2, ~24 %) pushes both frontiers
  further.** In-domain: `mv2_final` beats mv1's best across the board.
  OOD: `mv2_step-12000` adds +0.028 text and +0.009 balloon over mv1, and
  a chunky +0.068 in character (0.482 → 0.550).
* Diminishing returns are visible: mv1→mv2 gains are ~1/10 the size of
  v1→mv1 gains, despite 6× more Western data.
* **Recommended production checkpoints:**
  - **`magi-v2-ultra-merged-v2/step-12000`** — best OOD (MHA) balance
  - **`magi-v2-ultra-merged-v2/final`** — best in-domain (Manga109) if
    you don't care about the small OOD regression from step-12000

## Reproducing

Only `magi-v2-ultra-merged-v2/step-12000` is still on disk. The other
checkpoints in these tables, including `merged-v2/final`, were deleted on
2026-12-22, so the command below needs them retrained first.

Run comparison end-to-end:

```bash
python scripts/eval_magi_v2_ultra_vs_baseline.py \
  --checkpoint-path 'v1_step-2000:models/finetune/magi-v2-ultra-v1/step-2000' \
  --checkpoint-path 'v1_final:models/finetune/magi-v2-ultra-v1/final' \
  --checkpoint-path 'merged_step-8000:models/finetune/magi-v2-ultra-merged-v1/step-8000' \
  --checkpoint-path 'merged_final:models/finetune/magi-v2-ultra-merged-v1/final'
```

Add more `--checkpoint-path label:path` pairs to widen the table.
