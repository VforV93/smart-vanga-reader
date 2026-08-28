import { ArrowLeft } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ChapterList } from "@/components/library/chapter-list";
import { CoverTile } from "@/components/library/cover-tile";
import { TopBar } from "@/components/library/top-bar";
import { OpenProgress } from "@/components/open-progress";
import { useChapterProgress, useConnectedSource } from "@/hooks/use-library";
import { useOpenChapter } from "@/hooks/use-open-chapter";
import {
  compareChapters,
  coverFor,
  getSource,
  joinPath,
  listChapters,
  listSeries,
  parseSeriesJson,
  putSeries,
  SERIES_JSON,
  seriesTitle,
  sourceFrom,
  type ChapterRow,
  type SeriesRow,
  type SourceRecord,
} from "@/lib/library";

/**
 * One series: its picture, whatever the shelf says about it, and what
 * is in it.
 *
 * Everything here comes out of the catalogue except `series.json`, which
 * is read the first time the series is opened and written back into its
 * row. A scan deliberately doesn't read it — that would be one extra
 * file opened per series on a walk that is already the slowest thing the
 * app does, to fill in a description almost nobody will look at.
 */

type Phase =
  | { kind: "loading" }
  | { kind: "missing" }
  | {
      kind: "ready";
      record: SourceRecord;
      series: SeriesRow;
      chapters: ChapterRow[];
    };

const NO_CHAPTERS: ChapterRow[] = [];

export function SeriesPage() {
  const { sourceId, seriesKey } = useParams<{
    sourceId: string;
    seriesKey: string;
  }>();
  const navigate = useNavigate();
  const path = seriesKey ? decodeURIComponent(seriesKey) : null;
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });

  useEffect(() => {
    if (!sourceId || !path) {
      setPhase({ kind: "missing" });
      return;
    }
    let live = true;
    void (async () => {
      try {
        const record = await getSource(sourceId);
        if (!record) {
          if (live) setPhase({ kind: "missing" });
          return;
        }
        const [everySeries, chapters] = await Promise.all([
          listSeries(sourceId),
          listChapters(sourceId, path),
        ]);
        const series = everySeries.find((row) => row.path === path);
        if (!live) return;
        setPhase(
          series
            ? {
                kind: "ready",
                record,
                series,
                chapters: [...chapters].sort(compareChapters),
              }
            : { kind: "missing" }
        );
      } catch {
        if (live) setPhase({ kind: "missing" });
      }
    })();
    return () => {
      live = false;
    };
  }, [sourceId, path]);

  useSeriesMeta(phase, setPhase);

  const source = useConnectedSource(phase.kind === "ready" ? phase.record : null);
  const progress = useChapterProgress(
    phase.kind === "ready" ? phase.chapters : NO_CHAPTERS
  );
  const open = useOpenChapter();

  // What to try again after a folder is reconnected. A chapter that
  // failed because its folder had gone away is the one failure worth
  // resuming by itself: the user has just answered the only question
  // standing between them and the chapter they asked for.
  const pending = useRef<ChapterRow | null>(null);

  const title = phase.kind === "ready" ? seriesTitle(phase.series) : "";
  const openChapter = useCallback(
    (chapter: ChapterRow) => {
      if (!source) return;
      pending.current = chapter;
      void open.openLibraryChapter(source, title, chapter);
    },
    [source, title, open]
  );

  const reconnect = useCallback(() => {
    void (async () => {
      // A folder this browser only borrowed for one visit can't be
      // re-granted — only a fresh pick attaches it, and the picker for
      // that lives in the shelf's folder panel.
      if (!source || (await source.reconnect()) !== "ready") {
        navigate("/library?folders=1");
        return;
      }
      const again = pending.current;
      if (again) openChapter(again);
      else open.reset();
    })();
  }, [source, navigate, openChapter, open]);

  return (
    <div className="shelf-field min-h-full">
      <TopBar onFolders={null} />
      <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-6">
        <Link
          to="/library"
          className="inline-flex items-center gap-1.5 rounded text-sm text-muted-foreground transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden />
          Your shelf
        </Link>

        {phase.kind === "missing" && (
          <p className="mt-16 text-center text-sm text-muted-foreground">
            This series isn't in the catalogue any more. Rescan the folder
            from your shelf to bring it back.
          </p>
        )}

        {phase.kind === "ready" && (
          <div className="mt-6 space-y-10">
            <Hero
              record={phase.record}
              series={phase.series}
              chapters={phase.chapters}
            />
            <section className="space-y-3">
              <h2 className="text-[0.65rem] font-semibold uppercase tracking-[0.2em] text-muted-foreground">
                Chapters
              </h2>
              <OpenProgress machine={open} onReconnect={reconnect} />
              <ChapterList
                chapters={phase.chapters}
                progress={progress}
                busy={open.busy}
                onOpen={openChapter}
              />
            </section>
          </div>
        )}
      </div>
    </div>
  );
}

function Hero({
  record,
  series,
  chapters,
}: {
  record: SourceRecord;
  series: SeriesRow;
  chapters: ChapterRow[];
}) {
  const cover = useCover(record, series, chapters);
  const meta = series.meta;

  return (
    <div className="flex flex-col gap-7 sm:flex-row sm:gap-9">
      <div className="w-40 shrink-0 self-center sm:w-52 sm:self-start">
        <CoverTile
          cover={cover}
          name={series.name}
          glyph="text-7xl"
          scrim={false}
        />
      </div>

      <div className="min-w-0 flex-1 space-y-4">
        <div className="space-y-2">
          <p className="text-[0.65rem] font-semibold uppercase tracking-[0.2em] text-muted-foreground">
            {record.label}
          </p>
          <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">
            {seriesTitle(series)}
          </h1>
          <p className="text-sm text-muted-foreground">
            {series.chapterCount === 1
              ? "1 chapter"
              : `${series.chapterCount.toLocaleString()} chapters`}
          </p>
        </div>

        {(meta?.publisher || meta?.status) && (
          <div className="flex flex-wrap gap-2">
            {meta.publisher && <Tag>{meta.publisher}</Tag>}
            {meta.status && <Tag>{meta.status}</Tag>}
          </div>
        )}

        {meta?.description && (
          <p className="max-w-prose whitespace-pre-line text-sm leading-relaxed text-muted-foreground">
            {meta.description}
          </p>
        )}
      </div>
    </div>
  );
}

function Tag({ children }: { children: string }) {
  return (
    <span className="rounded-full border border-border px-2.5 py-0.5 text-xs text-muted-foreground">
      {children}
    </span>
  );
}

/** The hero cover, which is above the fold and so never deferred. */
function useCover(
  record: SourceRecord,
  series: SeriesRow,
  chapters: ChapterRow[]
): string | null {
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    let created: string | null = null;
    void coverFor(sourceFrom(record), series, chapters)
      .then((blob) => {
        if (!live || !blob) return;
        created = URL.createObjectURL(blob);
        setUrl(created);
      })
      .catch(() => {});
    return () => {
      live = false;
      if (created) URL.revokeObjectURL(created);
    };
  }, [record, series, chapters]);

  return url;
}

/**
 * Series that have already been looked at for a sidecar this visit. A
 * shelf laid out without `series.json` is the normal case, and a missing
 * file costs a failed open every time the page is revisited otherwise.
 */
const asked = new Set<string>();

function useSeriesMeta(
  phase: Phase,
  setPhase: (update: (previous: Phase) => Phase) => void
): void {
  useEffect(() => {
    if (phase.kind !== "ready" || phase.series.meta !== null) return;
    const { record, series } = phase;
    const key = `${record.id}\n${series.path}`;
    if (asked.has(key)) return;
    asked.add(key);

    let live = true;
    void (async () => {
      try {
        const bytes = await sourceFrom(record).openFile(
          joinPath(series.path, SERIES_JSON)
        );
        const meta = parseSeriesJson(await bytes.bytes());
        if (!meta) return;
        const row: SeriesRow = { ...series, meta };
        await putSeries(row);
        if (!live) return;
        setPhase((previous) =>
          previous.kind === "ready" && previous.series.path === series.path
            ? { ...previous, series: row }
            : previous
        );
      } catch {
        // No sidecar, or the folder can't be read right now. Neither is
        // worth a message: the folder name is a fine series name.
      }
    })();
    return () => {
      live = false;
    };
  }, [phase, setPhase]);
}
