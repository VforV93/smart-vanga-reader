"""``svr-labeler``: serve the page, label files, or score Claude on the hand labels."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from PIL import Image

from svr_labeler.claude import EFFORTS, MODELS, LabelerError, ask_claude_code
from svr_labeler.config import LabelerSettings, get_settings
from svr_labeler.corpus import PlanGuard, claim, label_corpus
from svr_labeler.labeler import Labeler, Options
from svr_labeler.masks import BalloonSegmenter
from svr_labeler.prompt import CLASSES, DEFAULT_INSTRUCTIONS
from svr_labeler.scoring import SCORED_CLASSES
from svr_labeler.tails import TAIL_INSTRUCTIONS


def _build_parser(settings: LabelerSettings) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="svr-labeler", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="Open the drag-and-drop page.")
    serve.add_argument("--port", type=int, default=8100)

    asking = argparse.ArgumentParser(add_help=False)
    asking.add_argument("--model", choices=list(MODELS), default=settings.model)
    asking.add_argument("--effort", choices=EFFORTS, default=settings.effort)
    asking.add_argument("--classes", nargs="+", choices=CLASSES, default=list(CLASSES))
    asking.add_argument("--prompt", type=Path, help="Text file replacing the instructions.")
    asking.add_argument("--no-outlines", action="store_true", help="Skip SAM; boxes only.")
    asking.add_argument(
        "--no-tails", action="store_true", help="Skip the extra request per panel for tails."
    )

    label = commands.add_parser("label", parents=[asking], help="Label image files.")
    label.add_argument("pages", nargs="+", type=Path)

    for name, text in (
        ("eval", "Label the hand-labelled pages and print the score."),
        ("new", "Label the rest of the chapter, ready for review."),
    ):
        chapter = commands.add_parser(name, parents=[asking], help=text)
        chapter.add_argument("--limit", type=int, help="Only the first N pages.")
        chapter.add_argument("--force", action="store_true", help="Ask again for saved pages.")

    corpus = commands.add_parser(
        "corpus", parents=[asking], help="Label every page of a training corpus into a new one."
    )
    corpus.add_argument("source", type=Path, help="Corpus whose pages to label.")
    corpus.add_argument("--out", type=Path, required=True)
    corpus.add_argument("--limit", type=int, help="Only the next N unlabelled pages.")
    corpus.add_argument("--parallel", type=int, default=3, help="Pages at the same time.")
    corpus.add_argument(
        "--pause-at", type=float, default=0.8, help="Pause at this share of a plan limit."
    )
    corpus.add_argument(
        "--tails-only",
        action="store_true",
        help="Find only tails, inside the panels the source already has, as an overlay.",
    )

    export = commands.add_parser(
        "export", parents=[asking], help="Add the chapter's new pages to a training corpus."
    )
    export.add_argument("--out", type=Path, required=True)
    export.add_argument("--prefix", required=True, help="Such as series__chapter-1.")
    export.add_argument("--skip", nargs="*", default=[], help="Pages to leave out, such as 001.")
    return parser


def _options(args: argparse.Namespace) -> Options:
    return Options(
        model=args.model,
        effort=args.effort,
        classes=[c for c in CLASSES if c in args.classes],
        instructions=args.prompt.read_text() if args.prompt else DEFAULT_INSTRUCTIONS,
        outlines=not args.no_outlines,
        find_tails=not args.no_tails,
    )


def _report(page: dict) -> None:
    seconds = page["claude"]["seconds"] + page.get("tails", {}).get("seconds", 0)
    source = "saved" if page["reused"] else f"{seconds:.1f} s"
    print(f"{page['image']}: {len(page['boxes'])} boxes ({source}) -> {page['saved_to']}")


def format_scores(scores: dict) -> str:
    lines = [
        f"{scores['pages']} pages scored. {scores['reviewed']} pages have reviewed labels.",
        "Precision / recall at IoU 0.5:",
        "",
        f"{'':<24}" + "".join(f"{cls:>13}" for cls in SCORED_CLASSES) + f"{'mean F1':>10}",
    ]
    for row in scores["rows"]:
        cells = "".join(
            f"{c['precision']:>7.2f} /{c['recall']:>4.2f}"
            for c in (row["classes"][cls] for cls in SCORED_CLASSES)
        )
        lines.append(f"{row['name']:<24}{cells}{row['mean_f1']:>10.2f}")
    return "\n".join(lines)


def main() -> None:
    settings = get_settings()
    args = _build_parser(settings).parse_args()
    guard = PlanGuard(ask_claude_code, args.pause_at) if args.command == "corpus" else None
    labeler = Labeler(settings, BalloonSegmenter(settings.sam_model), ask=guard or ask_claude_code)

    if args.command == "serve":
        import uvicorn

        from svr_labeler.server import create_app

        # Loopback only: anyone who can reach the page can use up the plan's limits.
        print(f"Labeler on http://localhost:{args.port}")
        uvicorn.run(create_app(settings, labeler), host="127.0.0.1", port=args.port)
        return

    options = _options(args)
    try:
        if args.command == "label":
            for path in args.pages:
                _report(labeler.label_file(Image.open(path), path.name, options))
        elif guard is not None:
            if args.tails_only:
                options = replace(
                    options,
                    classes=["tail"],
                    instructions=TAIL_INSTRUCTIONS,
                    outlines=False,
                    find_tails=True,
                )
            failed = label_corpus(
                labeler,
                guard,
                args.source,
                args.out,
                options,
                parallel=args.parallel,
                limit=args.limit,
                tails_only=args.tails_only,
            )
            sys.exit(1 if failed else 0)
        elif args.command == "export":
            claim(args.out, options)
            count = labeler.export_new_pages(args.out, args.prefix, set(args.skip), options)
            print(f"{count} pages added to {args.out}")
        else:
            pages = labeler.truth if args.command == "eval" else labeler.new_pages
            for name in sorted(pages)[: args.limit]:
                _report(labeler.label_page(name, options, force=args.force))
            if args.command == "eval":
                print("\n" + format_scores(labeler.scores(options)))
    except LabelerError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
