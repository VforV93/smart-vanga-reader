import {
  ArrowDownWideNarrow,
  ArrowLeft,
  ArrowUpNarrowWide,
  Check,
  Circle,
  Loader2,
  Lock,
  Pause,
  Search,
  X,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Input } from "@/components/ui/input";
import { useKatanaSearch } from "@/hooks/use-katana-search";
import { useTitleSearch } from "@/hooks/use-title-search";
import { getKatanaTitleChapters, getTitleChapters } from "@/lib/api";
import type {
  ChapterSummary,
  KatanaChapterSummary,
  KatanaTitleSummary,
  TitleSummary,
} from "@/types/api";

/** Jump-to ranges the chapter list is divided into. */
const RANGE_COUNT = 5;

/**
 * Below this, the list is short enough to scroll and the range chips are
 * just clutter.
 */
const RANGE_MIN_CHAPTERS = 50;

/**
 * What the caller needs to submit and to name a pick, flattened out of
 * whichever source produced it.
 *
 * The two sources agree on nothing structurally — MangaPlus keys series
 * by a numeric id and chapters by a chapter id, MangaKatana by a slug
 * and a URL — but the only field submission needs is `viewerUrl`, and
 * the only fields the caller displays are these. Normalising here keeps
 * that source split from leaking into the job flow.
 */
export interface ChapterSelection {
  /** Which backend produced the row. Reported, never displayed. */
  source: "mangaplus" | "mangakatana";
  seriesName: string;
  coverUrl: string | null;
  chapterName: string;
  /** Secondary label: a sub-title, or a release date. */
  chapterNote: string | null;
  /** The URL POST /chapters gets, verbatim. */
  viewerUrl: string;
}

/** One row of the chapter list, from either source. */
interface ChapterRow {
  name: string;
  /** Number-ish label the jump-to range chips are built from. */
  chapter: string;
  note: string | null;
  /** Unique across both sources, so it doubles as the React key. */
  viewerUrl: string;
  locked: boolean;
  /** Already in the local catalogue, so it opens fast. */
  archived: boolean;
}

/** Which series the user drilled into, and which fetcher can list it. */
type Selected =
  | { source: "catalog"; title: TitleSummary }
  | { source: "live"; title: KatanaTitleSummary };

/**
 * One search result, flattened so the grid can render every card the
 * same way.
 *
 * Where a result came from is an implementation detail of this file: the
 * user sees one list of series, so the card exposes only what every
 * result has — a cover, a name, and one line of context.
 */
interface ResultCard {
  key: string;
  name: string;
  coverUrl: string | null;
  /** Whatever context the result happens to carry, or nothing. */
  subtitle: string | null;
  /** Publishing status, in the vocabulary both sources share. */
  status: string;
  open: Selected;
}

interface MangaSearchProps {
  onSelectChapter: (selection: ChapterSelection) => void;
}

/**
 * Search a series, then pick a chapter from it.
 *
 * Two steps in one component because they are one user intention, and
 * the back-link only makes sense against the search that produced the
 * list. Selecting a chapter hands a flattened {@link ChapterSelection}
 * upward — the caller owns submission and job state, and needs the
 * series name to say what is being processed.
 *
 * A query fans out to two backends at once, each with its own hook, and
 * the results merge into a single list — the catalogue's first, the
 * slower ones appended as they land. Neither waits on the other, and a
 * backend that is down just contributes nothing.
 */
export function MangaSearch({ onSelectChapter }: MangaSearchProps) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Selected | null>(null);
  const catalog = useTitleSearch(query);
  const live = useKatanaSearch(query);

  // Catalogue results first, in arrival order after that, so the list
  // never reshuffles under a cursor that is already over a card.
  const results = useMemo<ResultCard[]>(
    () => [
      ...catalog.titles.map((title) => ({
        key: `c${title.title_id}`,
        name: title.name,
        coverUrl: title.portrait_image_url ?? null,
        subtitle: title.author || null,
        status: title.status,
        open: { source: "catalog", title } as Selected,
      })),
      ...live.titles.map((title) => ({
        key: `l${title.slug}`,
        name: title.name,
        coverUrl: title.cover_url ?? null,
        subtitle: describeTitle(title),
        status: title.status,
        open: { source: "live", title } as Selected,
      })),
    ],
    [catalog.titles, live.titles]
  );

  if (selected?.source === "catalog") {
    return (
      <MangaPlusChapters
        title={selected.title}
        onBack={() => setSelected(null)}
        onSelectChapter={onSelectChapter}
      />
    );
  }
  if (selected?.source === "live") {
    return (
      <KatanaChapters
        title={selected.title}
        onBack={() => setSelected(null)}
        onSelectChapter={onSelectChapter}
      />
    );
  }

  const searching = catalog.loading || live.loading;
  // Only worth a word once nothing else is coming and nothing arrived.
  const emptyHanded = !searching && results.length === 0;
  const partial = catalog.error !== null || live.error !== null;

  return (
    <div className="space-y-4">
      <div className="relative" data-tour="search">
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
        {searching && (
          <Loader2 className="absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 animate-spin text-muted-foreground" />
        )}
      </div>

      {/* Both hooks share a minimum query length, so one idle flag
          describes the whole results area. */}
      {!catalog.idle && (
        <>
          {results.length > 0 && (
            <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {results.map((result) => (
                <li key={result.key}>
                  <TitleCard
                    result={result}
                    onSelect={() => setSelected(result.open)}
                  />
                </li>
              ))}
            </ul>
          )}

          {/* A backend that failed while another returned results is
              silent — a short list is a better answer than an alarm
              about machinery the reader cannot act on. */}
          {emptyHanded && (
            <p className="text-sm text-muted-foreground">
              {partial
                ? "Some results couldn’t be loaded. Try again in a moment."
                : `Nothing matched “${query.trim()}”.`}
            </p>
          )}
        </>
      )}
    </div>
  );
}

/**
 * The line under a title: the author, like every other card.
 *
 * MangaKatana's search page names no author, so these results fall back
 * to how far along the series is. Status never appears here — it is the
 * corner mark on the cover — which keeps this line the same kind of
 * credit on every card, whichever backend produced it.
 */
function describeTitle(title: KatanaTitleSummary): string | null {
  if (title.author) return title.author;
  const latest = title.latest_chapters[0];
  return latest ? `Ch. ${latest.chapter}` : null;
}

/**
 * Publishing status as a mark in the cover's corner.
 *
 * One small glyph on a dark disc, so it stays legible over cover art of
 * any brightness, and no text — the vocabulary is four words and the
 * card has no room to spend on them. "unknown" is the schema's filler
 * for anything not catalogued locally, and renders nothing at all: an
 * absent mark says less wrongly than a shrug would.
 */
const STATUS_MARKS: Record<
  string,
  { icon: LucideIcon; label: string; className: string }
> = {
  ongoing: {
    icon: Circle,
    label: "Ongoing",
    className: "h-2 w-2 fill-current text-emerald-400",
  },
  completed: {
    icon: Check,
    label: "Completed",
    className: "h-3 w-3 text-sky-300",
  },
  // MangaPlus alone reports this, and a one-shot is finished by
  // definition — so it reads as completed rather than as no mark.
  "one-shot": {
    icon: Check,
    label: "One-shot",
    className: "h-3 w-3 text-sky-300",
  },
  cancelled: {
    icon: X,
    label: "Cancelled",
    className: "h-3 w-3 text-rose-300",
  },
  hiatus: {
    icon: Pause,
    label: "On hiatus",
    className: "h-3 w-3 fill-current text-amber-300",
  },
};

function StatusMark({ status }: { status: string }) {
  const mark = STATUS_MARKS[status];
  if (!mark) return null;
  const Icon = mark.icon;
  return (
    <span className="absolute bottom-1.5 right-1.5 flex h-5 w-5 items-center justify-center rounded-full bg-black/60 ring-1 ring-white/20 backdrop-blur-sm">
      <Icon className={mark.className} aria-hidden />
      <span className="sr-only">{mark.label}</span>
    </span>
  );
}

/** One result. Every result renders through this — there is one list. */
function TitleCard({
  result,
  onSelect,
}: {
  result: ResultCard;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      className="group flex h-full w-full flex-col overflow-hidden rounded-lg border bg-card text-left transition-colors hover:border-primary/60"
    >
      <span className="relative block w-full">
        {result.coverUrl ? (
          <img
            src={result.coverUrl}
            alt=""
            loading="lazy"
            className="aspect-[3/4] w-full object-cover"
          />
        ) : (
          <span className="block aspect-[3/4] w-full bg-muted" />
        )}
        <StatusMark status={result.status} />
      </span>
      <span className="space-y-0.5 p-2">
        <span className="line-clamp-2 block text-sm font-medium leading-tight">
          {result.name}
        </span>
        <span className="line-clamp-1 block text-xs text-muted-foreground">
          {result.subtitle ?? ""}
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
function buildRanges(ordered: ChapterRow[]): ChapterRange[] {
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

function plusRow(chapter: ChapterSummary): ChapterRow {
  return {
    name: chapter.name,
    chapter: chapter.chapter,
    note: chapter.sub_title ?? null,
    viewerUrl: chapter.viewer_url,
    locked: chapter.locked,
    archived: chapter.archived,
  };
}

/**
 * MangaKatana rows carry neither flag: nothing there is subscriber-only,
 * and nothing is pre-archived — every read is fetched live.
 */
function katanaRow(chapter: KatanaChapterSummary): ChapterRow {
  return {
    name: chapter.name,
    chapter: chapter.chapter,
    note: chapter.released_at ?? null,
    viewerUrl: chapter.viewer_url,
    locked: false,
    archived: false,
  };
}

function MangaPlusChapters({
  title,
  onBack,
  onSelectChapter,
}: {
  title: TitleSummary;
  onBack: () => void;
  onSelectChapter: (selection: ChapterSelection) => void;
}) {
  const [rows, setRows] = useState<ChapterRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setRows(null);
    setError(null);
    getTitleChapters(title.title_id, controller.signal)
      .then((res) => setRows(res.chapters.map(plusRow)))
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setError(e instanceof Error ? e.message : "Could not load chapters");
      });
    return () => controller.abort();
  }, [title.title_id]);

  return (
    <ChapterPicker
      titleName={title.name}
      author={title.author || null}
      rows={rows}
      error={error}
      onBack={onBack}
      onSelect={(row) =>
        onSelectChapter({
          source: "mangaplus",
          seriesName: title.name,
          coverUrl: title.portrait_image_url ?? null,
          chapterName: row.name,
          chapterNote: row.note,
          viewerUrl: row.viewerUrl,
        })
      }
    />
  );
}

function KatanaChapters({
  title,
  onBack,
  onSelectChapter,
}: {
  title: KatanaTitleSummary;
  onBack: () => void;
  onSelectChapter: (selection: ChapterSelection) => void;
}) {
  const [rows, setRows] = useState<ChapterRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Seeded from the card so an enriched byline never blanks on drill-in;
  // the book page's fuller credit replaces it when the chapters arrive.
  const [author, setAuthor] = useState<string | null>(title.author || null);

  useEffect(() => {
    const controller = new AbortController();
    setRows(null);
    setError(null);
    setAuthor(title.author || null);
    getKatanaTitleChapters(title.slug, controller.signal)
      .then((res) => {
        setRows(res.chapters.map(katanaRow));
        setAuthor(res.title.author || null);
      })
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setError(e instanceof Error ? e.message : "Could not load chapters");
      });
    return () => controller.abort();
  }, [title.slug]);

  return (
    <ChapterPicker
      titleName={title.name}
      author={author}
      rows={rows}
      error={error}
      onBack={onBack}
      onSelect={(row) =>
        onSelectChapter({
          source: "mangakatana",
          seriesName: title.name,
          coverUrl: title.cover_url ?? null,
          chapterName: row.name,
          chapterNote: row.note,
          viewerUrl: row.viewerUrl,
        })
      }
    />
  );
}

/**
 * The chapter list itself: sort, filter, jump-to ranges, and the rows.
 *
 * Source-agnostic, and nothing it renders says which backend produced
 * the rows — it is handed already-normalised {@link ChapterRow}s in the
 * source's own order, which is oldest-first for both.
 */
function ChapterPicker({
  titleName,
  author,
  rows,
  error,
  onBack,
  onSelect,
}: {
  titleName: string;
  /** Credited under the name, as on the card. `null` when unknown. */
  author: string | null;
  /** `null` while loading. */
  rows: ChapterRow[] | null;
  error: string | null;
  onBack: () => void;
  onSelect: (row: ChapterRow) => void;
}) {
  const [ascending, setAscending] = useState(true);
  const [filter, setFilter] = useState("");

  const listRef = useRef<HTMLUListElement>(null);
  const rowRefs = useRef<(HTMLLIElement | null)[]>([]);

  // Both APIs return source order, which is oldest-first — so descending
  // is a reverse, with no chapter-number parsing to get wrong on the
  // labels that aren't numbers ("One-Shot", "Ex").
  const ordered = useMemo(() => {
    if (!rows) return [];
    return ascending ? rows : [...rows].reverse();
  }, [rows, ascending]);

  const filtering = filter.trim().length > 0;

  const visible = useMemo(() => {
    const needle = fold(filter);
    if (!needle) return ordered;
    return ordered.filter(
      (c) => fold(c.name).includes(needle) || fold(c.note ?? "").includes(needle)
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
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{titleName}</span>
          {author && (
            <span className="block truncate text-xs text-muted-foreground">
              {author}
            </span>
          )}
        </span>
        {rows && rows.length > 1 && (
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
      {rows && rows.length > 1 && (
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

      {!rows && !error && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading chapters…
        </p>
      )}

      {rows && rows.length === 0 && (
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
          {visible.map((row, i) => (
            <li
              key={row.viewerUrl}
              ref={(el) => {
                rowRefs.current[i] = el;
              }}
            >
              <button
                type="button"
                disabled={row.locked}
                onClick={() => onSelect(row)}
                title={
                  row.locked
                    ? "Only available to subscribers of the original publisher"
                    : undefined
                }
                className="flex w-full items-baseline gap-3 px-3 py-2 text-left transition-colors enabled:hover:bg-accent disabled:cursor-not-allowed disabled:opacity-40"
              >
                {/* Wide enough to keep MangaPlus's short "#1190" labels in
                    one aligned column, elastic enough for MangaKatana's
                    full "Chapter 1: Romance Dawn". Must stay shrinkable:
                    with shrink-0 the percentage max-width can't resolve
                    during the list's intrinsic sizing, and one long name
                    widens the whole page past a phone screen. */}
                <span className="min-w-[3.5rem] max-w-[60%] truncate text-sm font-medium tabular-nums">
                  {row.name}
                </span>
                <span className="truncate text-sm text-muted-foreground">
                  {row.note ?? ""}
                </span>
                {row.archived && !row.locked && (
                  <Zap
                    className="ml-auto h-3.5 w-3.5 shrink-0 self-center text-primary"
                    aria-label="In catalog — opens fast"
                  />
                )}
                {row.locked && (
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
