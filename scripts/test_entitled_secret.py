"""Does a device secret grabbed from the app read subscription-only chapters?

Entitlement attaches to a device secret. If a subscription was bought in
the app, that app's secret — visible as ``?secret=…`` on every one of its
API calls — is entitled. This script tests whether that secret, reused
from anywhere, can read a chapter the source otherwise locks.

    .venv/bin/python scripts/test_entitled_secret.py --secret <secret>

It reads a known subscription-only chapter (Jujutsu Kaisen #45 by
default). Served means the secret carries the entitlement and can be
handed to the worker as-is. Refused means the entitlement is bound to
more than the secret, and the purchase-restore route in
``verify_subscription.py`` is the fallback.

Exit status is the verdict: 0 entitled, 1 not.

The secret is a bearer credential — it is not printed in full.
"""

from __future__ import annotations

import argparse
import hashlib
import sys

from svr.download.base import SourceError
from svr.download.mangaplus import MangaPlusClient
from svr.download.mangaplus.client import MangaPlusApiError

# Jujutsu Kaisen: chapters past #003 are subscription-only, so any of
# them is a clean test of whether a secret carries the entitlement.
DEFAULT_TITLE_ID = 100034
DEFAULT_CHAPTER_NAME = "#045"


def _fingerprint(value: str) -> str:
    return f"{len(value)} chars, sha256:{hashlib.sha256(value.encode()).hexdigest()[:12]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--secret", help="Device secret copied from the app's API calls"
    )
    src.add_argument(
        "--secret-file",
        type=argparse.FileType("r"),
        help="Read the secret from a file, so it never appears on a command line",
    )
    parser.add_argument("--title-id", type=int, default=DEFAULT_TITLE_ID)
    parser.add_argument(
        "--chapter-name",
        default=DEFAULT_CHAPTER_NAME,
        help="Which chapter to test (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    secret = (args.secret or args.secret_file.read()).strip()
    if not secret:
        sys.exit("The secret is empty.")

    print(f"== secret: {_fingerprint(secret)}")
    client = MangaPlusClient(secret=secret)

    print("\n== resolving the chapter")
    try:
        detail = client.title_detail(args.title_id)
    except SourceError as e:
        sys.exit(f"Could not load series {args.title_id}: {e}")

    chapter = next(
        (c for c in detail.chapters if c.name == args.chapter_name), None
    )
    if chapter is None:
        sys.exit(f"{detail.title.name!r} has no chapter {args.chapter_name!r}")
    print(f"  series:  {detail.title.name!r}  region={detail.region_code}")
    print(f"  chapter: {chapter.name}  locked-for-anon={chapter.locked}")

    print("\n== attempting to read it")
    try:
        pages = client.chapter_pages(chapter.chapter_id)
    except MangaPlusApiError as e:
        print(f"  REFUSED: {e.detail()}")
    except SourceError as e:
        print(f"  REFUSED: {type(e).__name__}: {e}")
    else:
        print(f"  SERVED: {len(pages.pages)} pages")
        print(
            "\nVERDICT: yes. This secret carries the subscription. Hand it to\n"
            "the worker (SVR_MANGAPLUS_SECRET) and locked chapters download\n"
            "like any other. Keep the secret — it is the entitlement."
        )
        return 0

    print(
        "\nVERDICT: no. The secret alone does not unlock the chapter, so the\n"
        "entitlement is bound to more than it. Fall back to\n"
        "verify_subscription.py, which attaches a captured purchase to a\n"
        "secret we register."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
