import json

import pytest

from svr.labels.schema import (
    CLASSES,
    PAGE_FLAGS,
    Box,
    load_labelme,
    load_predictions,
)


def test_classes_include_character():
    assert "character" in CLASSES


def test_text_is_a_canonical_class():
    """`text` is a first-class label — tight text bbox, co-labeled with
    a balloon shape when inside a bubble or standalone for floating text
    (chapter titles). Historically an eval pseudo-class only."""
    from svr.labels.schema import TEXT_CLASSES

    assert "text" in CLASSES
    assert "text" in TEXT_CLASSES  # participates in --text-any collapse
    # Box construction accepts the class name (regression: it used to
    # only be allowed via _EVAL_PSEUDO_CLASSES).
    Box(cls="text", xyxy=(0, 0, 10, 10))


def test_labelme_loader_accepts_text_class(tmp_path):
    doc = {
        "imagePath": "007.webp",
        "imageWidth": 800,
        "imageHeight": 1200,
        "shapes": [
            {"label": "speech_balloon", "points": [[10, 10], [200, 100]]},
            # Tight text bbox inside the balloon above.
            {"label": "text", "points": [[30, 20], [180, 80]]},
            # Standalone text (chapter title, no container).
            {"label": "text", "points": [[300, 300], [500, 340]]},
        ],
    }
    p = tmp_path / "007.json"
    p.write_text(json.dumps(doc))
    ann = load_labelme(p)
    assert sum(1 for b in ann.boxes if b.cls == "text") == 2
    assert sum(1 for b in ann.boxes if b.cls == "speech_balloon") == 1


def test_page_flag_vocabulary():
    assert PAGE_FLAGS == frozenset({"splash", "double_spread"})


def test_box_rejects_unknown_class():
    with pytest.raises(ValueError, match="unknown class"):
        Box(cls="villain", xyxy=(0, 0, 10, 10))


def test_labelme_loader_reads_page_flags(tmp_path):
    doc = {
        "imagePath": "003.webp",
        "imageWidth": 800,
        "imageHeight": 1200,
        "flags": {"splash": True, "double_spread": False, "typo": True},
        "shapes": [
            {"label": "panel", "points": [[10, 10], [100, 100]]},
            {"label": "character", "points": [[20, 20], [50, 80]]},
            # Filtered out: unknown class name.
            {"label": "background", "points": [[0, 0], [5, 5]]},
        ],
    }
    p = tmp_path / "003.json"
    p.write_text(json.dumps(doc))

    ann = load_labelme(p)
    assert ann.image == "003.webp"
    assert ann.flags == frozenset({"splash"})  # typo dropped, false dropped
    assert len(ann.boxes) == 2
    assert {b.cls for b in ann.boxes} == {"panel", "character"}


def test_labelme_loader_normalizes_image_path_to_basename(tmp_path):
    doc = {
        "imagePath": "../../raw/mha/chapter-1/010.webp",
        "imageWidth": 800,
        "imageHeight": 1200,
        "shapes": [{"label": "panel", "points": [[0, 0], [10, 10]]}],
    }
    p = tmp_path / "010.json"
    p.write_text(json.dumps(doc))
    assert load_labelme(p).image == "010.webp"


def test_labelme_loader_collapses_polygon_to_bbox(tmp_path):
    doc = {
        "imagePath": "004.webp",
        "imageWidth": 100,
        "imageHeight": 100,
        "shapes": [
            {"label": "speech_balloon", "points": [[10, 20], [40, 15], [30, 60], [5, 55]]},
        ],
    }
    p = tmp_path / "004.json"
    p.write_text(json.dumps(doc))
    ann = load_labelme(p)
    assert ann.boxes[0].xyxy == (5.0, 15.0, 40.0, 60.0)


def test_predictions_loader_round_trip(tmp_path):
    doc = {
        "image": "005.webp",
        "width": 800,
        "height": 1200,
        "flags": ["splash", "not_a_flag"],
        "boxes": [
            {"cls": "sfx", "xyxy": [0, 0, 20, 20], "score": 0.7},
        ],
    }
    p = tmp_path / "005.json"
    p.write_text(json.dumps(doc))
    ann = load_predictions(p)
    assert ann.flags == frozenset({"splash"})
    assert ann.boxes[0].score == 0.7
