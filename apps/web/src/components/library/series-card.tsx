import { useEffect, useRef, useState, type RefObject } from "react";
import { Link } from "react-router-dom";

import { CoverTile } from "@/components/library/cover-tile";
import {
  coverFor,
  type ChapterRow,
  type LibrarySource,
  type SeriesRow,
} from "@/lib/library";

/**
 * One series, as a book on a shelf.
 *
 * The cover is the expensive part and it is deferred twice: nothing is
 * asked for until the tile comes near the viewport, and what comes back
 * is a thumbnail the catalogue already had unless the shelf changed. A
 * library of four hundred series therefore costs four hundred rows on
 * screen and about a screenful of decodes.
 */

/**
 * How far ahead of the viewport a cover starts loading. About a row and
 * a half at the widest layout — enough that a slow scroll never catches
 * up with the decoding, without a first paint that queues the lot.
 */
const LOOKAHEAD = "500px";

export function SeriesCard({
  source,
  series,
  chapters,
}: {
  source: LibrarySource;
  series: SeriesRow;
  chapters: ChapterRow[];
}) {
  const anchor = useRef<HTMLAnchorElement>(null);
  const cover = useLazyCover(anchor, source, series, chapters);
  const reading = lastRead(chapters);

  return (
    <li>
      <Link
        ref={anchor}
        to={`/library/${source.id}/${encodeURIComponent(series.path)}`}
        aria-label={`${series.name}, ${countLabel(series.chapterCount)}`}
        className="shelf-link block rounded-sm focus-visible:outline-none"
      >
        <CoverTile cover={cover} name={series.name} glyph="text-5xl" scrim>
          <div className="shelf-ribbon" aria-hidden>
            <span>{series.chapterCount}</span>
          </div>

          <div className="absolute inset-x-0 bottom-0 z-[2] space-y-1.5 p-2.5">
            <h3 className="line-clamp-2 text-[0.8rem] font-semibold leading-snug tracking-tight text-white/95">
              {series.name}
            </h3>
            {reading && (
              <span className="inline-flex max-w-full items-center rounded-sm border border-primary/50 bg-primary/15 px-1.5 py-px text-[0.6rem] font-semibold uppercase tracking-wider text-primary">
                <span className="truncate">Continue {label(reading)}</span>
              </span>
            )}
          </div>
        </CoverTile>
      </Link>
    </li>
  );
}

/**
 * A blob URL for this series' cover, or `null` while there isn't one.
 *
 * The URL pins the thumbnail in memory for as long as it exists, so it
 * is revoked when the tile goes away — a library scrolled end to end
 * would otherwise hold every cover it ever showed.
 */
function useLazyCover(
  anchor: RefObject<HTMLAnchorElement>,
  source: LibrarySource,
  series: SeriesRow,
  chapters: ChapterRow[]
): string | null {
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    const element = anchor.current;
    if (!element) return;

    let live = true;
    let created: string | null = null;

    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        // One tile asks once: the answer doesn't change while it is on
        // screen, and re-entering the viewport is the common case.
        observer.disconnect();
        void coverFor(source, series, chapters)
          .then((blob) => {
            if (!live || !blob) return;
            created = URL.createObjectURL(blob);
            setUrl(created);
          })
          .catch(() => {
            // `coverFor` already swallows what it can. Anything left is
            // a tile that keeps its placeholder.
          });
      },
      { rootMargin: LOOKAHEAD }
    );
    observer.observe(element);

    return () => {
      live = false;
      observer.disconnect();
      if (created) URL.revokeObjectURL(created);
    };
  }, [anchor, source, series, chapters]);

  return url;
}

/** The furthest-along chapter, which is what "continue" means here. */
function lastRead(chapters: ChapterRow[]): ChapterRow | null {
  let best: ChapterRow | null = null;
  for (const chapter of chapters) {
    if (chapter.lastReadAt === null) continue;
    if (best === null || chapter.lastReadAt > (best.lastReadAt ?? 0)) {
      best = chapter;
    }
  }
  return best;
}

function label(chapter: ChapterRow): string {
  return chapter.number ? `ch. ${chapter.number}` : chapter.name;
}

function countLabel(count: number): string {
  return count === 1 ? "1 chapter" : `${count} chapters`;
}
