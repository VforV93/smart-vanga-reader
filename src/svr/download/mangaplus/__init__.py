"""MangaPlus connector (mangaplus.shueisha.co.jp).

Public surface, mirroring :mod:`svr.download.mangakatana` so the two are
interchangeable at the pipeline level::

    download_chapter(url, out_dir, *, on_progress=None) -> ChapterMeta
    parse_viewer_url(url) -> int

plus the search-side pieces MangaKatana has no equivalent for, because
MangaPlus is browsed rather than linked::

    MangaPlusClient   — one device secret, four endpoints
    TitleCatalogue    — TTL-cached title list, filtered locally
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
from svr.download.mangaplus.catalogue import (
    DEFAULT_TTL_SECONDS,
    CatalogueStats,
    TitleCatalogue,
)
from svr.download.mangaplus.client import (
    ChapterPages,
    ChapterRef,
    LanguageTitle,
    MangaPlusApiError,
    MangaPlusClient,
    RegionBlockedError,
    TitleDetail,
    TitleRef,
    ViewerPage,
)
from svr.download.mangaplus.download import (
    VIEWER_HOSTS,
    decrypt_image,
    download_chapter,
    normalize_chapter_name,
    parse_viewer_url,
    viewer_url,
)

__all__ = [
    "CatalogueStats",
    "ChapterMeta",
    "ChapterNotFoundError",
    "ChapterPages",
    "ChapterRef",
    "DEFAULT_TTL_SECONDS",
    "DownloadFailedError",
    "InvalidUrlError",
    "MangaPlusApiError",
    "MangaPlusClient",
    "PageRef",
    "RegionBlockedError",
    "SourceError",
    "SourceUnreachableError",
    "TitleCatalogue",
    "LanguageTitle",
    "TitleDetail",
    "TitleRef",
    "VIEWER_HOSTS",
    "ViewerPage",
    "decrypt_image",
    "download_chapter",
    "normalize_chapter_name",
    "parse_viewer_url",
    "viewer_url",
]
