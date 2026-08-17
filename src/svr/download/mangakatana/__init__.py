"""MangaKatana connector (mangakatana.com).

Public surface, mirroring :mod:`svr.download.mangaplus` so the two are
interchangeable at the pipeline level::

    download_chapter(url, out_dir, *, on_progress=None) -> ChapterMeta
    parse_chapter_url(url) -> (slug, chapter)

plus the browse-side pieces, which scrape the site's server-rendered HTML
because MangaKatana publishes no API at all::

    KatanaBrowser.search(query)       — the search page, or the book page
                                        it redirects to on a single hit
    KatanaBrowser.enrich_search(q)    — fill in the authors the search
                                        page leaves out; runs itself in
                                        the background after a search
    KatanaBrowser.title_detail(slug)  — one book page, every chapter
"""

from svr.download.base import (
    ChapterMeta,
    ChapterNotFoundError,
    DownloadFailedError,
    InvalidUrlError,
    PageRef,
    SourceError,
    SourceUnreachableError,
)
from svr.download.mangakatana.browse import (
    KatanaBrowser,
    KatanaChapter,
    KatanaTitle,
    KatanaTitleDetail,
    parse_book_page,
    parse_search_page,
    parse_slug,
    parse_suggestions,
)
from svr.download.mangakatana.download import (
    BROWSER_IMPERSONATE,
    MangaKatanaError,
    download_chapter,
    extract_meta,
    extract_page_urls,
    parse_chapter_url,
)

__all__ = [
    "BROWSER_IMPERSONATE",
    "ChapterMeta",
    "ChapterNotFoundError",
    "DownloadFailedError",
    "InvalidUrlError",
    "KatanaBrowser",
    "KatanaChapter",
    "KatanaTitle",
    "KatanaTitleDetail",
    "MangaKatanaError",
    "PageRef",
    "SourceError",
    "SourceUnreachableError",
    "download_chapter",
    "extract_meta",
    "extract_page_urls",
    "parse_book_page",
    "parse_chapter_url",
    "parse_search_page",
    "parse_slug",
    "parse_suggestions",
]
