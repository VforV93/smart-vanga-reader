"""Typed errors for whatever produces a chapter's pages.

Whatever acquires pages raises the same typed errors, so the worker's
failure handling maps to :class:`svr_api.schemas.ErrorCode` once rather
than once per source. The third-party connectors this was extracted for
are gone: Vanga no longer fetches chapters from manga sites, it reads
what the user brings. The error hierarchy outlives them because the
pipeline's failure ladder (`svr_worker.pipeline`) catches these, and
the upload flow that replaces ingestion reports failures through the
same codes.
"""

from __future__ import annotations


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


class DownloadFailedError(SourceError):
    """A page image request failed after the page list was resolved."""
