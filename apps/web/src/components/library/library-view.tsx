import { FolderPlus, Library, RefreshCw, Unplug } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { ScanProgress } from "@/components/library/scan-progress";
import { SeriesGrid } from "@/components/library/series-grid";
import {
  SourceSheet,
  StatusChip,
  when,
} from "@/components/library/source-sheet";
import { TopBar } from "@/components/library/top-bar";
import { OpenPicker } from "@/components/open-flow";
import { OpenProgress } from "@/components/open-progress";
import { Button } from "@/components/ui/button";
import {
  useChapterProgress,
  useConnectedSource,
  useScan,
  useShelf,
  useSourceStatus,
  useSources,
} from "@/hooks/use-library";
import { useOpenChapter } from "@/hooks/use-open-chapter";
import {
  connectedSource,
  seriesTitle,
  type ChapterRow,
  type SeriesRow,
  type SourceRecord,
} from "@/lib/library";
import { cn } from "@/lib/utils";

/**
 * The library screen: one connected folder's shelf, and the ways to
 * change which folders there are.
 *
 * One source at a time rather than every shelf merged into one grid.
 * Everything in the header belongs to a particular folder — whether it
 * can be read, when it was last looked through, how to forget it — and
 * a merged grid would have had to answer those per tile instead.
 */
const NO_CHAPTERS: ChapterRow[] = [];

export function LibraryView() {
  const { records, reload: reloadSources } = useSources();
  const [chosen, setChosen] = useState<string | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);

  const active =
    records?.find((record) => record.id === chosen) ?? records?.[0] ?? null;
  const source = useConnectedSource(active);
  const { status } = useSourceStatus(source);
  const { phase: shelf, reload: reloadShelf } = useShelf(active);
  const scan = useScan();

  const open = useOpenChapter();
  const progress = useChapterProgress(
    shelf.kind === "ready" ? shelf.shelf.all : NO_CHAPTERS
  );

  // "Continue" on a tile skips the series page entirely: the chapter it
  // names is the one the shelf already worked out you want.
  const onContinue = useCallback(
    (series: SeriesRow, chapter: ChapterRow) => {
      if (!source) return;
      void open.openLibraryChapter(source, seriesTitle(series), chapter);
    },
    [source, open]
  );

  // Where a series page sends someone whose folder needs picking again:
  // the panel that does it is here. Dropped from the URL once it has
  // been acted on, so going back doesn't re-open the panel.
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    if (params.get("folders") !== "1") return;
    setSheetOpen(true);
    const next = new URLSearchParams(params);
    next.delete("folders");
    setParams(next, { replace: true });
  }, [params, setParams]);

  const runScan = useCallback(
    async (record: SourceRecord) => {
      setSheetOpen(false);
      setChosen(record.id);
      await scan.run(connectedSource(record));
      // Both: the source row now carries a new `lastScan`, and the
      // shelf under it has been rewritten. Reloading the sources also
      // re-runs the shelf effect when the scan was for a folder that
      // wasn't the one on screen.
      await Promise.all([reloadSources(), reloadShelf()]);
    },
    [scan, reloadSources, reloadShelf]
  );

  // A folder connected a moment ago has an empty catalogue, and a
  // library that shows nothing until you find the Rescan button is a
  // library that looks broken. Only ever once per source per visit: a
  // scan that fails must not become a loop.
  const walked = useRef(new Set<string>());
  useEffect(() => {
    if (!active || active.lastScan !== null || status !== "ready") return;
    if (walked.current.has(active.id)) return;
    walked.current.add(active.id);
    void runScan(active);
  }, [active, status, runScan]);

  return (
    <div className="shelf-field flex min-h-full flex-col">
      <TopBar onFolders={() => setSheetOpen(true)} />

      <main className="mx-auto w-full max-w-7xl flex-1 px-4 pb-20 sm:px-6">
        {records === null ? null : records.length === 0 ? (
          <NoSources onConnect={() => setSheetOpen(true)} />
        ) : (
          <div className="space-y-7">
            <ShelfHeader
              records={records}
              active={active}
              chosenId={active?.id ?? null}
              onChoose={setChosen}
              status={status}
              summary={
                shelf.kind === "ready"
                  ? {
                      series: shelf.shelf.series.length,
                      chapters: shelf.shelf.all.length,
                    }
                  : null
              }
              busy={scan.phase.kind === "scanning"}
              onRescan={() => active && void runScan(active)}
              onReconnect={() => setSheetOpen(true)}
            />

            <ScanProgress phase={scan.phase} onDismiss={scan.dismiss} />
            <OpenProgress machine={open} onReconnect={() => setSheetOpen(true)} />

            {shelf.kind === "loading" && <Skeleton />}
            {shelf.kind === "error" && (
              <p className="rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive">
                {shelf.message}
              </p>
            )}
            {shelf.kind === "ready" && source && (
              <SeriesGrid
                source={source}
                shelf={shelf.shelf}
                progress={progress}
                busy={open.busy}
                onContinue={onContinue}
              />
            )}

            <OpenPicker variant="compact" machine={open} />
          </div>
        )}
      </main>

      {sheetOpen && records && (
        <SourceSheet
          records={records}
          onClose={() => setSheetOpen(false)}
          onChanged={reloadSources}
          onScan={(record) => void runScan(record)}
        />
      )}
    </div>
  );
}

function ShelfHeader({
  records,
  active,
  chosenId,
  onChoose,
  status,
  summary,
  busy,
  onRescan,
  onReconnect,
}: {
  records: SourceRecord[];
  active: SourceRecord | null;
  chosenId: string | null;
  onChoose: (id: string) => void;
  status: ReturnType<typeof useSourceStatus>["status"];
  summary: { series: number; chapters: number } | null;
  busy: boolean;
  onRescan: () => void;
  onReconnect: () => void;
}) {
  if (!active) return null;
  const readable = status === "ready";

  return (
    <div className="space-y-4 pt-8">
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
        <div className="min-w-0 space-y-1.5">
          <p className="text-[0.65rem] font-semibold uppercase tracking-[0.2em] text-muted-foreground">
            Your shelf
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="truncate text-3xl font-bold tracking-tight sm:text-4xl">
              {active.label}
            </h1>
            <StatusChip status={status} />
          </div>
          <p className="text-sm text-muted-foreground">
            {summary
              ? `${summary.series.toLocaleString()} series · ${summary.chapters.toLocaleString()} chapters`
              : "Reading the catalogue…"}
            {active.lastScan && ` · looked through ${when(active.lastScan)}`}
          </p>
        </div>

        <div className="flex items-center gap-2">
          {!readable && status !== null && (
            <Button type="button" size="sm" onClick={onReconnect}>
              <Unplug className="h-3.5 w-3.5" />
              Reconnect
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={!readable || busy}
            onClick={onRescan}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", busy && "animate-spin")} />
            Rescan
          </Button>
        </div>
      </div>

      {records.length > 1 && (
        <div className="flex flex-wrap gap-2">
          {records.map((record) => (
            <button
              key={record.id}
              type="button"
              onClick={() => onChoose(record.id)}
              className={cn(
                "rounded-full border px-3 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary",
                record.id === (chosenId ?? records[0]?.id)
                  ? "border-primary/50 bg-primary/15 text-primary"
                  : "border-border text-muted-foreground hover:border-primary/40 hover:text-foreground"
              )}
            >
              {record.label}
            </button>
          ))}
        </div>
      )}

      {/* A rule that starts warm and dissolves, rather than a border
          that squares the header off from the shelf. */}
      <div className="h-px bg-gradient-to-r from-primary/60 via-border to-transparent" />
    </div>
  );
}

/**
 * The library before there is one. Deliberately the only screen with a
 * plain invitation on it: connecting a folder is a one-time thing, and
 * once it is done this is never seen again.
 */
function NoSources({ onConnect }: { onConnect: () => void }) {
  return (
    <div className="grid flex-1 place-items-center py-24">
      <div className="max-w-md space-y-4 text-center">
        <div className="mx-auto grid h-14 w-14 place-items-center rounded-xl border border-primary/30 bg-primary/10">
          <Library className="h-6 w-6 text-primary" aria-hidden />
        </div>
        <h1 className="text-2xl font-bold tracking-tight">
          Point Vanga at your comics
        </h1>
        <p className="text-sm text-muted-foreground">
          Connect a folder laid out one directory per series, the way Komga
          and Kavita expect, and it becomes a shelf here. The files never
          leave this device. Only pages Vanga hasn't panelled before are
          sent, and only when you open a chapter.
        </p>
        <Button type="button" onClick={onConnect}>
          <FolderPlus className="h-4 w-4" />
          Connect a folder
        </Button>
      </div>
    </div>
  );
}

/** Tile-shaped placeholders, so the grid doesn't jump when it fills. */
function Skeleton() {
  return (
    <ul
      aria-hidden
      className="grid grid-cols-2 gap-x-5 gap-y-7 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6"
    >
      {Array.from({ length: 12 }, (_, i) => (
        <li
          key={i}
          className="aspect-[2/3] w-full animate-pulse rounded-r-lg bg-secondary/50"
        />
      ))}
    </ul>
  );
}
