import { Play } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { Link } from "react-router-dom";

import { CoverTile } from "@/components/library/cover-tile";
import {
  continueTarget,
  coverFor,
  seriesTitle,
  unreadCount,
  type ChapterRow,
  type LibrarySource,
  type ProgressMap,
  type SeriesRow,
} from "@/lib/library";
import { cn } from "@/lib/utils";

/**
 * One series, as a book on a shelf.
 *
 * The cover is the expensive part and it is deferred twice: nothing is
 * asked for until the tile comes near the viewport, and what comes back
 * is a thumbnail the catalogue already had unless the shelf changed. A
 * library of four hundred series therefore costs four hundred rows on
 * screen and about a screenful of decodes.
 *
 * The tile is two targets in one, which is why the link is an overlay
 * rather than a wrapper: the card goes to the series, and the button on
 * top of it goes straight into the chapter you were last reading. A
 * button nested inside an anchor is neither valid nor operable, and
 * that chip is the whole reason to come back to a shelf.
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
  progress,
  busy,
  onContinue,
}: {
  source: LibrarySource;
  series: SeriesRow;
  chapters: ChapterRow[];
  progress: ProgressMap;
  busy: boolean;
  onContinue: (series: SeriesRow, chapter: ChapterRow) => void;
}) {
  const anchor = useRef<HTMLAnchorElement>(null);
  const cover = useLazyCover(anchor, source, series, chapters);
  const unread = useMemo(
    () => unreadCount(chapters, progress),
    [chapters, progress]
  );
  const resume = useMemo(
    () => continueTarget(chapters, progress),
    [chapters, progress]
  );

  return (
    <li className="shelf-link relative">
      <div className="shelf-lift relative">
        <CoverTile cover={cover} name={series.name} glyph="text-5xl" scrim>
          <Ribbon unread={unread} total={chapters.length} />
        </CoverTile>

        <Link
          ref={anchor}
          to={`/library/${source.id}/${encodeURIComponent(series.path)}`}
          aria-label={`${seriesTitle(series)}, ${countLabel(series.chapterCount)}`}
          className="absolute inset-0 z-[2] rounded-sm focus-visible:outline-none"
        />

        {/* Above the link, and transparent to the pointer except where
            the button is: the title is part of the card's target. */}
        <div className="pointer-events-none absolute inset-x-0 bottom-0 z-[3] space-y-1.5 p-2.5">
          <h3 className="line-clamp-2 text-[0.8rem] font-semibold leading-snug tracking-tight text-white/95">
            {seriesTitle(series)}
          </h3>
          {resume && (
            <button
              type="button"
              disabled={busy}
              onClick={() => onContinue(series, resume)}
              className={cn(
                "pointer-events-auto inline-flex max-w-full items-center gap-1 rounded-sm border border-primary/50 bg-primary/20 px-1.5 py-px text-[0.6rem] font-semibold uppercase tracking-wider text-primary backdrop-blur-sm transition-colors",
                busy
                  ? "opacity-60"
                  : "hover:border-primary hover:bg-primary hover:text-primary-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
              )}
            >
              <Play className="h-2.5 w-2.5 shrink-0" aria-hidden />
              <span className="truncate">Continue {label(resume)}</span>
            </button>
          )}
        </div>
      </div>
    </li>
  );
}

/**
 * The corner ribbon: how much of this series is still unopened, or that
 * none of it is. A count of chapters was the only number the shelf had
 * before anything could be read from it; now the useful one is how much
 * is left.
 */
function Ribbon({ unread, total }: { unread: number; total: number }) {
  if (total === 0) return null;
  return (
    <div className="shelf-ribbon" data-done={unread === 0} aria-hidden>
      <span>{unread === 0 ? "READ" : unread}</span>
    </div>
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

function label(chapter: ChapterRow): string {
  return chapter.number ? `ch. ${chapter.number}` : chapter.name;
}

function countLabel(count: number): string {
  return count === 1 ? "1 chapter" : `${count} chapters`;
}
