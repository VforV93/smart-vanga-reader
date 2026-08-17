import { ArrowLeft, Loader2, Search } from "lucide-react";
import { useEffect, useState } from "react";

import { Input } from "@/components/ui/input";
import { useTitleSearch } from "@/hooks/use-title-search";
import { getTitleChapters } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { ChapterSummary, TitleSummary } from "@/types/api";

/** How many chapter rows stay visible before the list scrolls. */
const CHAPTER_LIST_MAX_HEIGHT = "max-h-80";

interface MangaSearchProps {
  disabled: boolean;
  /** Called with the chapter's viewer URL, ready to POST /chapters. */
  onSelectChapter: (url: string) => void;
}

/**
 * Search a series, then pick a chapter from it.
 *
 * Two steps in one component because they are one user intention, and
 * the back-link only makes sense against the search that produced the
 * list. Selecting a chapter hands its `viewer_url` upward — the caller
 * owns submission and job state.
 */
export function MangaSearch({ disabled, onSelectChapter }: MangaSearchProps) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<TitleSummary | null>(null);
  const { titles, loading, error, idle } = useTitleSearch(query);

  if (selected) {
    return (
      <ChapterPicker
        title={selected}
        disabled={disabled}
        onBack={() => setSelected(null)}
        onSelectChapter={onSelectChapter}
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
          disabled={disabled}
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

function ChapterPicker({
  title,
  disabled,
  onBack,
  onSelectChapter,
}: {
  title: TitleSummary;
  disabled: boolean;
  onBack: () => void;
  onSelectChapter: (url: string) => void;
}) {
  const [chapters, setChapters] = useState<ChapterSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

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
      </div>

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

      {chapters && chapters.length > 0 && (
        <ul
          className={cn(
            "divide-y overflow-y-auto rounded-lg border",
            CHAPTER_LIST_MAX_HEIGHT
          )}
        >
          {chapters.map((chapter) => (
            <li key={chapter.chapter_id}>
              <button
                type="button"
                disabled={disabled}
                onClick={() => onSelectChapter(chapter.viewer_url)}
                className="flex w-full items-baseline gap-3 px-3 py-2 text-left transition-colors hover:bg-accent disabled:opacity-50"
              >
                <span className="w-14 shrink-0 text-sm font-medium tabular-nums">
                  {chapter.name}
                </span>
                <span className="truncate text-sm text-muted-foreground">
                  {chapter.sub_title ?? ""}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
