"""Fine-tuning workspace.

Goal: give the detector a real supervision signal for text-vs-sfx
(and eventually speech/thought/narration), which the stock magi_v2
does not provide — it emits a single flat ``text`` class.

Dataset coverage right now:

    manga109s   Manga109-s (87 books, ~19k pages, permits commercial
                use of results). Provides frame/text/body/face natively,
                and ships an annotations_COO/ layer that gives us SFX
                polygons.
    ms92        MS92/MangaSegmentation (RLE seg masks keyed to Manga109
                filenames — usable against the Manga109-s subset).
                Adds a ``balloon`` region class distinct from ``text``.

Not included:
    manga109    full 109-book set — pending access request.
    ebdtheque   too small (100 pgs) and mostly non-manga; skipped.
    dcm772      Western Golden-Age comics; domain mismatch, skipped.

What this package produces:
    ``svr-finetune prepare {manga109s,ms92}`` converts the raw dataset
    into per-page ``svr.labels.schema.Annotation`` JSONs under
    ``data/finetune/<name>/labels/``, using the same on-disk schema
    the eval pipeline already understands. The training loop itself
    is a next step — build the dataset first, inspect it, then pick
    an architecture.
"""
