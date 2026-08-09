"""Downloader for My Hero Academia chapters on themyheroacademia.com.

The chapter reader page renders every page as a plain ``<img src="...">``, so
scraping is straightforward: fetch the HTML, keep img elements whose src points
at the CDN, and download each in order.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

BASE_URL = "https://themyheroacademia.com/manga/my-hero-academia-3"
CDN_HOST = "cache.imagemanga.online"

# Some sites 403 the default requests UA.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0 Safari/537.36"
)


@dataclass(frozen=True)
class PageRef:
    index: int  # 1-based page number as it appears on the reader
    url: str


def chapter_url(chapter: int) -> str:
    return f"{BASE_URL}/chapter-{chapter}/"


def fetch_page_urls(chapter: int, session: requests.Session | None = None) -> list[PageRef]:
    """Scrape the chapter reader page and return one PageRef per manga page."""
    sess = session or _session()
    resp = sess.get(chapter_url(chapter), timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    refs: list[PageRef] = []
    seen: set[str] = set()
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
        if not src:
            continue
        if urlparse(src).netloc != CDN_HOST:
            continue
        if src in seen:
            continue
        seen.add(src)
        refs.append(PageRef(index=len(refs) + 1, url=src))
    return refs


def download_chapter(
    chapter: int,
    out_dir: Path,
    *,
    delay: float = 0.3,
    overwrite: bool = False,
) -> list[Path]:
    """Download every page of ``chapter`` into ``out_dir`` as zero-padded files.

    Writes a ``manifest.json`` next to the images recording source URLs.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    sess = _session()
    refs = fetch_page_urls(chapter, session=sess)
    if not refs:
        raise RuntimeError(f"no page images found for chapter {chapter}")

    width = max(3, len(str(len(refs))))
    saved: list[Path] = []
    manifest = {
        "source": chapter_url(chapter),
        "chapter": chapter,
        "count": len(refs),
        "pages": [],
    }
    for ref in tqdm(refs, desc=f"chapter {chapter}", unit="page"):
        ext = _guess_ext(ref.url)
        dest = out_dir / f"{ref.index:0{width}d}{ext}"
        if dest.exists() and not overwrite:
            manifest["pages"].append(
                {"index": ref.index, "file": dest.name, "url": ref.url, "skipped": True}
            )
            saved.append(dest)
            continue
        _download(sess, ref.url, dest)
        manifest["pages"].append({"index": ref.index, "file": dest.name, "url": ref.url})
        saved.append(dest)
        time.sleep(delay)

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return saved


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Referer": BASE_URL + "/"})
    return s


def _guess_ext(url: str) -> str:
    path = urlparse(url).path.lower()
    for ext in (".webp", ".jpg", ".jpeg", ".png"):
        if path.endswith(ext) or ext in path:
            return ext if ext != ".jpeg" else ".jpg"
    return ".img"


def _download(sess: requests.Session, url: str, dest: Path) -> None:
    with sess.get(url, timeout=60, stream=True) as r:
        r.raise_for_status()
        tmp = dest.with_suffix(dest.suffix + ".part")
        with tmp.open("wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 15):
                if chunk:
                    f.write(chunk)
        tmp.rename(dest)
