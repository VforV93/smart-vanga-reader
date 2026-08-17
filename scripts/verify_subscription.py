"""Does a Play Billing purchase entitle a device secret *we* registered?

The source has no login. Entitlement is attached to a device secret by
presenting a Google Play purchase — ``purchase_data`` (the order JSON)
and ``signature`` (Google's RSA signature over it). The app does this
itself after a reinstall, via the "restore purchases" flow, which is the
one case where a *freshly registered* secret gets entitled from an
existing purchase. That is the same shape as our case, which is why this
might work at all.

It might also not. The source could bind the entitlement to the device
that bought it, or move rather than share it. This script answers that
in one run, before any plumbing is built on the assumption:

    .venv/bin/python scripts/verify_subscription.py --purchase data/purchase.json

The proof is a before/after on a chapter known to be subscription-only.
Refused before, served after, and the answer is yes.

Exit status is the verdict: 0 entitled, 1 not. A "no" is information,
not a crash, so nothing here raises on a bad answer.

**The purchase pair is a credential.** It is read from a file, never
logged, and only ever fingerprinted in output. Keep it under ``data/``,
which is git-ignored.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from svr.download.base import SourceError
from svr.download.mangaplus import MangaPlusClient
from svr.download.mangaplus.client import MangaPlusApiError

# Jujutsu Kaisen: three free chapters, everything after them
# subscription-only. A clean before/after subject.
DEFAULT_TITLE_ID = 100034


def _fingerprint(value: str) -> str:
    """Identify a credential in logs without disclosing it."""
    return f"{len(value)} chars, sha256:{hashlib.sha256(value.encode()).hexdigest()[:12]}"


def _load_purchase(path: Path) -> tuple[str, str]:
    """Read the Play Billing pair captured from the app.

    Expected shape, both values exactly as the app sent them::

        {"purchase_data": "{\\"orderId\\":...}", "signature": "base64..."}
    """
    try:
        blob = json.loads(path.read_text())
    except FileNotFoundError:
        sys.exit(f"No purchase file at {path}. Capture it from the app first.")
    except json.JSONDecodeError as e:
        sys.exit(f"{path} is not valid JSON: {e}")

    data = blob.get("purchase_data") or blob.get("purchaseData")
    signature = blob.get("signature")
    if not data or not signature:
        sys.exit(
            f"{path} needs both 'purchase_data' and 'signature'. "
            f"Found: {sorted(blob)}"
        )
    # purchase_data is JSON-as-a-string. Accept it pre-parsed too, since
    # a capture tool may have expanded it.
    if isinstance(data, dict):
        data = json.dumps(data, separators=(",", ":"))
    return data, signature


def _pick_locked_chapter(client: MangaPlusClient, title_id: int, chapter_id: int | None):
    """A chapter the source is expected to refuse, plus one it won't."""
    detail = client.title_detail(title_id)
    locked = [c for c in detail.chapters if c.locked]
    free = [c for c in detail.chapters if not c.locked]

    print(f"  series: {detail.title.name!r}  region={detail.region_code}")
    print(f"  {len(free)} readable / {len(locked)} subscription-only")

    if chapter_id is not None:
        match = next((c for c in detail.chapters if c.chapter_id == chapter_id), None)
        if match is None:
            sys.exit(f"Chapter {chapter_id} is not in {detail.title.name!r}")
        return match
    if not locked:
        sys.exit(
            f"{detail.title.name!r} has no subscription-only chapters — "
            f"nothing to prove. Pick another title with --title-id."
        )
    return locked[0]


def _probe(client: MangaPlusClient, chapter) -> tuple[bool, str]:
    """Try to read a chapter. Returns (served, explanation)."""
    try:
        pages = client.chapter_pages(chapter.chapter_id)
        return True, f"{len(pages.pages)} pages"
    except MangaPlusApiError as e:
        return False, e.detail()
    except SourceError as e:
        return False, f"{type(e).__name__}: {e}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--purchase",
        type=Path,
        default=Path("data/purchase.json"),
        help="JSON file holding purchase_data + signature (default: %(default)s)",
    )
    parser.add_argument(
        "--title-id",
        type=int,
        default=DEFAULT_TITLE_ID,
        help="Series to test against (default: %(default)s)",
    )
    parser.add_argument(
        "--chapter-id", type=int, help="Test this chapter instead of the first locked one"
    )
    parser.add_argument(
        "--device-id",
        help="Reuse an existing device id instead of registering a new one",
    )
    parser.add_argument(
        "--first-purchase",
        action="store_true",
        help="Use the initial-purchase endpoint instead of restore",
    )
    parser.add_argument(
        "--save",
        type=Path,
        default=Path("data/entitled_device.json"),
        help="Where to record the entitled identity on success",
    )
    args = parser.parse_args(argv)

    purchase_data, signature = _load_purchase(args.purchase)

    print("== credential (never printed in full)")
    print(f"  purchase_data: {_fingerprint(purchase_data)}")
    print(f"  signature:     {_fingerprint(signature)}")

    client = MangaPlusClient(device_id=args.device_id)
    secret = client.ensure_secret()
    print(f"\n== device\n  id:     {client.device_id}\n  secret: {secret}")

    print("\n== finding a subscription-only chapter")
    chapter = _pick_locked_chapter(client, args.title_id, args.chapter_id)
    print(f"  testing: {chapter.name} (id={chapter.chapter_id})")

    print("\n== BEFORE attaching the subscription")
    served_before, why_before = _probe(client, chapter)
    print(f"  {'SERVED' if served_before else 'REFUSED'}: {why_before}")
    if served_before:
        print(
            "\n  This chapter is readable without a subscription, so it proves\n"
            "  nothing. Pick a locked one with --chapter-id and re-run."
        )
        return 1

    endpoint = "subscription" if args.first_purchase else "subscription_restore"
    print(f"\n== attaching via {endpoint}")
    try:
        client.attach_subscription(
            purchase_data, signature, restore=not args.first_purchase
        )
        print("  accepted")
    except MangaPlusApiError as e:
        print(f"  REJECTED: {e.detail()}")
        print(
            "\n  The purchase was not accepted for this device. Worth trying\n"
            "  --first-purchase, in case only that endpoint takes a replay."
        )
        return 1
    except SourceError as e:
        print(f"  FAILED: {type(e).__name__}: {e}")
        return 1

    print("\n== AFTER attaching the subscription")
    served_after, why_after = _probe(client, chapter)
    print(f"  {'SERVED' if served_after else 'REFUSED'}: {why_after}")

    if not served_after:
        print(
            "\nVERDICT: no. The purchase attached but the chapter is still\n"
            "refused — entitlement is most likely bound to the device that\n"
            "bought it, and cannot be lent to a server."
        )
        return 1

    args.save.parent.mkdir(parents=True, exist_ok=True)
    args.save.write_text(
        json.dumps({"device_id": client.device_id, "secret": secret}, indent=2)
    )
    print(
        f"\nVERDICT: yes. A subscription can entitle a secret we registered.\n"
        f"Entitled identity written to {args.save} — keep it, re-registering\n"
        f"would throw the entitlement away.\n"
        f"\nCheck your phone still works: if the app has been signed out, the\n"
        f"entitlement moved rather than being shared, which changes the plan."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
