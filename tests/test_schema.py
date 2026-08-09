import json

import pytest

from svr.labels.schema import (
    BOX_FLAGS,
    CLASSES,
    PAGE_FLAGS,
    Box,
    load_labelme,
    load_predictions,
)


def test_classes_include_character():
    assert "character" in CLASSES


def test_flag_vocabularies():
    assert "bleed" in BOX_FLAGS
    assert PAGE_FLAGS == frozenset({"splash", "double_spread"})


def test_box_accepts_valid_flag():
    b = Box(cls="panel", xyxy=(0, 0, 10, 10), flags=frozenset({"bleed"}))
    assert "bleed" in b.flags


def test_box_rejects_unknown_flag():
    with pytest.raises(ValueError, match="unknown box flag"):
        Box(cls="panel", xyxy=(0, 0, 10, 10), flags=frozenset({"nonsense"}))


def test_box_rejects_unknown_class():
    with pytest.raises(ValueError, match="unknown class"):
        Box(cls="villain", xyxy=(0, 0, 10, 10))


def test_labelme_loader_preserves_flags(tmp_path):
    doc = {
        "imagePath": "003.webp",
        "imageWidth": 800,
        "imageHeight": 1200,
        "flags": {"splash": True, "double_spread": False, "typo": True},
        "shapes": [
            {
                "label": "panel",
                "points": [[10, 10], [100, 100]],
                "flags": {"bleed": True, "wrong": True},
            },
            {
                "label": "character",
                "points": [[20, 20], [50, 80]],
                "flags": {"bleed": False},
            },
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
    panel = next(b for b in ann.boxes if b.cls == "panel")
    char = next(b for b in ann.boxes if b.cls == "character")
    assert panel.flags == frozenset({"bleed"})  # unknown flag dropped
    assert char.flags == frozenset()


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
            {"cls": "sfx", "xyxy": [0, 0, 20, 20], "score": 0.7, "flags": ["bleed", "junk"]},
        ],
    }
    p = tmp_path / "005.json"
    p.write_text(json.dumps(doc))
    ann = load_predictions(p)
    assert ann.flags == frozenset({"splash"})
    assert ann.boxes[0].flags == frozenset({"bleed"})
    assert ann.boxes[0].score == 0.7
