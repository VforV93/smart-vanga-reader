"""Shared contract for chapter sources.

Whatever produces a chapter's pages returns the same metadata shape and
raises the same typed errors, so the worker's failure handling maps to
:class:`svr_api.schemas.ErrorCode` once rather than once per source.

The third-party connectors this was extracted for are gone: Vanga no
longer fetches chapters from manga sites, it reads what the user brings.
The contract outlives them because fetching pages over HTTP does not —
:mod:`svr.download.fetch` still raises these, and the upload flow that
replaces ingestion reports failures through the same codes.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PageRef:
    """One page image to fetch, in reading order."""

    index: int  # 1-based
    url: str


@dataclass(frozen=True)
class ChapterMeta:
    """What a connector knows about a chapter once it has downloaded it."""

    series: str
    chapter: str  # always a string ("12", "12.5", "1v2", "#600")
    title: str | None
    page_count: int


class SourceError(Exception):
    """Base for all connector errors. Callers should catch subclasses."""


class InvalidUrlError(SourceError):
    """URL host/path does not identify a chapter on this source."""


class SourceUnreachableError(SourceError):
    """Network / DNS / TLS failure reaching the source or its CDN."""


class ChapterNotFoundError(SourceError):
    """The source responded but the chapter has no fetchable page list.

    Covers a chapter that has been removed, and one whose page list
    cannot be resolved for any other reason.
    """


class ChapterUnavailableError(ChapterNotFoundError):
    """The chapter exists and is listed, but this client may not read it.

    A subclass of :class:`ChapterNotFoundError` so it maps to the same
    ``chapter_not_found`` error code without a wire-contract change —
    from the reader's point of view an unreadable chapter and a missing
    one need the same handling, only a different message.
    """


class DownloadFailedError(SourceError):
    """A page image request failed after the page list was resolved."""
