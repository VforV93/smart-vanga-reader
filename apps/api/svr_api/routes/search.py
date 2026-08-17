"""GET /search and GET /titles/{titleId}/chapters — browsing MangaPlus.

This is the half of the product MangaKatana never needed: chapters used
to arrive as a pasted URL, so the API only ever had to validate one.
MangaPlus is browsed instead, which puts discovery behind the API.

**Where the work happens.** ``/search`` is answered entirely from the
in-process title catalogue (see
:mod:`svr.download.mangaplus.catalogue`) — no upstream call unless the
cached copy has aged past its TTL. ``/titles/{id}/chapters`` always calls
upstream, because a chapter list changes weekly and is far too large to
hold for every series.

Both connectors' URLs stay valid at ``POST /chapters``; only discovery is
MangaPlus-specific. Reverting the product to pasted MangaKatana links
means not calling these routes, not removing them.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Query, Request

from svr.download.base import SourceError
from svr.download.mangaplus import (
    MangaPlusClient,
    TitleCatalogue,
    normalize_chapter_name,
    viewer_url,
)
from svr.download.mangaplus.client import ChapterRef, TitleRef
from svr_api import catalog
from svr_api.ratelimit import RateLimiter, client_ip
from svr_api.schemas import (
    CatalogResponse,
    CatalogTitle,
    ChapterSummary,
    SearchResponse,
    TitleChaptersResponse,
    TitleSummary,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["search"])


@router.get("/search", response_model=SearchResponse)
async def search_titles(
    request: Request,
    q: str = Query(..., min_length=1, max_length=100, description="Series or author"),
) -> SearchResponse:
    """Find series by name or author, across the catalog and upstream.

    **The local catalog wins.** A series already archived is listed
    first, so picking it opens from storage rather than the source. The
    upstream catalogue then fills in everything not held locally, deduped
    by title id.

    Both halves are in-memory scans in the common case: the catalog index
    is cached for :data:`~svr_api.catalog.DEFAULT_INDEX_TTL_SECONDS` and
    the upstream title list for an hour, so typing does not fan out to
    either backend per keystroke.

    Each half fails independently — an unreachable source still returns
    your catalog, and vice versa.
    """
    settings = request.app.state.settings
    catalogue: TitleCatalogue = request.app.state.catalogue
    index: catalog.CatalogIndex = request.app.state.catalog_index
    _enforce_rate_limit(request)

    limit = settings.search_limit
    local, upstream = await asyncio.gather(
        asyncio.to_thread(index.search, q, limit=limit),
        asyncio.to_thread(
            catalogue.search, q, language=settings.mangaplus_language, limit=limit
        ),
        return_exceptions=True,
    )

    titles: list[TitleSummary] = []
    if isinstance(local, BaseException):
        logger.warning("search.catalog_failed %s", local)
    else:
        titles += [_catalog_title_summary(e, settings.mangaplus_language) for e in local]

    held = {t.title_id for t in titles}
    if isinstance(upstream, BaseException):
        # Only reachable while the upstream catalogue has never loaded —
        # after that a failed refresh serves its previous copy.
        logger.warning("search.catalogue_unavailable %s", upstream)
        if not titles:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "source_unreachable",
                    "message": "Search is warming up. Try again in a moment.",
                },
                headers={"Retry-After": "10"},
            ) from upstream
    else:
        titles += [
            _title_summary(t) for t in upstream if t.title_id not in held
        ]

    return SearchResponse(query=q, titles=titles[:limit])


@router.get("/catalog", response_model=CatalogResponse)
async def get_catalog(request: Request) -> CatalogResponse:
    """The series held in the pre-built catalog, with archive counts.

    Served straight from the catalog index in storage — no source call,
    so it works even when the source is unreachable.
    """
    storage = request.app.state.storage
    _enforce_rate_limit(request)
    entries = await asyncio.to_thread(catalog.read_index, storage)
    return CatalogResponse(titles=[CatalogTitle(**e) for e in entries])


@router.get("/titles/{title_id}/chapters", response_model=TitleChaptersResponse)
async def list_chapters(title_id: int, request: Request) -> TitleChaptersResponse:
    """Every chapter of a series, oldest first, each ready to submit.

    A catalogued title is served from the stored metadata — no source
    call at all, and every archived chapter flagged. Otherwise the list
    comes live from the source, with archive status filled in from the
    catalog per chapter.
    """
    storage = request.app.state.storage
    client: MangaPlusClient = request.app.state.mangaplus
    _enforce_rate_limit(request)

    cached = await asyncio.to_thread(catalog.read_title, storage, title_id)
    if cached is not None:
        return _catalogued_chapters(cached)

    try:
        detail = await asyncio.to_thread(client.title_detail, title_id)
    except SourceError as e:
        logger.warning("chapters.lookup_failed title_id=%d %s", title_id, e)
        raise HTTPException(
            status_code=404,
            detail={"code": "chapter_not_found", "message": str(e)},
        ) from e

    return TitleChaptersResponse(
        title=_title_summary(detail.title),
        overview=detail.overview,
        chapters=[_chapter_summary(c) for c in detail.chapters],
        region_code=detail.region_code,
        viewing_period_description=detail.viewing_period_description,
    )


def _catalogued_chapters(record: dict) -> TitleChaptersResponse:
    """Build the response from a stored catalog title record."""
    chapters = [
        ChapterSummary(
            chapter_id=c["chapter_id"],
            name=c["name"],
            chapter=c["chapter"],
            sub_title=c.get("sub_title"),
            thumbnail_url=c.get("thumbnail_url"),
            viewer_url=viewer_url(c["chapter_id"]),
            locked=False,  # archived chapters are, by definition, readable
            archived=c.get("archived", False),
        )
        for c in record.get("chapters", [])
    ]
    return TitleChaptersResponse(
        title=TitleSummary(
            title_id=record["title_id"],
            name=record["name"],
            author=record.get("author", ""),
            language=record.get("language", ""),
            portrait_image_url=record.get("portrait_image_url"),
        ),
        overview=record.get("overview"),
        chapters=chapters,
        region_code=record.get("region_code"),
        from_catalog=True,
    )


def _enforce_rate_limit(request: Request) -> None:
    """Shared budget for both browse endpoints.

    They are unauthenticated and one of them fans out to a third party on
    every call, so the same per-IP bucket covers both.
    """
    settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.search_limiter
    caller = client_ip(request, settings.trusted_proxy_hops)
    if not limiter.allow(caller):
        logger.warning("search.rate_limited client=%s", caller)
        raise HTTPException(
            status_code=429,
            detail={
                "code": "rate_limited",
                "message": "Too many searches. Try again shortly.",
            },
            headers={"Retry-After": str(limiter.retry_after())},
        )


def _title_summary(title: TitleRef) -> TitleSummary:
    return TitleSummary(
        title_id=title.title_id,
        name=title.name,
        author=title.author,
        language=title.language,
        portrait_image_url=title.portrait_image_url,
    )


def _catalog_title_summary(entry: dict, language: str) -> TitleSummary:
    """A search result built from a catalog index entry.

    The index carries no language — every catalogued series was built in
    the configured one — so it is filled in from settings rather than
    left blank.
    """
    return TitleSummary(
        title_id=entry["title_id"],
        name=entry.get("name", ""),
        author=entry.get("author", ""),
        language=language,
        portrait_image_url=entry.get("portrait_image_url"),
    )


def _chapter_summary(chapter: ChapterRef) -> ChapterSummary:
    return ChapterSummary(
        chapter_id=chapter.chapter_id,
        name=chapter.name,
        chapter=normalize_chapter_name(chapter.name),
        sub_title=chapter.sub_title,
        thumbnail_url=chapter.thumbnail_url,
        viewer_url=viewer_url(chapter.chapter_id),
        locked=chapter.locked,
    )
