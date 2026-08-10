import { useNavigate } from "react-router-dom";

import {
  useReaderProgress,
  useRecentChapters,
  type RecentChapter,
} from "@/hooks/use-recent-chapters";

/**
 * Recently-viewed chapters, grouped by series. Ordered by:
 *   - Series: most recently touched first
 *   - Chapters within a series: chapter number ascending (natural
 *     reading order)
 */
export function RecentChapters() {
  const { recent, clear } = useRecentChapters();
  const navigate = useNavigate();

  if (recent.length === 0) return null;
  const groups = groupBySeries(recent);

  return (
    <section aria-label="Recently viewed" className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
          Recently viewed
        </h2>
        <button
          type="button"
          onClick={clear}
          className="text-xs text-muted-foreground/70 transition-colors hover:text-foreground"
        >
          Clear
        </button>
      </div>
      <ul className="space-y-4">
        {groups.map((g) => (
          <li key={g.series} className="rounded-md border border-border bg-card p-3">
            <p className="text-sm font-medium">{g.series}</p>
            <ul className="mt-2 space-y-0.5">
              {g.chapters.map((c) => (
                <ChapterRow
                  key={c.job_id}
                  chapter={c}
                  onOpen={() => navigate(`/read/${c.job_id}`)}
                />
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </section>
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
