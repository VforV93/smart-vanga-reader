"""The labeler without the network or the GPU: Claude Code and SAM are both stand-ins."""

from __future__ import annotations

import base64
import io
import json
import sys
from dataclasses import replace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from svr_labeler.claude import (
    Answer,
    LabelerError,
    PlanLimitReached,
    PlanWindow,
    ask_claude_code,
    detect,
    parse_boxes,
    read_result,
)
from svr_labeler.config import LabelerSettings
from svr_labeler.corpus import PlanGuard, label_corpus, page_list
from svr_labeler.imaging import resized_size
from svr_labeler.labeler import Labeler, Options
from svr_labeler.masks import mask_to_polygon
from svr_labeler.prompt import build_prompt, response_schema
from svr_labeler.review import suggest
from svr_labeler.server import create_app

from svr.core.schema import Annotation, Box, load_dir

OPTIONS = Options(
    model="claude-opus-5-6",
    effort="medium",
    classes=("panel", "balloon"),
    instructions="Find things.",
    outlines=True,
    find_tails=False,
)
WITH_TAILS = replace(OPTIONS, classes=("panel", "balloon", "tail"), find_tails=True)
ANSWER = {"panel": [[0, 0, 100, 0, 100, 200, 0, 180]], "balloon": [[10, 10, 50, 60]]}


def message(answer: dict) -> Answer:
    return Answer(answer, input_tokens=1000, output_tokens=2000, plan=())


class FakeClient:
    """Plays back answers and records what was asked."""

    def __init__(self, *answers: Answer) -> None:
        self._queue = list(answers)
        self.requests: list[tuple] = []

    def __call__(self, *request) -> Answer:
        self.requests.append(request)
        return self._queue.pop(0)


class FakeSegmenter:
    def polygons(self, _image, boxes):
        return [[[x1, y1], [x2, y1], [x2, y2]] for x1, y1, x2, y2 in boxes]


@pytest.fixture
def settings(tmp_path) -> LabelerSettings:
    labels, pages = tmp_path / "labels/chapter-1", tmp_path / "pages"
    labels.mkdir(parents=True)
    pages.mkdir()
    Image.new("RGB", (100, 200), "white").save(pages / "001.png")
    shapes = [
        {"label": "panel", "points": [[0, 0], [100, 200]]},
        {"label": "speech_balloon", "points": [[10, 10], [50, 60]]},
    ]
    (labels / "001.json").write_text(
        json.dumps(
            {"imagePath": "001.png", "imageWidth": 100, "imageHeight": 200, "shapes": shapes}
        )
    )
    return LabelerSettings(
        _env_file=None,
        eval_labels_dir=labels,
        eval_pages_dir=pages,
        predictions_dir=tmp_path / "predictions",
        output_dir=tmp_path / "out",
    )


def make_labeler(settings: LabelerSettings, client: FakeClient) -> Labeler:
    return Labeler(settings, FakeSegmenter(), ask=client)


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ((800, 1200), (800, 1200)),
        ((1654, 1170), (1654, 1170)),
        # From the resolution table in Anthropic's vision guide.
        ((3840, 2160), (2576, 1449)),
        ((2160, 3840), (1449, 2576)),
    ],
)
def test_resized_size(size, expected):
    assert resized_size(*size) == expected


def test_boxes_are_scaled_clamped_and_checked():
    raw = {"text": [[0, 0, 50, 100], [40, 90, 70, 120], [1, 2, 3], [30, 30, 30, 40]]}
    boxes, polygons, dropped = parse_boxes(raw, ["text"], sent=(50, 100), page=(100, 200))
    assert [b.xyxy for b in boxes] == [(0, 0, 100, 200), (80, 180, 100, 200)]
    assert polygons == [None, None]
    assert dropped == 2


def test_a_slanted_panel_keeps_its_corners():
    raw = {"panel": [[0, 0, 50, 10, 50, 100, 0, 80], [0, 0, 50, 100], [1, 2, 3, 4, 5, 6, 7]]}
    boxes, polygons, dropped = parse_boxes(raw, ["panel"], sent=(50, 100), page=(100, 200))
    assert [b.xyxy for b in boxes] == [(0, 0, 100, 200)]
    assert polygons == [[[0, 0], [100, 20], [100, 200], [0, 160]]]
    assert dropped == 2  # a plain box, and an odd number of coordinates


def test_prompt_and_schema_follow_the_chosen_classes():
    prompt = build_prompt("Find things.", ["panel", "sfx"], 800, 1200)
    assert "panel, sfx" in prompt
    assert "800 pixels wide and 1200 pixels high" in prompt
    schema = response_schema(["panel", "sfx"])
    assert schema["required"] == ["panel", "sfx"]
    assert set(schema["properties"]) == {"panel", "sfx"}


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    """Put a stand-in ``claude`` on the PATH that prints one result event."""

    def install(result: dict):
        folder = tmp_path / "bin"
        folder.mkdir()
        script = folder / "claude"
        script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys\n"
            "seen = {'args': sys.argv[1:], 'env': dict(os.environ), 'stdin': sys.stdin.read()}\n"
            f"pathlib.Path({str(tmp_path / 'seen.json')!r}).write_text(json.dumps(seen))\n"
            f"print({json.dumps({'type': 'result', **result})!r})\n"
        )
        script.chmod(0o755)
        monkeypatch.setenv("PATH", str(folder))
        return lambda: json.loads((tmp_path / "seen.json").read_text())

    return install


def test_pages_go_through_the_plan_and_never_the_api(fake_claude, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "would-be-billed")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "would-be-billed")
    usage = {"input_tokens": 5, "cache_read_input_tokens": 7, "output_tokens": 9}
    seen = fake_claude({"is_error": False, "structured_output": ANSWER, "usage": usage})

    found = detect(
        ask_claude_code,
        Image.new("RGB", (100, 200)),
        "001.png",
        classes=OPTIONS.classes,
        instructions=OPTIONS.instructions,
        model=OPTIONS.model,
        effort=OPTIONS.effort,
    )
    assert [b.cls for b in found.annotation.boxes] == ["panel", "balloon"]
    assert (found.input_tokens, found.output_tokens) == (12, 9)

    call = seen()
    assert not [name for name in call["env"] if name.startswith("ANTHROPIC_")]
    assert "--bare" not in call["args"]
    assert call["args"][call["args"].index("--model") + 1] == OPTIONS.model
    assert call["args"][call["args"].index("--tools") + 1] == ""
    image, text = json.loads(call["stdin"])["message"]["content"]
    assert image["source"]["media_type"] == "image/jpeg"
    assert "100 pixels wide and 200 pixels high" in text["text"]


@pytest.mark.parametrize(
    ("result", "shown"),
    [
        ({"is_error": True, "result": "Failed to authenticate: expired"}, "claude auth login"),
        ({"is_error": True, "result": "You've hit your limit"}, "hit your limit"),
        ({"is_error": False, "result": "Sorry", "usage": {}}, "without usable boxes"),
    ],
)
def test_claude_code_failures_are_explained(fake_claude, result, shown):
    fake_claude(result)
    with pytest.raises(LabelerError, match=shown):
        ask_claude_code("", "Find things.", {}, "claude-opus-5-6", "low")


def test_a_missing_claude_code_is_explained(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(LabelerError, match="not installed"):
        ask_claude_code("", "Find things.", {}, "claude-opus-5-6", "low")


def test_polygon_ignores_holes_and_specks():
    mask = np.zeros((100, 100), dtype=bool)
    mask[20:80, 20:80] = True
    mask[40:50, 40:50] = False  # lettering
    mask[2:4, 2:4] = True  # speck
    polygon = mask_to_polygon(mask)
    assert sorted(polygon) == [[20, 20], [20, 79], [79, 20], [79, 79]]
    assert mask_to_polygon(np.zeros((10, 10), dtype=bool)) is None


def test_a_dropped_page_is_saved_in_the_training_layout(settings):
    labeler = make_labeler(settings, FakeClient(message(ANSWER)))
    labeler.label_file(Image.new("RGB", (100, 200)), "../my page.jpg", OPTIONS)

    (saved,) = load_dir(settings.output_dir / "labels", kind="predictions").values()
    assert saved.image.startswith("my_page-")
    assert (settings.output_dir / "images" / saved.image).exists()
    assert [b.cls for b in saved.boxes] == ["panel", "balloon"]


def test_saved_eval_pages_are_not_asked_for_twice(settings):
    client = FakeClient(message(ANSWER), message(ANSWER))
    labeler = make_labeler(settings, client)
    assert labeler.label_page("001.png", OPTIONS)["reused"] is False
    assert labeler.label_page("001.png", OPTIONS)["reused"] is True
    assert len(client.requests) == 1
    labeler.label_page("001.png", OPTIONS, force=True)
    assert len(client.requests) == 2


def test_saved_answers_come_back_after_a_reload(settings):
    labeler = make_labeler(settings, FakeClient(message(ANSWER)))
    assert labeler.saved_page("001.png", OPTIONS) is None
    assert labeler.saved_scores() is None
    labeler.label_page("001.png", OPTIONS)

    client = FakeClient()  # any request to Claude would fail
    reloaded = make_labeler(settings, client)
    saved = reloaded.saved_page("001.png", OPTIONS)
    assert saved["current"] is True
    assert all("polygon" in box for box in saved["boxes"])
    assert reloaded.saved_scores()["pages"] == 1

    other = replace(OPTIONS, instructions="Find other things.")
    assert reloaded.saved_page("001.png", other)["current"] is False


def test_scores_compare_claude_with_available_baselines(settings):
    baseline = settings.predictions_dir / "magi_v3_lora_v2/chapter-1"
    baseline.mkdir(parents=True)
    page = {"image": "001.png", "width": 100, "height": 200, "boxes": []}
    (baseline / "001.json").write_text(json.dumps(page))
    labeler = make_labeler(settings, FakeClient(message(ANSWER)))
    assert labeler.scores(OPTIONS)["pages"] == 0

    labeler.label_page("001.png", OPTIONS)
    scores = labeler.scores(OPTIONS)
    claude, magi = scores["rows"]
    assert claude["classes"]["panel"]["f1"] == 1.0
    assert claude["classes"]["balloon"]["f1"] == 1.0  # speech_balloon counts as balloon
    assert magi["mean_f1"] == 0.0


def test_the_page_can_label_a_file(settings):
    client = TestClient(create_app(settings, make_labeler(settings, FakeClient(message(ANSWER)))))
    buffer = io.BytesIO()
    Image.new("RGB", (100, 200)).save(buffer, format="PNG")
    body = {
        "filename": "page.png",
        "image_base64": base64.b64encode(buffer.getvalue()).decode(),
        "options": {
            "model": "claude-opus-5-6",
            "effort": "low",
            "classes": ["balloon", "panel"],
            "instructions": "Find things.",
            "outlines": True,
            "find_tails": False,
        },
    }
    result = client.post("/api/label", json=body)
    assert result.status_code == 200
    assert "polygon" in result.json()["boxes"][1]

    body["image_base64"] = base64.b64encode(b"not an image").decode()
    assert client.post("/api/label", json=body).status_code == 422


def test_tails_come_from_panel_crops_not_the_whole_page(settings):
    whole_page = {
        "panel": [[0, 0, 100, 0, 100, 100, 0, 100], [0, 100, 100, 100, 100, 200, 0, 200]],
        "balloon": [],
        "tail": [[1, 1, 9, 9]],
    }
    # The second crop starts at y = 99 (a 1 pixel margin) and is enlarged 4 times.
    asked = []

    def ask(_image, prompt, _schema, _model, _effort):
        asked.append(prompt)
        return message(whole_page if len(asked) == 1 else {"tail": [[40, 80, 80, 120]]})

    labeler = Labeler(settings, FakeSegmenter(), ask=ask)
    without = labeler.label_page("001.png", replace(WITH_TAILS, find_tails=False))
    assert not [b for b in without["boxes"] if b["cls"] == "tail"]

    page = labeler.label_page("001.png", WITH_TAILS)
    assert len(asked) == 3  # the saved page is kept; only its two panels are asked about
    assert "400 pixels wide and 404 pixels high" in asked[1]
    tails = [b["xyxy"] for b in page["boxes"] if b["cls"] == "tail"]
    assert tails == [[10, 20, 20, 30], [10, 119, 20, 129]]

    assert labeler.label_page("001.png", WITH_TAILS)["reused"] is True
    assert labeler.waiting(WITH_TAILS)["001.png"]["tail"] == 2


def test_the_first_answer_survives_a_failed_tail_search(settings):
    def ask(_image, _prompt, schema, _model, _effort):
        if schema["required"] == ["tail"]:
            raise LabelerError("You've hit your limit")
        return message({**ANSWER, "tail": []})

    labeler = Labeler(settings, FakeSegmenter(), ask=ask)
    with pytest.raises(LabelerError):
        labeler.label_page("001.png", WITH_TAILS)
    assert labeler.saved_page("001.png", WITH_TAILS) is not None


def test_a_loosely_drawn_tail_is_not_suggested_again():
    labels = page_of(("tail", (100, 100, 120, 120)))
    found = page_of(("tail", (110, 105, 122, 118)), ("tail", (300, 100, 312, 112)))
    assert [s.index for s in suggest(labels, found, rejected=[])] == [1]


def page_of(*boxes: tuple) -> Annotation:
    return Annotation("p.png", 1000, 1000, [Box(cls, xyxy) for cls, xyxy in boxes])


def test_only_what_the_labels_lack_is_suggested():
    labels = page_of(("speech_balloon", (0, 0, 100, 100)), ("character", (200, 200, 300, 400)))
    found = page_of(
        ("balloon", (2, 2, 100, 100)),  # same thing, coarser class name
        ("character", (200, 210, 300, 400)),
        ("character", (600, 200, 700, 400)),
        ("face", (200, 200, 300, 390)),  # overlaps a character but is its own thing
    )
    suggestions = suggest(labels, found, rejected=[])
    assert [(s.index, s.box.cls, s.replaces) for s in suggestions] == [
        (2, "character", None),
        (3, "face", None),
    ]
    rejected = [Box("character", (602, 200, 700, 400))]
    assert [s.index for s in suggest(labels, found, rejected)] == [3]


def test_lettering_with_another_class_is_a_correction_not_a_second_box():
    labels = page_of(("text", (0, 0, 50, 50)), ("text", (100, 0, 150, 50)))
    found = page_of(("text", (0, 0, 50, 50)), ("sfx", (100, 2, 150, 50)))
    (only,) = suggest(labels, found, rejected=[])
    assert (only.box.cls, only.replaces) == ("sfx", 1)


def test_a_finished_review_replaces_the_truth_but_not_the_original_file(settings):
    original = settings.eval_labels_dir / "001.json"
    before = original.read_bytes()
    answer = {"panel": [], "balloon": [[10, 10, 50, 60], [60, 100, 90, 150]]}
    labeler = make_labeler(settings, FakeClient(message(answer)))
    labeler.label_page("001.png", OPTIONS)
    client = TestClient(create_app(settings, labeler))

    asked = {
        "model": OPTIONS.model,
        "effort": OPTIONS.effort,
        "classes": list(OPTIONS.classes),
        "instructions": OPTIONS.instructions,
        "outlines": True,
        "find_tails": False,
    }
    opened = client.post("/api/review/open", json={"page": "001.png", "options": asked}).json()
    (suggestion,) = opened["suggestions"]
    assert suggestion["polygon"]

    body = {"page": "001.png", "rejected": [], "done": False}
    body["labels"] = [*opened["labels"], {k: suggestion[k] for k in ("cls", "xyxy", "polygon")}]
    assert client.post("/api/review/save", json=body).json() == {"reviewed": []}
    assert len(labeler.truth["001.png"].boxes) == 2  # unfinished work is not scored

    client.post("/api/review/save", json={**body, "done": True})
    assert labeler.scores(OPTIONS)["reviewed"] == 1
    assert labeler.scores(OPTIONS)["rows"][0]["classes"]["balloon"]["f1"] == 1.0
    assert original.read_bytes() == before

    reloaded = make_labeler(settings, FakeClient())
    assert [b.cls for b in reloaded.truth["001.png"].boxes] == [
        "panel",
        "speech_balloon",
        "balloon",
    ]
    assert reloaded.review("001.png", OPTIONS)["suggestions"] == []


def test_a_rejected_suggestion_stays_away(settings):
    answer = {"panel": [], "balloon": [[60, 100, 90, 150]]}
    labeler = make_labeler(settings, FakeClient(message(answer)))
    labeler.label_page("001.png", OPTIONS)
    opened = labeler.review("001.png", OPTIONS)
    assert len(opened["suggestions"]) == 1
    labeler.save_review("001.png", opened["labels"], opened["suggestions"], done=False)
    assert labeler.review("001.png", OPTIONS)["suggestions"] == []


def test_a_box_without_area_is_refused(settings):
    client = TestClient(create_app(settings, make_labeler(settings, FakeClient())))
    flat = {"cls": "panel", "xyxy": [5, 5, 5, 9]}
    body = {"page": "001.png", "labels": [flat], "rejected": [], "done": True}
    assert client.post("/api/review/save", json=body).status_code == 422


def test_only_hand_labelled_pages_are_served(settings):
    client = TestClient(create_app(settings, make_labeler(settings, FakeClient())))
    assert client.get("/api/eval/001.png/image").status_code == 200
    assert client.get("/api/eval/..%2Fsecret.png/image").status_code == 404
    assert client.get("/api/eval/002.png/labels").status_code == 404


def test_new_pages_are_reviewed_apart_from_the_test_pages(settings):
    Image.new("RGB", (100, 200)).save(settings.eval_pages_dir / "002.png")
    labeler = make_labeler(settings, FakeClient(message(ANSWER)))
    client = TestClient(create_app(settings, labeler))
    config = client.get("/api/config").json()
    assert (config["eval_pages"], config["new_pages"]) == (["001.png"], ["002.png"])
    assert client.get("/api/eval/002.png/labels").json()["boxes"] == []

    labeler.label_page("002.png", OPTIONS)
    opened = labeler.review("002.png", OPTIONS)
    assert opened["labels"] == []  # nothing counts until the user accepts it
    assert [s["cls"] for s in opened["suggestions"]] == ["panel", "balloon"]
    labeler.save_review("002.png", opened["suggestions"], [], done=True)

    labels = settings.eval_labels_dir
    (saved,) = load_dir(labels.with_name("chapter-1-train"), kind="predictions").values()
    assert [b.cls for b in saved.boxes] == ["panel", "balloon"]
    assert not labels.with_name("chapter-1-reviewed").exists()

    reloaded = make_labeler(settings, FakeClient())
    assert reloaded.reviewed == {"002.png"}
    assert list(reloaded.truth) == ["001.png"]  # so it is never scored
    assert reloaded.scores(OPTIONS)["reviewed"] == 0
    assert len(reloaded.labels("002.png").boxes) == 2


def limits(status: str, *used: float) -> dict:
    windows = {str(i): {"utilization": u, "resetsAt": 1000 * (i + 1)} for i, u in enumerate(used)}
    info = {"status": status, "resetsAt": 1000, "unifiedWindows": windows}
    return {"type": "rate_limit_event", "rate_limit_info": info}


def test_plan_usage_and_a_reached_limit_are_read_from_the_output():
    usage = {"input_tokens": 1, "output_tokens": 1}
    fine = {"type": "result", "structured_output": {}, "usage": usage}
    lines = [json.dumps(limits("allowed", 0.1, 0.4)), json.dumps(fine)]
    assert read_result("\n".join(lines), "").plan == (PlanWindow(0.1, 1000), PlanWindow(0.4, 2000))

    refused = {"type": "result", "is_error": True, "result": "You've hit your limit"}
    lines = [json.dumps(limits("rejected", 1.0)), json.dumps(refused)]
    with pytest.raises(PlanLimitReached) as caught:
        read_result("\n".join(lines), "")
    assert caught.value.resets_at == 1000


def test_the_guard_pauses_near_a_limit_and_retries_after_one():
    now = [0.0]
    replies = [
        Answer({}, 1, 1, (PlanWindow(0.5, 100), PlanWindow(0.85, 500))),
        PlanLimitReached("limit", 2000),
        Answer({"n": 3}, 1, 1, (PlanWindow(0.0, 9000),)),
    ]
    asked_at = []

    def ask():
        asked_at.append(now[0])
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def sleep(seconds):
        now[0] += seconds

    guard = PlanGuard(ask, 0.8, clock=lambda: now[0], sleep=sleep)
    guard()
    assert guard().data == {"n": 3}  # the refused request is asked again, not lost
    assert asked_at == [0, 560, 2060]


@pytest.fixture
def corpus(tmp_path):
    source = tmp_path / "corpus"
    for folder in ("images", "labels"):
        (source / folder).mkdir(parents=True)
    for stem in ("a__1", "a__2", "b__1"):
        Image.new("RGB", (100, 200)).save(source / "images" / f"{stem}.png")
        page = {"image": f"{stem}.png", "width": 100, "height": 200, "boxes": []}
        (source / "labels" / f"{stem}.json").write_text(json.dumps(page))
    return source


def test_a_corpus_run_mixes_series_and_resumes(settings, corpus, tmp_path):
    assert page_list(corpus) == ["a__1.png", "b__1.png", "a__2.png"]
    client, out = FakeClient(*[message(ANSWER)] * 3), tmp_path / "out"
    guard = PlanGuard(client, 0.8)
    labeler = make_labeler(settings, guard)
    label_corpus(labeler, guard, corpus, out, OPTIONS, parallel=1, limit=2, tails_only=False)
    assert {p.stem for p in (out / "labels").iterdir()} == {"a__1", "b__1"}

    assert not label_corpus(
        labeler, guard, corpus, out, OPTIONS, parallel=1, limit=None, tails_only=False
    )
    assert len(client.requests) == 3
    assert set(load_dir(out / "labels", kind="predictions")) == set(page_list(corpus))
    assert all((out / "images" / name).exists() for name in page_list(corpus))

    other = replace(OPTIONS, instructions="Find other things.")
    with pytest.raises(LabelerError, match="other settings"):
        label_corpus(labeler, guard, corpus, out, other, parallel=1, limit=None, tails_only=False)


def test_a_tails_only_run_searches_the_sources_panels_and_skips_empty_pages(
    settings, corpus, tmp_path
):
    labels = corpus / "labels/a__1.json"
    page = json.loads(labels.read_text())
    page["boxes"] = [
        {"cls": "panel", "xyxy": [0, 0, 100, 100], "score": 1.0},
        {"cls": "text", "xyxy": [10, 10, 30, 30], "score": 1.0},
    ]
    labels.write_text(json.dumps(page))
    before = labels.read_text()
    client, out = FakeClient(message({"tail": [[40, 40, 80, 80]]})), tmp_path / "tails"
    guard = PlanGuard(client, 0.8)
    options = replace(OPTIONS, classes=("tail",), outlines=False, find_tails=True)

    for _ in range(2):  # the second run finds nothing left to ask
        labeler = make_labeler(settings, guard)
        assert not label_corpus(
            labeler, guard, corpus, out, options, parallel=1, limit=None, tails_only=True
        )
    assert len(client.requests) == 1  # one panel, and the two empty pages are left out
    saved = load_dir(out / "labels", kind="predictions")
    assert {name: [b.cls for b in a.boxes] for name, a in saved.items()} == {"a__1.png": ["tail"]}
    assert labels.read_text() == before


def test_a_corpus_run_stops_when_every_page_fails(settings, corpus, tmp_path):
    def ask(*_request):
        raise LabelerError("not signed in")

    guard = PlanGuard(ask, 0.8)
    failed = label_corpus(
        make_labeler(settings, guard),
        guard,
        corpus,
        tmp_path / "out",
        OPTIONS,
        parallel=1,
        limit=None,
        tails_only=False,
    )
    assert len(failed) == 3


def test_a_finished_review_is_exported_instead_of_claudes_answer(settings, tmp_path):
    for name in ("002.png", "003.png", "004.png"):
        Image.new("RGB", (100, 200)).save(settings.eval_pages_dir / name)
    labeler = make_labeler(settings, FakeClient(*[message(ANSWER)] * 3))
    for name in ("002.png", "003.png", "004.png"):
        labeler.label_page(name, OPTIONS)
    labeler.save_review("003.png", [{"cls": "sfx", "xyxy": [1, 1, 9, 9]}], [], done=True)

    assert labeler.export_new_pages(tmp_path / "out", "mha__1", {"004"}, OPTIONS) == 2
    pages = load_dir(tmp_path / "out/labels", kind="predictions")
    assert [b.cls for b in pages["mha__1__002.png"].boxes] == ["panel", "balloon"]
    assert [b.cls for b in pages["mha__1__003.png"].boxes] == ["sfx"]
    assert (
        "pseudo_labeled"
        in json.loads((tmp_path / "out/labels/mha__1__002.json").read_text())["flags"]
    )
