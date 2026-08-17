"""HTTP client for the MangaPlus app API.

MangaPlus publishes no official API. This talks to the endpoints the
Android app uses, which means two things worth stating plainly:

* **It can change without notice.** Field numbers, endpoint names and the
  device-registration handshake are all observed behaviour, not a
  contract. :mod:`svr.download.mangaplus.proto` skips unknown fields, so
  additions are survivable; removals are not, and surface as a
  :class:`~svr.download.base.ChapterNotFoundError`.
* **Every call needs a device secret.** An unregistered call does not
  return 401 — it returns a protobuf error popup titled *"Account
  Banned"*, which reads alarmingly and means nothing of the sort. That
  is simply what a missing ``secret`` looks like. Do not go hunting for
  a ban that isn't there.

Availability is region-scoped: the response carries a ``regionCode``
reflecting the caller's IP, and which chapters are served varies with it.
A worker in a different region than your laptop can legitimately see a
different catalogue.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from svr.download.base import (
    ChapterNotFoundError,
    ChapterUnavailableError,
    SourceError,
    SourceUnreachableError,
)
from svr.download.fetch import new_session
from svr.download.mangaplus import proto

logger = logging.getLogger(__name__)

API_BASE = "https://jumpg-api.tokyo-cdn.com/api"

# The app's own client identity. Sent verbatim: the API varies its
# response shape by app version, and these are the values the field
# numbers in `proto` were read against.
APP_VERSION = "237"
OS_NAME = "android"
OS_VERSION = "35"
USER_AGENT = "okhttp/4.12.0"

# Salt the app mixes into the device token to derive its security key.
# Extracted from the client; it is a fixed constant, not a secret we hold.
_SECURITY_SALT = "4Kin9vGg"

# A pre-entitled device secret, supplied out of band. Lifted from an app
# session that holds a paid subscription, it unlocks subscription-only
# chapters for every request that carries it. Read here so both the API
# (browse: locked status reflects entitlement) and the worker (download)
# pick it up without threading it through the source dispatcher.
_SECRET_ENV_VAR = "SVR_MANGAPLUS_SECRET"

# ErrorResult.action values that mean "this device secret is no good".
# Anything here triggers one re-registration; see `MangaPlusClient._call`.
_ACTION_UNAUTHORIZED = 1
_ACTION_MAINTENANCE = 2
_ACTION_GEOIP_BLOCKING = 3

# ``Chapter.chapterType`` is an access tier. The values are not
# documented anywhere; these are measured against the live service:
#
#   0  free — the opening chapters of every series
#   1  free to read, part of the "first read free" campaign. One Piece
#      marks 1184 of its 1190 chapters this way and all of them fetch.
#   3  subscription only. Jujutsu Kaisen, My Hero Academia and Oshi no
#      Ko mark everything past chapter 3 this way, and `manga_viewer`
#      refuses them with "Invalid user access(11301)".
#
# Only 3 is treated as locked; anything unrecognised is assumed
# readable, so a new tier degrades into the runtime error path rather
# than hiding chapters that would have worked.
CHAPTER_TYPE_SUBSCRIPTION = 3

# TitleLabels.releaseSchedule → a friendly publishing status. The enum
# (measured against the live service) runs DISABLED=0, then a run of
# cadences (EVERYDAY..OTHER = 1..7) that all mean "still running", then
# COMPLETED=8, ONE_SHOT=9, HIATUS=10. Anything unrecognised is "unknown"
# rather than guessed. Note this is MangaPlus's *publishing* state, which
# can read "completed" for a series they have finished serving even if the
# original still runs elsewhere.
RELEASE_SCHEDULE_STATUS: dict[int, str] = {
    0: "unknown",
    1: "ongoing", 2: "ongoing", 3: "ongoing", 4: "ongoing",
    5: "ongoing", 6: "ongoing", 7: "ongoing",
    8: "completed",
    9: "one-shot",
    10: "hiatus",
}


class MangaPlusApiError(SourceError):
    """The API answered with an error popup instead of a payload.

    ``str(e)`` is deliberately generic: the worker forwards it verbatim
    into ``JobError.message``, which the reader shows to the user, and
    the upstream popup is branded prose written by the source. The real
    text stays on :attr:`subject` / :attr:`body` for logs.
    """

    def __init__(self, subject: str, body: str, action: int) -> None:
        super().__init__("The chapter source refused the request.")
        self.subject = subject
        self.body = body
        self.action = action

    def detail(self) -> str:
        """The upstream text, for logging — never for display."""
        return f"{self.subject}: {self.body}" if self.subject else self.body


class RegionBlockedError(ChapterNotFoundError):
    """The content exists but is not served to this client's region."""


# ── Value types ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TitleRef:
    title_id: int
    name: str
    author: str
    language: str
    portrait_image_url: str | None


@dataclass(frozen=True)
class ChapterRef:
    chapter_id: int
    title_id: int
    name: str  # the source's own label, e.g. "#600" or "One-Shot"
    sub_title: str | None
    thumbnail_url: str | None
    start_timestamp: int
    end_timestamp: int
    # True when the source will only serve this chapter to a
    # subscriber. Listed but not fetchable — the reader shows it locked
    # rather than letting the user start a job that cannot finish.
    locked: bool = False


@dataclass(frozen=True)
class LanguageTitle:
    """One language a series is published in — a title in its own right.

    MangaPlus does not translate within a title: each language is a
    separate ``title_id`` with its own chapters. This is the mapping from
    the English title to its siblings, straight out of ``titleLanguages``.
    """

    language: str  # code, e.g. "esp"; "eng" for the entry with no field set
    title_id: int


@dataclass(frozen=True)
class TitleDetail:
    title: TitleRef
    overview: str | None
    chapters: list[ChapterRef]
    region_code: str | None
    viewing_period_description: str | None
    # Publishing status: "ongoing" | "completed" | "one-shot" | "hiatus"
    # | "unknown". From MangaPlus's release schedule — see
    # RELEASE_SCHEDULE_STATUS.
    status: str = "unknown"
    # Every language this series exists in, including itself. Empty for a
    # title MangaPlus lists no siblings for.
    language_titles: list[LanguageTitle] = field(default_factory=list)


@dataclass(frozen=True)
class ViewerPage:
    index: int  # 1-based
    url: str
    width: int
    height: int
    encryption_key: str | None


@dataclass(frozen=True)
class ChapterPages:
    title_id: int
    chapter_id: int
    title_name: str
    chapter_name: str
    sub_title: str | None
    pages: list[ViewerPage]


# ── Client ───────────────────────────────────────────────────────────────


class MangaPlusClient:
    """Talks to the MangaPlus app API, holding one device secret.

    The secret is obtained lazily on first use and reused for every later
    call. :meth:`rotate_device` throws it away and registers a new one.

    Rotation is automatic on an ``UNAUTHORIZED`` error, once per call.
    There is currently **no server-side per-device read limit** — a
    single secret re-reads the same chapter indefinitely, which is what
    the pipeline needs anyway since each chapter is downloaded once and
    then cached. Rotation exists so that a secret going bad (revoked,
    rate-limited, or a limit appearing later) degrades into one extra
    round-trip instead of a dead deployment.

    Thread-safe: registration is guarded so concurrent callers share one
    secret rather than racing to mint several.
    """

    def __init__(
        self,
        *,
        language: str = "eng",
        device_id: str | None = None,
        secret: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.language = language
        self.timeout = timeout
        self._device_id = device_id or str(uuid.uuid4())
        # A known secret skips registration entirely. This is how an
        # already-entitled device identity (e.g. one that bought a
        # subscription) is reused: registering would mint a fresh,
        # unentitled secret and throw the entitlement away. An explicit
        # argument wins; otherwise the environment supplies it.
        self._secret: str | None = secret or os.environ.get(_SECRET_ENV_VAR) or None
        # A secret supplied from outside is never rotated away on an auth
        # error: rotating registers a fresh, *unentitled* one, which would
        # silently downgrade a subscription to anonymous access. Better to
        # surface the failure so an expired secret is noticed.
        self._fixed_secret = self._secret is not None
        self._lock = threading.Lock()
        self._session = new_session(
            {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
        )

    # ── device identity ──────────────────────────────────────────────

    def _register(self) -> str:
        """Mint a device secret. Caller holds ``self._lock``."""
        token = hashlib.md5(self._device_id.encode()).hexdigest()
        security_key = hashlib.md5((token + _SECURITY_SALT).encode()).hexdigest()
        payload = self._call(
            "register",
            method="PUT",
            device_token=token,
            security_key=security_key,
            _authenticate=False,
        )
        secret = payload.get("registration_data", {}).get("device_secret")
        if not secret:
            raise MangaPlusApiError("register", "no device secret in response", 0)
        logger.info("mangaplus.registered device_id=%s", self._device_id)
        return secret

    def ensure_secret(self) -> str:
        """This client's device secret, registering one if needed.

        Public because an entitled secret is worth persisting: once a
        subscription is attached to it, re-registering would throw the
        entitlement away.
        """
        with self._lock:
            if self._secret is None:
                self._secret = self._register()
            return self._secret

    @property
    def device_id(self) -> str:
        """The id this client's secret was derived from."""
        return self._device_id

    def attach_subscription(
        self, purchase_data: str, signature: str, *, restore: bool = True
    ) -> dict[str, Any]:
        """Bind a Google Play subscription purchase to this device secret.

        The app has no login. Entitlement is granted by presenting a Play
        Billing purchase — ``purchase_data`` (the order JSON) and
        ``signature`` (Google's RSA signature over it) — which the source
        verifies before marking the calling secret as entitled.

        ``restore=True`` uses the endpoint the app calls after a
        reinstall, whose whole purpose is to entitle a *freshly
        registered* device from an existing purchase. That is the same
        shape as our case. ``restore=False`` uses the first-purchase
        endpoint, kept because which one accepts a replayed purchase is
        not something we can know without trying.

        Neither value is logged: together they are a bearer credential
        for a paid subscription.
        """
        return self._call(
            "subscription_restore" if restore else "subscription",
            method="PUT",
            purchase_data=purchase_data,
            signature=signature,
        )

    def rotate_device(self) -> str:
        """Discard the current device identity and register a fresh one.

        Returns the new secret. Safe to call concurrently — losers of the
        race reuse the winner's secret rather than registering again.
        """
        with self._lock:
            previous = self._secret
            self._device_id = str(uuid.uuid4())
            self._secret = None
            logger.warning("mangaplus.rotating_device previous_secret=%s", bool(previous))
            self._secret = self._register()
            return self._secret

    # ── transport ────────────────────────────────────────────────────

    def _call(
        self,
        path: str,
        *,
        method: str = "GET",
        _authenticate: bool = True,
        **params: Any,
    ) -> dict[str, Any]:
        """One API round-trip, returning the decoded ``success`` payload.

        Retries exactly once, after rotating the device, when the API
        says the secret is unauthorized.
        """
        for attempt in (1, 2):
            query: dict[str, Any] = {
                **{k: v for k, v in params.items() if v is not None},
                "os": OS_NAME,
                "os_ver": OS_VERSION,
                "app_ver": APP_VERSION,
            }
            if _authenticate:
                query["secret"] = self.ensure_secret()

            try:
                resp = self._session.request(
                    method, f"{API_BASE}/{path}", params=query, timeout=self.timeout
                )
                resp.raise_for_status()
            except Exception as e:
                raise SourceUnreachableError(f"Chapter source unreachable ({path}): {e}") from e

            message = proto.decode(resp.content, proto.RESPONSE)
            error = message.get("error")
            if error is None:
                success = message.get("success")
                if success is None:
                    raise ChapterNotFoundError(
                        f"Chapter source returned an unreadable response ({path})"
                    )
                return success

            popup = error.get("english_popup", {})
            action = error.get("action", 0)
            subject = popup.get("subject", "")
            body = popup.get("body", "") or error.get("debug_info", "")

            if action == _ACTION_GEOIP_BLOCKING:
                raise RegionBlockedError(
                    "This chapter is not available in this region."
                )
            if (
                action == _ACTION_UNAUTHORIZED
                and _authenticate
                and attempt == 1
                and not self._fixed_secret
            ):
                logger.warning("mangaplus.unauthorized path=%s — rotating device", path)
                self.rotate_device()
                continue
            if action == _ACTION_UNAUTHORIZED and self._fixed_secret:
                # A configured secret was rejected — expired or revoked.
                # Say so plainly rather than rotating to an unentitled one.
                logger.warning("mangaplus.fixed_secret_rejected path=%s", path)
            if action == _ACTION_MAINTENANCE:
                raise SourceUnreachableError(
                    "The chapter source is temporarily unavailable."
                )
            failure = MangaPlusApiError(subject, body, action)
            # The only place the upstream wording is recorded: it never
            # reaches the user, so without this it would be lost entirely.
            logger.warning(
                "mangaplus.api_error path=%s action=%s detail=%s",
                path,
                action,
                failure.detail(),
            )
            raise failure

        raise MangaPlusApiError("unauthorized", "device rotation did not help", 1)

    # ── endpoints ────────────────────────────────────────────────────

    def fetch_catalogue(self) -> list[TitleRef]:
        """Every title the search screen knows about, all languages.

        There is no query endpoint — the app downloads this list and
        filters locally, so we do the same. Roughly 400–600 KB.
        """
        payload = self._call(
            "title_list/search", lang=self.language, clang=self.language
        )
        groups = payload.get("search_view", {}).get("all_titles_group", [])
        titles: list[TitleRef] = []
        seen: set[int] = set()
        for group in groups:
            for raw in group.get("titles", []):
                ref = _title_ref(raw)
                # The same title can appear under several groups.
                if ref.title_id not in seen:
                    seen.add(ref.title_id)
                    titles.append(ref)
        return titles

    def title_detail(self, title_id: int) -> TitleDetail:
        payload = self._call(
            "title_detailV3",
            title_id=title_id,
            lang=self.language,
            clang=self.language,
        )
        view = payload.get("title_detail_view")
        if not view:
            raise ChapterNotFoundError(f"Series {title_id} not found")
        return TitleDetail(
            title=_title_ref(view.get("title", {})),
            overview=view.get("overview"),
            chapters=[_chapter_ref(c) for c in view.get("chapters", [])],
            region_code=view.get("region_code"),
            viewing_period_description=view.get("viewing_period_description"),
            status=RELEASE_SCHEDULE_STATUS.get(
                view.get("title_labels", {}).get("release_schedule", 0), "unknown"
            ),
            language_titles=[
                LanguageTitle(
                    language=proto.LANGUAGE_CODES.get(tl.get("language", 0), "unknown"),
                    title_id=tl["title_id"],
                )
                for tl in view.get("title_languages", [])
                if tl.get("title_id")
            ],
        )

    def chapter_pages(
        self, chapter_id: int, *, quality: str = "super_high", split: bool = False
    ) -> ChapterPages:
        """Resolve a chapter to its ordered page image URLs.

        Image URLs are signed and expire in about a week, so they are
        worth fetching but not worth storing.
        """
        try:
            payload = self._call(
                "manga_viewer",
                chapter_id=chapter_id,
                split="yes" if split else "no",
                img_quality=quality,
                ticket_reading="no",
                free_reading="no",
                subscription_reading="no",
                viewer_mode="vertical",
                clang=self.language,
            )
        except MangaPlusApiError as e:
            # The viewer refusing a chapter means one thing in practice:
            # this client is not entitled to read it. Reported as a
            # typed, explainable failure rather than escaping as a
            # generic error the worker can only call "internal".
            raise ChapterUnavailableError(
                f"Chapter {chapter_id} can't be read — it is only available "
                f"to subscribers of the original publisher."
            ) from e
        viewer = payload.get("manga_viewer")
        if not viewer:
            raise ChapterNotFoundError(f"Chapter {chapter_id} not found")

        pages: list[ViewerPage] = []
        sub_title: str | None = None
        # `pages` also carries banners, ads and the end-of-chapter card;
        # only entries with a mangaPage are actual artwork.
        for entry in viewer.get("pages", []):
            last_page = entry.get("last_page")
            if last_page:
                sub_title = last_page.get("current_chapter", {}).get("sub_title")
            page = entry.get("manga_page")
            if not page or not page.get("image_url"):
                continue
            pages.append(
                ViewerPage(
                    index=len(pages) + 1,
                    url=page["image_url"],
                    width=page.get("width", 0),
                    height=page.get("height", 0),
                    encryption_key=page.get("encryption_key"),
                )
            )
        if not pages:
            raise ChapterNotFoundError(
                f"Chapter {chapter_id} returned no page images — it may be "
                f"withheld from this region or no longer published"
            )
        return ChapterPages(
            title_id=viewer.get("title_id", 0),
            chapter_id=viewer.get("chapter_id", chapter_id),
            title_name=viewer.get("title_name", ""),
            chapter_name=viewer.get("chapter_name", ""),
            sub_title=sub_title,
            pages=pages,
        )

    def close(self) -> None:
        self._session.close()


# ── decoding helpers ─────────────────────────────────────────────────────


def _language_of(raw: dict[str, Any]) -> str:
    """Language code for a title.

    ENGLISH is enum value 0, and protobuf omits default-valued scalars —
    so an English title carries no ``language`` field at all. Absent
    therefore means English, not unknown.
    """
    return proto.LANGUAGE_CODES.get(raw.get("language", 0), "unknown")


def _title_ref(raw: dict[str, Any]) -> TitleRef:
    return TitleRef(
        title_id=raw.get("title_id", 0),
        name=raw.get("name", ""),
        author=raw.get("author", ""),
        language=_language_of(raw),
        portrait_image_url=raw.get("portrait_image_url"),
    )


def _chapter_ref(raw: dict[str, Any]) -> ChapterRef:
    return ChapterRef(
        chapter_id=raw.get("chapter_id", 0),
        title_id=raw.get("title_id", 0),
        name=raw.get("name", ""),
        sub_title=raw.get("sub_title"),
        thumbnail_url=raw.get("thumbnail_url"),
        start_timestamp=raw.get("start_timestamp", 0),
        end_timestamp=raw.get("end_timestamp", 0),
        locked=raw.get("chapter_type", 0) == CHAPTER_TYPE_SUBSCRIPTION,
    )
