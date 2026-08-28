import { Search } from "lucide-react";
import { useMemo, useState } from "react";

import { SeriesCard } from "@/components/library/series-card";
import type { Shelf } from "@/hooks/use-library";
import type {
  ChapterRow,
  LibrarySource,
  ProgressMap,
  SeriesRow,
} from "@/lib/library";

/**
 * The shelf itself.
 *
 * A filter box rather than Komga's A–Z strip: the strip is worth its
 * width when the grid is paginated server-side and jumping is the only
 * way to reach the far end, and worth nothing here, where every row is
 * already in memory and typing three letters beats scrubbing an
 * alphabet.
 */
export function SeriesGrid({
  source,
  shelf,
  progress,
  busy,
  onContinue,
}: {
  source: LibrarySource;
  shelf: Shelf;
  progress: ProgressMap;
  busy: boolean;
  onContinue: (series: SeriesRow, chapter: ChapterRow) => void;
}) {
  const [query, setQuery] = useState("");

  const needle = query.trim().toLocaleLowerCase();
  const matches = useMemo(
    () =>
      needle
        ? shelf.series.filter((series) =>
            series.name.toLocaleLowerCase().includes(needle)
          )
        : shelf.series,
    [shelf.series, needle]
  );

  if (shelf.series.length === 0) {
    return (
      <Empty
        heading="Nothing on this shelf yet"
        body="Scan the folder to fill it, or connect a folder laid out as one directory per series."
      />
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between gap-4">
        <label className="relative w-full max-w-xs">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
            aria-hidden
          />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Filter series"
            aria-label="Filter series"
            className="h-9 w-full rounded-md border border-input bg-background/60 pl-9 pr-3 text-sm placeholder:text-muted-foreground focus-visible:border-primary/50 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
          />
        </label>
        {needle && (
          <p className="shrink-0 text-xs tabular-nums text-muted-foreground">
            {matches.length} of {shelf.series.length}
          </p>
        )}
      </div>

      {matches.length === 0 ? (
        <Empty
          heading={`Nothing matches "${query.trim()}"`}
          body="Series are matched on the folder name, which is what the scan reads them from."
        />
      ) : (
        // gap-x smaller than gap-y: the stacked page edges lean into the
        // space on the right of every tile, and the titles need room to
        // run to two lines without touching the row below.
        <ul className="grid grid-cols-2 gap-x-5 gap-y-7 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
          {matches.map((series) => (
            <SeriesCard
              key={series.path}
              source={source}
              series={series}
              chapters={chaptersOf(shelf, series.path)}
              progress={progress}
              busy={busy}
              onContinue={onContinue}
            />
          ))}
        </ul>
      )}
    </div>
  );
}

const NO_CHAPTERS: ChapterRow[] = [];

/**
 * Shared empty array rather than a fresh one per miss: the tile's cover
 * effect keys on this identity, and a new array every render would have
 * it revoke and re-fetch its cover on every keystroke in the filter.
 */
function chaptersOf(shelf: Shelf, path: string): ChapterRow[] {
  return shelf.chapters.get(path) ?? NO_CHAPTERS;
}

function Empty({ heading, body }: { heading: string; body: string }) {
  return (
    <div className="rounded-lg border border-dashed border-border/70 px-6 py-14 text-center">
      <p className="text-sm font-medium">{heading}</p>
      <p className="mx-auto mt-1.5 max-w-sm text-sm text-muted-foreground">
        {body}
      </p>
    </div>
  );
}
