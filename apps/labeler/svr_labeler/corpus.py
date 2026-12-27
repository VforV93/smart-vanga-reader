"""Label a whole training corpus unattended, within the plan's limits.

Reads an existing corpus (``images/`` + ``labels/``) for its page list only and writes a
new one in the same layout, so both can be trained on and compared. With ``tails_only``
it also reads the panels, and writes an overlay holding nothing but tails. Every page is saved
as it finishes; running the same command again carries on where it stopped.
"""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import chain, zip_longest
from pathlib import Path

from PIL import Image

from svr.core.schema import Annotation, load_predictions
from svr_labeler.claude import Answer, Ask, LabelerError, PlanLimitReached
from svr_labeler.labeler import Labeler, Options, link

_RESET_SLACK = 60  # seconds, so a pause does not end just before the reset
_MAX_FAILURES_IN_A_ROW = 5  # an expired login or no network, not a difficult page


def log(text: str) -> None:
    print(f"{time.strftime('%d %b %H:%M:%S')}  {text}", flush=True)


class PlanGuard:
    """Wraps ``ask`` so it pauses near a limit and leaves the rest of the plan alone."""

    def __init__(
        self,
        ask: Ask,
        pause_at: float,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._ask = ask
        self._pause_at = pause_at
        self._clock = clock
        self._sleep = sleep
        self._resume_at = 0.0
        self._lock = threading.Lock()
        self.used: tuple[float, ...] = ()

    def __call__(self, *request) -> Answer:
        while True:
            while (left := self._resume_at - self._clock()) > 0:
                self._sleep(min(left, 60))
            try:
                answer = self._ask(*request)
            except PlanLimitReached as exc:
                self._pause(exc.resets_at, "The plan's limit is reached")
                continue
            self.used = tuple(window.used for window in answer.plan)
            full = [w for w in answer.plan if w.used >= self._pause_at]
            if full:
                reason = f"{max(w.used for w in full):.0%} of the plan's limit is used"
                self._pause(max(w.resets_at for w in full), reason)
            return answer

    def _pause(self, resets_at: float, reason: str) -> None:
        with self._lock:
            resume_at = resets_at + _RESET_SLACK
            if resume_at > max(self._resume_at, self._clock()):
                self._resume_at = resume_at
                until = time.strftime("%d %b %H:%M", time.localtime(resume_at))
                log(f"{reason}. Pausing until {until}.")


def page_list(source: Path) -> list[str]:
    """Image names, one series after another, so a partial run covers all of them."""
    series: dict[str, list[str]] = defaultdict(list)
    for path in sorted((source / "labels").glob("*.json")):
        series[path.stem.split("__")[0]].append(json.loads(path.read_text())["image"])
    return [name for name in chain.from_iterable(zip_longest(*series.values())) if name]


def label_corpus(
    labeler: Labeler,
    guard: PlanGuard,
    source: Path,
    out: Path,
    options: Options,
    *,
    parallel: int,
    limit: int | None,
    tails_only: bool,
) -> list[str]:
    """Label ``source`` into ``out`` and return the pages that failed."""
    claim(out, options)
    names = page_list(source)
    if tails_only:
        # A page the source left empty is not trained on. Tails alone would bring it in
        # and teach that it has no panels, text or characters.
        names = [name for name in names if _source_labels(source, name).boxes]
    todo = [name for name in names if not labeler.is_labelled(name, out / "labels", options)]
    log(f"{len(names) - len(todo)} of {len(names)} pages were already done.")
    todo = todo[:limit]
    failed: list[str] = []
    in_a_row = done = 0
    lock = threading.Lock()

    def label(name: str) -> None:
        nonlocal in_a_row, done
        if in_a_row >= _MAX_FAILURES_IN_A_ROW:
            return
        image = (source / "images" / name).resolve()
        try:
            if tails_only:
                labels = _source_labels(source, name)
                page = labeler.tails_into(Image.open(image), labels, out / "labels", options)
            else:
                page = labeler.label_into(Image.open(image), name, out / "labels", options)
        except (LabelerError, OSError) as exc:
            with lock:
                failed.append(name)
                in_a_row += 1
            log(f"FAILED {name}: {exc}")
            return
        link(image, out / "images" / name)
        with lock:
            in_a_row = 0
            done += 1
            used = " / ".join(f"{value:.0%}" for value in guard.used)
            log(f"{done}/{len(todo)} {name}: {len(page['boxes'])} boxes (plan used: {used})")

    with ThreadPoolExecutor(parallel) as pool:
        list(pool.map(label, todo))
    if in_a_row >= _MAX_FAILURES_IN_A_ROW:
        log("Stopped: too many failures in a row. Run the command again to carry on.")
    log(f"Finished: {done} pages labelled, {len(failed)} failed.")
    return failed


def _source_labels(source: Path, name: str) -> Annotation:
    return load_predictions(source / "labels" / f"{Path(name).stem}.json")


def claim(out: Path, options: Options) -> None:
    """Refuse to mix answers from different models or prompts in one corpus."""
    info = out / "run.json"
    run = {"run": options.run_name(), "instructions": options.instructions}
    if info.exists() and json.loads(info.read_text()) != run:
        raise LabelerError(f"{out} was labelled with other settings. Choose another folder.")
    out.mkdir(parents=True, exist_ok=True)
    info.write_text(json.dumps(run, indent=2))
