import {
  ArrowDownWideNarrow,
  ArrowLeft,
  ArrowUpNarrowWide,
  Loader2,
  Lock,
  Search,
  Zap,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Input } from "@/components/ui/input";
import { useTitleSearch } from "@/hooks/use-title-search";
import { getTitleChapters } from "@/lib/api";
import type { ChapterSummary, TitleSummary } from "@/types/api";

/** Jump-to ranges the chapter list is divided into. */
const RANGE_COUNT = 5;

/**
 * Below this, the list is short enough to scroll and the range chips are
 * just clutter.
 */
const RANGE_MIN_CHAPTERS = 50;

interface MangaSearchProps {
  onSelectChapter: (title: TitleSummary, chapter: ChapterSummary) => void;
}

/**
 * Search a series, then pick a chapter from it.
 *
 * Two steps in one component because they are one user intention, and
 * the back-link only makes sense against the search that produced the
 * list. Selecting a chapter hands both the series and the chapter
 * upward — the caller owns submission and job state, and needs the
 * series name to say what is being processed.
 */
export function MangaSearch({ onSelectChapter }: MangaSearchProps) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<TitleSummary | null>(null);
  const { titles, loading, error, idle } = useTitleSearch(query);

  if (selected) {
    return (
      <ChapterPicker
        title={selected}
        onBack={() => setSelected(null)}
        onSelectChapter={(chapter) => onSelectChapter(selected, chapter)}
      />
    );
  }

  return (
    <div className="space-y-3">
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          type="search"
          placeholder="Search a manga — try “One Piece”"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="pl-9"
          autoFocus
          aria-label="Search manga"
        />
        {loading && (
          <Loader2 className="absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 animate-spin text-muted-foreground" />
        )}
      </div>

      {error && <p className="text-sm text-destructive">{error}</p>}

      {!idle && !loading && titles.length === 0 && !error && (
        <p className="text-sm text-muted-foreground">
          Nothing matched “{query.trim()}”.
        </p>
      )}

      {titles.length > 0 && (
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          {titles.map((title) => (
            <li key={title.title_id}>
              <TitleCard title={title} onSelect={() => setSelected(title)} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TitleCard({
  title,
  onSelect,
}: {
  title: TitleSummary;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      className="group flex w-full flex-col overflow-hidden rounded-lg border bg-card text-left transition-colors hover:border-primary/60"
    >
      {title.portrait_image_url ? (
        <img
          src={title.portrait_image_url}
          alt=""
          loading="lazy"
          className="aspect-[3/4] w-full object-cover"
        />
      ) : (
        <div className="aspect-[3/4] w-full bg-muted" />
      )}
      <span className="space-y-0.5 p-2">
        <span className="line-clamp-2 block text-sm font-medium leading-tight">
          {title.name}
        </span>
        <span className="line-clamp-1 block text-xs text-muted-foreground">
          {title.author}
        </span>
      </span>
    </button>
  );
}

/**
 * Shared look for the list's controls — sort toggle and range chips.
 *
 * Accent-tinted so they read as controls acting on the list rather than
 * as more list content, which is what they looked like in muted grey
 * against grey chapter rows.
 */
const CONTROL_CLASS =
  "rounded-md border border-primary/40 px-2 py-1 text-xs text-primary " +
  "transition-colors hover:border-primary hover:bg-primary/10";

/** Casefold and strip accents, so "jujutsu" matches "Jūjutsu". */
function fold(text: string): string {
  return (text || "")
    .normalize("NFKD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase()
    .trim();
}

interface ChapterRange {
  label: string;
  /** Index into the ordered chapter list where this range starts. */
  startIndex: number;
}

/**
 * Split the ordered list into contiguous ranges, labelled by the chapter
 * numbers at each end. Labels follow the current sort, so a descending
 * list reads "1190–953" — the first chip is always the top of the list.
 */
function buildRanges(ordered: ChapterSummary[]): ChapterRange[] {
  if (ordered.length < RANGE_MIN_CHAPTERS) return [];
  const size = Math.ceil(ordered.length / RANGE_COUNT);
  const ranges: ChapterRange[] = [];
  for (let start = 0; start < ordered.length; start += size) {
    const end = Math.min(start + size, ordered.length) - 1;
    ranges.push({
      label: `${ordered[start].chapter}–${ordered[end].chapter}`,
      startIndex: start,
    });
  }
  return ranges;
}

function ChapterPicker({
  title,
  onBack,
  onSelectChapter,
}: {
  title: TitleSummary;
  onBack: () => void;
  onSelectChapter: (chapter: ChapterSummary) => void;
}) {
  const [chapters, setChapters] = useState<ChapterSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ascending, setAscending] = useState(true);
  const [filter, setFilter] = useState("");

  const listRef = useRef<HTMLUListElement>(null);
  const rowRefs = useRef<(HTMLLIElement | null)[]>([]);

  useEffect(() => {
    const controller = new AbortController();
    setChapters(null);
    setError(null);
    getTitleChapters(title.title_id, controller.signal)
      .then((res) => setChapters(res.chapters))
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setError(e instanceof Error ? e.message : "Could not load chapters");
      });
    return () => controller.abort();
  }, [title.title_id]);

  // The API returns source order, which is oldest-first — so descending
  // is a reverse, with no chapter-number parsing to get wrong on the
  // labels that aren't numbers ("One-Shot", "Ex").
  const ordered = useMemo(() => {
    if (!chapters) return [];
    return ascending ? chapters : [...chapters].reverse();
  }, [chapters, ascending]);

  const filtering = filter.trim().length > 0;

  const visible = useMemo(() => {
    const needle = fold(filter);
    if (!needle) return ordered;
    return ordered.filter(
      (c) => fold(c.name).includes(needle) || fold(c.sub_title ?? "").includes(needle)
    );
  }, [ordered, filter]);

  // Jumping to a range of a filtered list would be jumping through
  // holes — the ranges no longer describe what is on screen, and a
  // filtered list is short enough to scroll anyway.
  const ranges = useMemo(
    () => (filtering ? [] : buildRanges(visible)),
    [visible, filtering]
  );

  const lockedCount = useMemo(
    () => ordered.filter((c) => c.locked).length,
    [ordered]
  );

  // Either of these reshuffles the list under a scroll offset that meant
  // something about the old one.
  useEffect(() => {
    if (listRef.current) listRef.current.scrollTop = 0;
  }, [ascending, filter]);

  const jumpTo = useCallback((index: number) => {
    const list = listRef.current;
    const row = rowRefs.current[index];
    if (!list || !row) return;
    // offsetTop is relative to the list, which is the scroll container
    // and is positioned for exactly this reason.
    list.scrollTop = row.offsetTop;
  }, []);

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={onBack}
          className="flex items-center gap-1 text-sm text-muted-foreground transition-colors hover:text-foreground"
        >
          <ArrowLeft className="h-4 w-4" />
          Back
        </button>
        <span className="truncate text-sm font-medium">{title.name}</span>
        {chapters && chapters.length > 1 && (
          <button
            type="button"
            onClick={() => setAscending((a) => !a)}
            className={CONTROL_CLASS + " ml-auto flex shrink-0 items-center gap-1.5"}
            aria-label={ascending ? "Sort newest first" : "Sort oldest first"}
          >
            {ascending ? (
              <ArrowUpNarrowWide className="h-3.5 w-3.5" />
            ) : (
              <ArrowDownWideNarrow className="h-3.5 w-3.5" />
            )}
            {ascending ? "Oldest first" : "Newest first"}
          </button>
        )}
      </div>

      {/* Filter on the left, jump-to ranges pinned right. Both sit
          directly above the list they act on. */}
      {chapters && chapters.length > 1 && (
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[12rem] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              type="search"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="Filter chapters by name or number…"
              aria-label="Filter chapters"
              className="h-8 w-full rounded-md border bg-background pl-8 pr-2 text-xs outline-none transition-colors placeholder:text-muted-foreground focus:border-primary/60"
            />
          </div>
          {ranges.length > 0 && (
            <div className="ml-auto flex flex-wrap justify-end gap-1.5">
              {ranges.map((range) => (
                <button
                  key={range.startIndex}
                  type="button"
                  onClick={() => jumpTo(range.startIndex)}
                  className={CONTROL_CLASS + " tabular-nums"}
                >
                  {range.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {error && <p className="text-sm text-destructive">{error}</p>}

      {!chapters && !error && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading chapters…
        </p>
      )}

      {chapters && chapters.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No chapters are available for this series.
        </p>
      )}

      {filtering && visible.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No chapters match “{filter.trim()}”.
        </p>
      )}

      {visible.length > 0 && (
        <ul
          ref={listRef}
          className="relative max-h-80 divide-y overflow-y-auto rounded-lg border"
        >
          {visible.map((chapter, i) => (
            <li
              key={chapter.chapter_id}
              ref={(el) => {
                rowRefs.current[i] = el;
              }}
            >
              <button
                type="button"
                disabled={chapter.locked}
                onClick={() => onSelectChapter(chapter)}
                title={
                  chapter.locked
                    ? "Only available to subscribers of the original publisher"
                    : undefined
                }
                className="flex w-full items-baseline gap-3 px-3 py-2 text-left transition-colors enabled:hover:bg-accent disabled:cursor-not-allowed disabled:opacity-40"
              >
                <span className="w-14 shrink-0 text-sm font-medium tabular-nums">
                  {chapter.name}
                </span>
                <span className="truncate text-sm text-muted-foreground">
                  {chapter.sub_title ?? ""}
                </span>
                {chapter.archived && !chapter.locked && (
                  <Zap
                    className="ml-auto h-3.5 w-3.5 shrink-0 self-center text-primary"
                    aria-label="In catalog — opens fast"
                  />
                )}
                {chapter.locked && (
                  <Lock className="ml-auto h-3.5 w-3.5 shrink-0 self-center text-muted-foreground" />
                )}
              </button>
            </li>
          ))}
        </ul>
      )}

      {/* A tooltip alone would only explain itself on hover, and the
          locked rows are the first thing to raise a question here. */}
      {lockedCount > 0 && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <Lock className="h-3 w-3 shrink-0" />
          {lockedCount} of {ordered.length} chapters are only available to
          subscribers of the original publisher.
        </p>
      )}
    </div>
  );
}
