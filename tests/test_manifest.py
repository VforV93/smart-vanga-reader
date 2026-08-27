from svr.core.schema import Annotation, Box
from svr.detect.io import write_predictions
from svr.reader.manifest import (
    PageSpec,
    build_manifest,
    detect_filler_pages,
    pages_from_dir,
    reveal_boxes,
)


def test_front_matter_run_detected():
    # MHA chapter 1 shape: five ≤2-panel pages up front, then the story.
    counts = [1, 2, 2, 1, 2, 5, 2, 1, 1, 5, 3, 5, 4, 6, 5]
    assert detect_filler_pages(counts) == {1, 2, 3, 4, 5}


def test_front_matter_stops_at_first_dense_page():
    # A splash story page (1 panel) in the middle should NOT be flagged.
    counts = [1, 2, 5, 1, 5, 4]  # page 4 is a mid-chapter splash
    assert detect_filler_pages(counts) == {1, 2}


def test_last_page_flagged_when_low_panel():
    counts = [5, 6, 4, 5, 1]
    assert detect_filler_pages(counts) == {5}


def test_last_page_not_flagged_when_dense():
    counts = [5, 6, 4, 5]
    assert detect_filler_pages(counts) == set()


def test_chapter_with_no_front_or_back_matter():
    counts = [5, 6, 4, 5, 7, 6]
    assert detect_filler_pages(counts) == set()


def test_empty_chapter():
    assert detect_filler_pages([]) == set()


def test_all_low_panel_chapter():
    # Degenerate: every page is ≤2. Whole thing is filler.
    counts = [1, 2, 1, 2]
    assert detect_filler_pages(counts) == {1, 2, 3, 4}


# ── reveal_boxes ─────────────────────────────────────────────────────────


def _b(cls, x1, y1, x2, y2):
    return Box(cls=cls, xyxy=(x1, y1, x2, y2), score=0.9)


def test_reveal_drops_balloon_shell_that_holds_a_text_box():
    # magi_v2_ultra shape: shell + tight lettering. Only the lettering is
    # covered, so the bubble art stays readable underneath.
    shell = _b("speech_balloon", 0, 0, 100, 100)
    text = _b("text", 20, 30, 80, 70)
    assert reveal_boxes([shell, text]) == [text]


def test_reveal_keeps_balloon_shell_with_no_text_inside():
    # magi_v2 shape: shells only. The shell has to stay revealable or the
    # chapter has nothing to click through.
    shell = _b("speech_balloon", 0, 0, 100, 100)
    assert reveal_boxes([shell]) == [shell]


def test_reveal_keeps_shell_when_text_merely_overlaps_it():
    # A caption clipping the corner of a bubble must not consume it.
    shell = _b("speech_balloon", 0, 0, 100, 100)
    text = _b("text", 90, 90, 190, 190)
    assert reveal_boxes([shell, text]) == [shell, text]


def test_reveal_keeps_every_text_in_a_multi_utterance_balloon():
    shell = _b("speech_balloon", 0, 0, 100, 200)
    top = _b("text", 20, 10, 80, 80)
    bottom = _b("text", 20, 110, 80, 180)
    assert reveal_boxes([shell, top, bottom]) == [top, bottom]


def test_reveal_excludes_unordered_classes():
    # Panels are ordered separately; character/face/tail/sfx have no
    # reading position at all and render as static overlays.
    boxes = [
        _b("panel", 0, 0, 500, 500),
        _b("character", 10, 10, 200, 400),
        _b("face", 40, 30, 90, 90),
        _b("tail", 120, 100, 150, 130),
        _b("sfx", 300, 300, 400, 340),
        _b("text", 200, 50, 280, 90),
    ]
    assert [b.cls for b in reveal_boxes(boxes)] == ["text"]


# ── build_manifest ───────────────────────────────────────────────────────


def _write_page(tmp_path, boxes, *, width=500, height=800):
    """Stage a one-page chapter and return (pred_dir, pages).

    No image file exists: the page list carries the dimensions, which is
    exactly the upload-flow situation build_manifest now serves.
    """
    pred_dir = tmp_path / "preds"
    write_predictions(
        [Annotation(image="001.webp", width=width, height=height, boxes=boxes)],
        pred_dir,
    )
    return pred_dir, [PageSpec("001.webp", width, height)]


def test_manifest_texts_hold_reveal_units_only(tmp_path):
    boxes = [
        _b("panel", 0, 0, 500, 400),
        _b("speech_balloon", 50, 50, 250, 200),
        _b("text", 80, 90, 220, 160),
        _b("face", 300, 250, 360, 320),
        _b("tail", 140, 200, 170, 230),
        _b("character", 280, 220, 420, 390),
    ]
    pred_dir, pages = _write_page(tmp_path, boxes)
    page = build_manifest(pred_dir, pages)["pages"][0]

    assert [t["cls"] for t in page["panels"][0]["texts"]] == ["text"]


def test_manifest_marks_reveal_units_in_the_flat_box_list(tmp_path):
    boxes = [
        _b("panel", 0, 0, 500, 400),
        _b("speech_balloon", 50, 50, 250, 200),
        _b("text", 80, 90, 220, 160),
        _b("face", 300, 250, 360, 320),
    ]
    pred_dir, pages = _write_page(tmp_path, boxes)
    page = build_manifest(pred_dir, pages)["pages"][0]

    # Every detection survives into `boxes`; `reveal` is what splits the
    # click-through sequence from the static overlays.
    assert {b["cls"] for b in page["boxes"]} == {"panel", "speech_balloon", "text", "face"}
    assert [b["cls"] for b in page["boxes"] if b["reveal"]] == ["text"]


def test_manifest_reveal_candidate_outside_every_panel_stays_an_overlay(tmp_path):
    # A chapter title floating in the margin belongs to no panel, so it
    # can never be revealed — but it must still be drawable.
    boxes = [
        _b("panel", 0, 400, 500, 800),
        _b("text", 100, 20, 400, 90),
    ]
    pred_dir, pages = _write_page(tmp_path, boxes)
    page = build_manifest(pred_dir, pages)["pages"][0]

    assert page["panels"][0]["texts"] == []
    assert [b["reveal"] for b in page["boxes"] if b["cls"] == "text"] == [False]


# ── partial manifests (progressive detection) ────────────────────────────


def _staged_chapter(tmp_path, n_pages, detected):
    """A chapter of ``n_pages`` real images with the first ``detected`` panelled.

    Mirrors what the worker's scratch dir looks like partway through
    detection: every page downloaded, only a prefix predicted.
    """
    from PIL import Image

    pred_dir = tmp_path / "preds"
    pages_dir = tmp_path / "pages"
    pages_dir.mkdir()
    pred_dir.mkdir()
    for i in range(1, n_pages + 1):
        Image.new("RGB", (500, 800), "white").save(pages_dir / f"{i:03d}.png")
    write_predictions(
        [
            Annotation(
                image=f"{i:03d}.png",
                width=500,
                height=800,
                boxes=[
                    _b("panel", 0, 0, 500, 260),
                    _b("panel", 0, 260, 500, 520),
                    _b("panel", 0, 520, 500, 800),
                ],
            )
            for i in range(1, detected + 1)
        ],
        pred_dir,
    )
    return pred_dir, pages_from_dir(pages_dir)


def test_undetected_pages_are_emitted_as_pending(tmp_path):
    pred_dir, pages = _staged_chapter(tmp_path, n_pages=7, detected=5)
    manifest = build_manifest(pred_dir, pages, batch_size=5)

    # The chapter's true length is known from the first batch — that is
    # what lets the reader show "page 3/7" before page 7 exists.
    assert len(manifest["pages"]) == 7
    assert [p.get("pending", False) for p in manifest["pages"]] == [
        False, False, False, False, False, True, True
    ]
    assert manifest["complete"] is False
    assert manifest["batch_size"] == 5


def test_pending_pages_carry_real_dimensions(tmp_path):
    pred_dir, pages = _staged_chapter(tmp_path, n_pages=3, detected=1)
    pending = build_manifest(pred_dir, pages, batch_size=1)["pages"][2]

    # Read from the image header, so the placeholder is laid out at the
    # same aspect ratio the real page will occupy.
    assert (pending["width"], pending["height"]) == (500, 800)
    assert pending["panels"] == [] and pending["boxes"] == []


def test_page_order_and_length_survive_the_fill_in(tmp_path):
    pred_dir, pages = _staged_chapter(tmp_path, n_pages=6, detected=2)
    partial = build_manifest(pred_dir, pages, batch_size=2)

    # Detect the rest; the reader keeps its page indices across the swap,
    # so names and positions must not move.
    write_predictions(
        [
            Annotation(image=f"{i:03d}.png", width=500, height=800, boxes=[])
            for i in range(3, 7)
        ],
        pred_dir,
    )
    full = build_manifest(pred_dir, pages, batch_size=2)

    assert [p["image"] for p in partial["pages"]] == [p["image"] for p in full["pages"]]
    assert full["complete"] is True
    assert not any(p.get("pending") for p in full["pages"])


def test_back_matter_is_not_flagged_while_pages_are_missing(tmp_path):
    """The last *detected* page is not the last page of the chapter.

    Flagging it as credits would drop a real story page out of the
    reading flow until the next batch corrected itself.
    """
    from PIL import Image

    pred_dir = tmp_path / "preds"
    pages_dir = tmp_path / "pages"
    pages_dir.mkdir()
    for i in range(1, 5):
        Image.new("RGB", (500, 800), "white").save(pages_dir / f"{i:03d}.png")
    write_predictions(
        [
            Annotation(
                image="001.png",
                width=500,
                height=800,
                boxes=[_b("panel", 0, 0, 500, 400), _b("panel", 0, 400, 500, 800),
                       _b("panel", 0, 200, 250, 400)],
            ),
            # Only one panel: would trip the back-matter rule if we
            # pretended this were the end of the chapter.
            Annotation(
                image="002.png",
                width=500,
                height=800,
                boxes=[_b("panel", 0, 0, 500, 800)],
            ),
        ],
        pred_dir,
    )

    pages = build_manifest(pred_dir, pages_from_dir(pages_dir), batch_size=2)["pages"]
    assert pages[1].get("skip", False) is False


def test_complete_chapter_still_flags_back_matter(tmp_path):
    counts = [5, 6, 4, 1]
    assert detect_filler_pages(counts, closed=True) == {4}
    assert detect_filler_pages(counts, closed=False) == set()


def test_pages_from_dir_orders_and_filters(tmp_path):
    from PIL import Image

    pages_dir = tmp_path / "pages"
    pages_dir.mkdir()
    Image.new("RGB", (300, 400), "white").save(pages_dir / "002.png")
    Image.new("RGB", (500, 800), "white").save(pages_dir / "001.webp")
    (pages_dir / "notes.txt").write_text("not a page")
    (pages_dir / "cover.psd").write_bytes(b"raw")

    specs = pages_from_dir(pages_dir)

    assert [s.name for s in specs] == ["001.webp", "002.png"]
    assert (specs[0].width, specs[0].height) == (500, 800)
    assert (specs[1].width, specs[1].height) == (300, 400)


def test_batch_size_defaults_to_the_whole_chapter(tmp_path):
    pred_dir, pages = _staged_chapter(tmp_path, n_pages=4, detected=4)
    manifest = build_manifest(pred_dir, pages)
    assert manifest["batch_size"] == 4
    assert manifest["complete"] is True
