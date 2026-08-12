"""Manga109-s → svr.core.schema.Annotation JSONs.

Consumes an extracted Manga109-s release directory (the contents of
``Manga109s_released_YYYY_MM_DD.zip``). Its published layout is::

    <root>/
      images/<BookName>/<XXX>.jpg           # 3-digit page numbers
      annotations/<BookName>.xml            # frame/text/body/face
      annotations_COO/<BookName>.xml        # onomatopoeia (SFX) polygons
      books.txt                             # one book name per line

Emits one JSON per page under ``<out>/labels/<BookName>__<XXX>.json``
following the on-disk schema in ``svr.core.schema``. We prefix with
the book name because Manga109 pages are numbered per-book and we
need a flat namespace for the trainer's file lookups.

Class mapping::

    frame           -> panel
    text            -> text        (flat — Manga109-s doesn't split
                                    speech/thought/narration; that's
                                    downstream if it happens at all)
    body            -> character
    face            -> face        (finetune pseudo-class)
    COO polygon     -> sfx         (axis-aligned bbox of the polygon)

The v2026 release includes multiple annotation snapshots
(``annotations``, ``annotations.v2021.12.30`` etc.). We use the current
``annotations/`` folder; opt into an older snapshot with ``--ann-dir``
if you need to reproduce a specific paper's results.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from svr.core.schema import Annotation, Box

# Image extensions Manga109 has shipped over the years. The current
# release is .jpg but keep the fallbacks so an older extracted archive
# still works.
_IMAGE_EXTS: tuple[str, ...] = (".jpg", ".jpeg", ".png")


@dataclass
class Manga109sConfig:
    root: Path                # extracted Manga109-s release directory
    out: Path                 # destination for label JSONs + optional image symlinks
    ann_dir: str = "annotations"   # subfolder under root (allows pinning to an older version)
    coo_dir: str | None = "annotations_COO"  # None disables SFX extraction
    books: list[str] | None = None            # None = all books listed in books.txt
    symlink_images: bool = True               # if False, page images are not linked into out/
    limit_pages_per_book: int | None = None   # sanity-check subset; None = all pages


def _coo_polygon_bbox(elem: ET.Element) -> tuple[float, float, float, float] | None:
    """Extract axis-aligned bbox from a COO onomatopoeia polygon element.

    The shipped COO XML stores polygon vertices as flat attributes on the
    element itself: ``x0="..." y0="..." x1="..." y1="..." ...`` (variable
    vertex count, up to a dozen+ per shape). Older/newer revisions fall
    back to ``xmin/ymin/xmax/ymax`` for rectangular annotations.
    """
    xs: list[float] = []
    ys: list[float] = []
    i = 0
    while True:
        xv = elem.get(f"x{i}")
        yv = elem.get(f"y{i}")
        if xv is None or yv is None:
            break
        try:
            xs.append(float(xv))
            ys.append(float(yv))
        except ValueError:
            break
        i += 1
    if len(xs) < 3:
        xmin = elem.get("xmin")
        ymin = elem.get("ymin")
        xmax = elem.get("xmax")
        ymax = elem.get("ymax")
        if all(v is not None for v in (xmin, ymin, xmax, ymax)):
            return (float(xmin), float(ymin), float(xmax), float(ymax))
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _load_coo_boxes(coo_xml: Path) -> dict[int, list[Box]]:
    """Return per-page (page index) list of SFX boxes from a COO book XML."""
    if not coo_xml.exists():
        return {}
    tree = ET.parse(coo_xml)
    out: dict[int, list[Box]] = {}
    for page in tree.getroot().iter("page"):
        idx_str = page.get("index")
        if idx_str is None:
            continue
        idx = int(idx_str)
        boxes: list[Box] = []
        for shape in list(page):
            if shape.tag.lower() not in {"onomatopoeia", "sfx", "text"}:
                # COO may store its labels under any of these tags across
                # revisions; only shapes we can extract a polygon from
                # matter — the rest are silently skipped.
                continue
            xyxy = _coo_polygon_bbox(shape)
            if xyxy is None:
                continue
            x1, y1, x2, y2 = xyxy
            if x2 - x1 < 1 or y2 - y1 < 1:
                continue
            boxes.append(Box(cls="sfx", xyxy=(x1, y1, x2, y2)))
        if boxes:
            out[idx] = boxes
    return out


# Manga109 frame/body/face/text all share the {xmin, ymin, xmax, ymax}
# attribute schema. Map each XML tag onto the finetune class we emit.
_TAG_TO_CLASS: dict[str, str] = {
    "frame": "panel",
    "text": "text",
    "body": "character",
    "face": "face",
}


def _rect_from_elem(elem: ET.Element) -> tuple[float, float, float, float] | None:
    try:
        x1 = float(elem.get("xmin"))  # type: ignore[arg-type]
        y1 = float(elem.get("ymin"))  # type: ignore[arg-type]
        x2 = float(elem.get("xmax"))  # type: ignore[arg-type]
        y2 = float(elem.get("ymax"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if x2 - x1 < 1 or y2 - y1 < 1:
        return None
    return (x1, y1, x2, y2)


def _find_image(images_root: Path, book: str, page_idx: int) -> Path | None:
    """Locate the page image for (book, page_idx) across known extensions."""
    stem = f"{page_idx:03d}"
    for ext in _IMAGE_EXTS:
        cand = images_root / book / f"{stem}{ext}"
        if cand.exists():
            return cand
    return None


def _list_books(root: Path, books_arg: list[str] | None) -> list[str]:
    if books_arg:
        return books_arg
    books_txt = root / "books.txt"
    if books_txt.exists():
        return [line.strip() for line in books_txt.read_text().splitlines() if line.strip()]
    # Fallback: enumerate image subdirs.
    images = root / "images"
    if not images.is_dir():
        raise FileNotFoundError(f"no books.txt and no images/ under {root}")
    return sorted(p.name for p in images.iterdir() if p.is_dir())


def _write_annotation(ann: Annotation, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "image": ann.image,
        "width": ann.width,
        "height": ann.height,
        "flags": sorted(ann.flags),
        "boxes": [
            {"cls": b.cls, "xyxy": list(b.xyxy), "score": b.score} for b in ann.boxes
        ],
    }
    dest.write_text(json.dumps(payload, indent=2))


def prepare(cfg: Manga109sConfig) -> dict[str, int]:
    """Convert Manga109-s → per-page Annotation JSONs. Returns counts."""
    root = cfg.root.resolve()
    ann_root = root / cfg.ann_dir
    coo_root = root / cfg.coo_dir if cfg.coo_dir else None
    images_root = root / "images"
    if not ann_root.is_dir():
        raise FileNotFoundError(f"annotations dir not found: {ann_root}")
    if not images_root.is_dir():
        raise FileNotFoundError(f"images dir not found: {images_root}")

    labels_out = cfg.out / "labels"
    images_out = cfg.out / "images"
    labels_out.mkdir(parents=True, exist_ok=True)
    if cfg.symlink_images:
        images_out.mkdir(parents=True, exist_ok=True)

    books = _list_books(root, cfg.books)
    counts = {"books": 0, "pages": 0, "boxes": 0, "missing_images": 0}

    for book in books:
        book_xml = ann_root / f"{book}.xml"
        if not book_xml.exists():
            print(f"[warn] missing annotation XML for {book!r}, skipping")
            continue
        coo_by_page = (
            _load_coo_boxes(coo_root / f"{book}.xml") if coo_root else {}
        )
        tree = ET.parse(book_xml)
        pages = list(tree.getroot().iter("page"))
        if cfg.limit_pages_per_book is not None:
            pages = pages[: cfg.limit_pages_per_book]

        counts["books"] += 1
        for page in pages:
            idx = int(page.get("index"))  # type: ignore[arg-type]
            width = int(page.get("width"))  # type: ignore[arg-type]
            height = int(page.get("height"))  # type: ignore[arg-type]

            img_path = _find_image(images_root, book, idx)
            if img_path is None:
                counts["missing_images"] += 1
                continue

            boxes: list[Box] = []
            for shape in list(page):
                cls = _TAG_TO_CLASS.get(shape.tag)
                if cls is None:
                    continue
                xyxy = _rect_from_elem(shape)
                if xyxy is None:
                    continue
                boxes.append(Box(cls=cls, xyxy=xyxy))
            boxes.extend(coo_by_page.get(idx, []))

            # Use book__index as the canonical filename so page 003 of
            # book Foo and page 003 of book Bar don't collide once flattened.
            stem = f"{book}__{idx:03d}"
            image_name = f"{stem}{img_path.suffix.lower()}"
            ann = Annotation(
                image=image_name, width=width, height=height, boxes=boxes
            )
            _write_annotation(ann, labels_out / f"{stem}.json")

            if cfg.symlink_images:
                link = images_out / image_name
                if not link.exists():
                    # Absolute symlink so the training root can be moved
                    # without breaking references.
                    link.symlink_to(img_path.resolve())

            counts["pages"] += 1
            counts["boxes"] += len(boxes)

    return counts
