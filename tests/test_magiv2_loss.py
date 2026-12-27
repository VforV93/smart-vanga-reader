"""Classes a corpus never annotated must not be trained on its pages."""

import json

import pytest

from svr.finetune.train.magiv2_dataset import CorpusSpec, MagiV2UltraDataConfig, load_samples
from svr.finetune.train.magiv2_format import CLASS_ORDER, LABEL2ID, boxes_to_hf_target

TAIL = LABEL2ID["tail"]
PANEL = {"cls": "panel", "xyxy": [0, 0, 50, 50]}


def _corpus(root, boxes):
    (root / "labels").mkdir(parents=True)
    (root / "images").mkdir()
    (root / "images" / "p.jpg").touch()
    page = {"image": "p.jpg", "width": 100, "height": 100, "boxes": boxes}
    (root / "labels" / "p.json").write_text(json.dumps(page))
    return root


def test_each_page_keeps_its_own_corpus_unlabelled_classes(tmp_path):
    a = CorpusSpec(_corpus(tmp_path / "a", [PANEL]), unlabelled_classes=("tail",))
    b = CorpusSpec(_corpus(tmp_path / "b", [PANEL]))
    samples = load_samples(MagiV2UltraDataConfig([a, b]))
    assert [s["unlabelled_classes"] for s in samples] == [("tail",), ()]


def test_boxes_for_an_unlabelled_class_are_rejected(tmp_path):
    root = _corpus(tmp_path / "a", [{"cls": "tail", "xyxy": [0, 0, 5, 5]}])
    with pytest.raises(ValueError, match="has boxes for unlabelled"):
        load_samples(MagiV2UltraDataConfig([CorpusSpec(root, unlabelled_classes=("tail",))]))


def test_only_pages_the_tail_overlay_covers_teach_tails(tmp_path):
    root, overlay = _corpus(tmp_path / "a", [PANEL]), tmp_path / "tails" / "labels"
    page = json.loads((root / "labels" / "p.json").read_text())
    for name in ("none_found", "not_searched"):
        (root / "labels" / f"{name}.json").write_text(json.dumps(page))
    overlay.mkdir(parents=True)
    tail = {"cls": "tail", "xyxy": [0, 0, 5, 5]}
    (overlay / "p.json").write_text(json.dumps({"boxes": [tail]}))
    (overlay / "none_found.json").write_text(json.dumps({"boxes": []}))

    spec = CorpusSpec(root, tail_overlay_root=overlay.parent, unlabelled_classes=("tail",))
    samples = load_samples(MagiV2UltraDataConfig([spec]))  # in file name order
    assert [s["unlabelled_classes"] for s in samples] == [(), ("tail",), ()]
    assert [tail in s["boxes"] for s in samples] == [False, False, True]


def test_a_missing_overlay_is_rejected(tmp_path):
    root = _corpus(tmp_path / "a", [PANEL])
    with pytest.raises(FileNotFoundError, match="overlay"):
        load_samples(MagiV2UltraDataConfig([CorpusSpec(root, tail_overlay_root=tmp_path / "x")]))


def test_a_misspelt_class_is_rejected(tmp_path):
    root = _corpus(tmp_path / "a", [PANEL])
    with pytest.raises(ValueError, match="unknown unlabelled"):
        load_samples(MagiV2UltraDataConfig([CorpusSpec(root, unlabelled_classes=("tails",))]))


def _loss(unlabelled_first_page):
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    pytest.importorskip("scipy")
    from transformers import ConditionalDetrConfig

    from svr.finetune.train.magiv2_loss import masked_detection_loss

    torch.manual_seed(0)
    config = ConditionalDetrConfig(
        num_labels=len(CLASS_ORDER), auxiliary_loss=True, decoder_layers=3,
        use_pretrained_backbone=False,
    )
    layers = torch.randn(3, 2, 12, len(CLASS_ORDER), requires_grad=True)
    coords = torch.rand(3, 2, 12, 4) * 0.4 + 0.3
    labels = [
        boxes_to_hf_target([PANEL], 100, 100, unlabelled_first_page),
        boxes_to_hf_target([PANEL], 100, 100, ()),
    ]
    loss, _, _ = masked_detection_loss(
        layers[-1], labels, torch.device("cpu"), coords[-1], config, layers, coords
    )
    loss.backward()
    return loss.item(), layers.grad


def test_unlabelled_class_gets_no_gradient_on_its_page_only():
    plain_loss, plain = _loss(())
    masked_loss, masked = _loss(("tail",))
    assert masked_loss < plain_loss
    assert (plain[:, 0, :, TAIL] != 0).all()
    assert (masked[:, 0, :, TAIL] == 0).all()
    # Nothing else moves: other classes on that page, and every class on the other page.
    others = [i for i in range(len(CLASS_ORDER)) if i != TAIL]
    assert masked[:, 0][..., others].equal(plain[:, 0][..., others])
    assert masked[:, 1].equal(plain[:, 1])
