import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { ChevronsUpDown } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";

import {
  useReaderProgress,
  useRecentChapters,
  type RecentChapter,
} from "@/hooks/use-recent-chapters";
import type { ReaderReturn } from "@/lib/reader-return";
import { cn } from "@/lib/utils";

/** How many series boxes / chapter rows stay visible before scrolling. */
const VISIBLE_SERIES = 3;
const VISIBLE_CHAPTERS = 3;

/**
 * Recently-viewed chapters, grouped by series. Ordered by:
 *   - Series: most recently touched first
 *   - Chapters within a series: chapter number ascending (natural
 *     reading order)
 *
 * Both levels are height-clamped and scrollable so a long history
 * never pushes the rest of the page down.
 */
export function RecentChapters() {
  const { recent, clear } = useRecentChapters();
  const navigate = useNavigate();
  // The reader's way back is wherever this list was clicked from, which
  // is the home page — the shelf has its own lists.
  const { pathname } = useLocation();

  const groups = useMemo(() => groupBySeries(recent), [recent]);
  const scroll = useClampedScroll(groups.length, VISIBLE_SERIES);

  if (groups.length === 0) return null;

  return (
    <section aria-label="Recently viewed" className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
          Recently viewed
        </h2>
        <div className="flex items-center gap-3">
          {scroll.clamped ? (
            <ScrollHint
              label={`${VISIBLE_SERIES} of ${groups.length} series`}
            />
          ) : null}
          <button
            type="button"
            onClick={clear}
            className="text-xs text-muted-foreground/70 transition-colors hover:text-foreground"
          >
            Clear
          </button>
        </div>
      </div>
      {/* -mx-3/px-3: the scroller reaches past the cards on both sides, so
          the wheel has somewhere to land that isn't a series box. */}
      <ScrollShade scroll={scroll} fadeClass="from-background" className="-mx-3">
        <ul
          ref={scroll.ref}
          onScroll={scroll.onScroll}
          style={{ maxHeight: scroll.maxHeight }}
          className="svr-scroll relative space-y-4 overflow-y-auto px-3"
        >
          {groups.map((g) => (
            <SeriesCard
              key={g.series}
              group={g}
              onOpen={(jobId) => {
                const state: ReaderReturn = { from: pathname };
                navigate(`/read/${jobId}`, { state });
              }}
            />
          ))}
        </ul>
      </ScrollShade>
    </section>
  );
}

function SeriesCard({
  group,
  onOpen,
}: {
  group: SeriesGroup;
  onOpen: (jobId: string) => void;
}) {
  const scroll = useClampedScroll(group.chapters.length, VISIBLE_CHAPTERS);

  return (
    <li className="rounded-md border border-border bg-card p-3">
      <div className="flex items-center justify-between gap-3">
        <p className="truncate text-sm font-medium">{group.series}</p>
        {scroll.clamped ? (
          <ScrollHint
            label={`${VISIBLE_CHAPTERS} of ${group.chapters.length} chapters`}
          />
        ) : null}
      </div>
      <ScrollShade scroll={scroll} fadeClass="from-card" className="mt-2">
        <ul
          ref={scroll.ref}
          onScroll={scroll.onScroll}
          style={{ maxHeight: scroll.maxHeight }}
          className={cn(
            "svr-scroll relative space-y-0.5 pr-1",
            // Only a clamped list becomes a scroll container: `overscroll-contain`
            // on an unscrollable one still eats the wheel, which would make the
            // series list unscrollable wherever a card sits under the cursor.
            scroll.clamped && "overflow-y-auto overscroll-contain"
          )}
        >
          {group.chapters.map((c) => (
            <ChapterRow
              key={c.job_id}
              chapter={c}
              onOpen={() => onOpen(c.job_id)}
            />
          ))}
        </ul>
      </ScrollShade>
    </li>
  );
}

function ChapterRow({
  chapter,
  onOpen,
}: {
  chapter: RecentChapter;
  onOpen: () => void;
}) {
  const progress = useReaderProgress(chapter.job_id);
  return (
    <li>
      <button
        type="button"
        onClick={onOpen}
        className="flex w-full items-baseline justify-between gap-3 rounded px-1 py-0.5 text-left text-sm text-muted-foreground transition-colors hover:bg-secondary hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
      >
        <span className="truncate">
          Chapter {chapter.chapter}
          {chapter.title ? (
            <span className="text-muted-foreground/70"> — {chapter.title}</span>
          ) : null}
        </span>
        {progress ? (
          <span className="shrink-0 text-xs tabular-nums text-muted-foreground/70">
            page {progress.page_idx + 1}/{progress.total_pages}
          </span>
        ) : null}
      </button>
    </li>
  );
}

/** "3 of 7 chapters ⇅" — says both that there is more and how to get it. */
function ScrollHint({ label }: { label: string }) {
  return (
    <span className="flex shrink-0 items-center gap-1 whitespace-nowrap text-[11px] tabular-nums text-muted-foreground/70">
      {label}
      <ChevronsUpDown className="h-3 w-3" aria-hidden />
    </span>
  );
}

/**
 * Wraps a scroll container with top/bottom fades that only appear on the
 * side that still has hidden content — the "there is more here" cue.
 */
function ScrollShade({
  scroll,
  fadeClass,
  className,
  children,
}: {
  scroll: ClampedScroll;
  fadeClass: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn("relative", className)}>
      {children}
      <div
        aria-hidden
        className={cn(
          "pointer-events-none absolute inset-x-0 top-0 h-6 bg-gradient-to-b to-transparent transition-opacity",
          fadeClass,
          scroll.atTop ? "opacity-0" : "opacity-100"
        )}
      />
      <div
        aria-hidden
        className={cn(
          "pointer-events-none absolute inset-x-0 bottom-0 h-6 bg-gradient-to-t to-transparent transition-opacity",
          fadeClass,
          scroll.atBottom ? "opacity-0" : "opacity-100"
        )}
      />
    </div>
  );
}

interface ClampedScroll {
  ref: RefObject<HTMLUListElement>;
  onScroll: () => void;
  maxHeight: number | undefined;
  clamped: boolean;
  atTop: boolean;
  atBottom: boolean;
}

/**
 * Clamps a list to the measured height of its first `maxItems` children
 * (so the cut-off always lands on an item boundary, whatever the row
 * heights turn out to be) and tracks which edges still hide content.
 */
function useClampedScroll(itemCount: number, maxItems: number): ClampedScroll {
  const ref = useRef<HTMLUListElement>(null);
  const [maxHeight, setMaxHeight] = useState<number | undefined>(undefined);
  const [atTop, setAtTop] = useState(true);
  const [atBottom, setAtBottom] = useState(true);

  const onScroll = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    setAtTop(el.scrollTop <= 1);
    setAtBottom(el.scrollTop + el.clientHeight >= el.scrollHeight - 1);
  }, []);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const items = Array.from(el.children) as HTMLElement[];
      const last = items[maxItems - 1];
      // `el` is positioned, so children's offsetTop is scroll-independent.
      setMaxHeight(
        items.length > maxItems && last
          ? last.offsetTop + last.offsetHeight
          : undefined
      );
      onScroll();
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    for (const child of Array.from(el.children)) observer.observe(child);
    return () => observer.disconnect();
  }, [itemCount, maxItems, onScroll]);

  useEffect(() => {
    // A clamp that just disappeared (history cleared down to <= maxItems)
    // must not leave a stale scroll offset behind.
    if (maxHeight === undefined) ref.current?.scrollTo({ top: 0 });
  }, [maxHeight]);

  return {
    ref,
    onScroll,
    maxHeight,
    clamped: maxHeight !== undefined,
    atTop,
    atBottom,
  };
}

interface SeriesGroup {
  series: string;
  chapters: RecentChapter[];
  most_recent: number;
}

function groupBySeries(list: RecentChapter[]): SeriesGroup[] {
  const bySeries = new Map<string, RecentChapter[]>();
  for (const r of list) {
    const arr = bySeries.get(r.series) ?? [];
    arr.push(r);
    bySeries.set(r.series, arr);
  }
  const groups: SeriesGroup[] = Array.from(bySeries.entries()).map(
    ([series, chapters]) => ({
      series,
      chapters: [...chapters].sort((a, b) => compareChapter(a.chapter, b.chapter)),
      most_recent: chapters.reduce((m, c) => Math.max(m, c.viewed_at), 0),
    })
  );
  groups.sort((a, b) => b.most_recent - a.most_recent);
  return groups;
}

/** Sort chapter labels like "1", "1.5", "12v2" in reading order. */
function compareChapter(a: string, b: string): number {
  const na = parseFloat(a);
  const nb = parseFloat(b);
  if (!Number.isNaN(na) && !Number.isNaN(nb) && na !== nb) return na - nb;
  return a.localeCompare(b, undefined, { numeric: true });
}
