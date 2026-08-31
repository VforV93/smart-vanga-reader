/**
 * What the library screens need from the catalogue, and nothing more.
 *
 * The shelf is read whole: one pass for the series and one for every
 * chapter of the source, grouped in memory. It reads like too much until
 * you count what the grid needs per tile — the chapter count, whether
 * anything has been read, and which file the cover comes from — and
 * notice that fetching those per series would be one indexed read per
 * tile against rows that all live in the same key range anyway. One read
 * of a few thousand small rows is faster than two hundred of one.
 *
 * Local state machines, as everywhere else in this app: a library open
 * in two tabs is two catalogues read at two moments, and the second one
 * finds out about a rescan when it rescans or reloads. IndexedDB has no
 * `storage` event to make that better with.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  chapterProgress,
  compareChapters,
  connectedSource,
  listAllChapters,
  listSeries,
  listSources,
  scanSource,
  watchDriveAuth,
  type ChapterRow,
  type ConnectedSource,
  type LibrarySource,
  type ProgressMap,
  type ScanSummary,
  type SeriesRow,
  type SourceRecord,
  type SourceStatus,
} from "@/lib/library";
import { PROGRESS_PREFIX, readReaderProgress } from "@/lib/reader-progress";

/** A source's whole catalogue, laid out the way the screens read it. */
export interface Shelf {
  series: SeriesRow[];
  /** This source's chapters by series path, each in reading order. */
  chapters: Map<string, ChapterRow[]>;
  /** Every chapter of the source, for the questions asked across series. */
  all: ChapterRow[];
}

export type ShelfPhase =
  | { kind: "loading" }
  | { kind: "ready"; shelf: Shelf }
  | { kind: "error"; message: string };

/**
 * The folders the user has connected. `null` until the first read
 * answers — the screens above this branch on whether a library exists at
 * all, and guessing "no" for a frame would flash the wrong page.
 */
export function useSources() {
  const [records, setRecords] = useState<SourceRecord[] | null>(null);

  const reload = useCallback(async () => {
    try {
      setRecords(await listSources());
    } catch {
      // A browser with IndexedDB switched off has no library and can't
      // be given one. It gets the file-at-a-time app instead.
      setRecords([]);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { records, reload };
}

/**
 * How big the shelf is, for the card on home that points at it without
 * showing it.
 *
 * "unknown" is a state of its own because the card says something
 * different in the other two, and guessing wrong for a frame would flash
 * "Set up your library" at someone who set one up months ago.
 *
 * Counted from the series rows alone — each carries the chapter count
 * its scan found — so this is one small read per folder rather than
 * every chapter row in the library, which is what the shelf screen
 * itself does and what makes it the slower page.
 */
export type LibrarySummary =
  | { kind: "unknown" }
  | { kind: "empty" }
  | { kind: "ready"; label: string; series: number; chapters: number };

export function useLibrarySummary(): LibrarySummary {
  const [summary, setSummary] = useState<LibrarySummary>({ kind: "unknown" });

  useEffect(() => {
    let live = true;
    void (async () => {
      let records: SourceRecord[];
      try {
        records = await listSources();
      } catch {
        // No IndexedDB, no library, and no way to offer one.
        if (live) setSummary({ kind: "empty" });
        return;
      }
      if (records.length === 0) {
        if (live) setSummary({ kind: "empty" });
        return;
      }
      const shelves = await Promise.all(
        records.map((record) => listSeries(record.id))
      );
      if (!live) return;
      const rows = shelves.flat();
      setSummary({
        kind: "ready",
        // Which folder it is only helps while there is one of them.
        label:
          records.length === 1
            ? records[0].label
            : `${records.length} folders`,
        series: rows.length,
        chapters: rows.reduce((total, row) => total + row.chapterCount, 0),
      });
    })();
    return () => {
      live = false;
    };
  }, []);

  return summary;
}

export function useShelf(record: SourceRecord | null) {
  const [phase, setPhase] = useState<ShelfPhase>({ kind: "loading" });
  const sourceId = record?.id ?? null;

  // A reload racing a source switch must not land the old shelf under
  // the new header.
  const generation = useRef(0);

  const reload = useCallback(async () => {
    const mine = ++generation.current;
    if (!sourceId) {
      setPhase({ kind: "ready", shelf: emptyShelf() });
      return;
    }
    try {
      const [series, chapters] = await Promise.all([
        listSeries(sourceId),
        listAllChapters(sourceId),
      ]);
      if (mine !== generation.current) return;
      setPhase({ kind: "ready", shelf: shelfFrom(series, chapters) });
    } catch {
      if (mine !== generation.current) return;
      setPhase({
        kind: "error",
        message: "This library's catalogue couldn't be read.",
      });
    }
  }, [sourceId]);

  useEffect(() => {
    setPhase({ kind: "loading" });
    void reload();
  }, [reload]);

  return { phase, reload };
}

function emptyShelf(): Shelf {
  return { series: [], chapters: new Map(), all: [] };
}

function shelfFrom(series: SeriesRow[], chapters: ChapterRow[]): Shelf {
  const bySeries = new Map<string, ChapterRow[]>();
  for (const chapter of chapters) {
    const group = bySeries.get(chapter.seriesPath);
    if (group) group.push(chapter);
    else bySeries.set(chapter.seriesPath, [chapter]);
  }
  // The catalogue hands rows back in key order, which is the path
  // sorted as text: "Chapter 10" before "Chapter 2".
  for (const group of bySeries.values()) group.sort(compareChapters);
  return { series, chapters: bySeries, all: chapters };
}

/**
 * Where the reader got to in every chapter of a list.
 *
 * Read in one pass rather than per row: this is localStorage, so the
 * cost is a parse per chapter that has ever been opened and nothing at
 * all for the rest, and a hook per row would mean a `storage` listener
 * per row on a shelf of several hundred.
 *
 * The listener is what keeps a second tab honest — reading a chapter
 * there moves the bar here. Within one tab the reader lives in an
 * iframe, which is a document of its own, so its writes arrive the same
 * way.
 */
export function useChapterProgress(chapters: ChapterRow[]): ProgressMap {
  const [progress, setProgress] = useState<ProgressMap>(() => progressOf(chapters));

  useEffect(() => {
    setProgress(progressOf(chapters));
    const onStorage = (event: StorageEvent) => {
      // A null key is `localStorage.clear()`, which is every chapter.
      if (event.key === null || event.key.startsWith(PROGRESS_PREFIX)) {
        setProgress(progressOf(chapters));
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [chapters]);

  return progress;
}

function progressOf(chapters: ChapterRow[]): ProgressMap {
  const progress: ProgressMap = new Map();
  for (const row of chapters) {
    if (!row.jobId) continue;
    const seen = chapterProgress(readReaderProgress(row.jobId));
    if (seen) progress.set(row.path, seen);
  }
  return progress;
}

/**
 * A stored source as something readable, kept stable across renders so
 * effects that depend on it don't re-run on every keystroke elsewhere.
 */
export function useConnectedSource(
  record: SourceRecord | null
): ConnectedSource | null {
  return useMemo(() => (record ? connectedSource(record) : null), [record]);
}

/**
 * Whether the source still reads.
 *
 * What "asking" costs is the provider's business, and the two answer
 * differently: a folder handle can be queried for its permission without
 * anyone noticing, while a Drive source deliberately answers out of what
 * it already knows rather than requesting a token, because a token
 * request is a thing the user sees. So this asks on mount and then waits
 * to be told — a background read that discovers the Drive grant has
 * lapsed is what usually changes the answer, and it happens long after
 * this effect has run.
 */
export function useSourceStatus(source: ConnectedSource | null) {
  const [status, setStatus] = useState<SourceStatus | null>(null);

  const refresh = useCallback(async () => {
    if (!source) {
      setStatus(null);
      return;
    }
    setStatus(await source.status());
  }, [source]);

  useEffect(() => {
    void refresh();
    return watchDriveAuth(() => void refresh());
  }, [refresh]);

  return { status, refresh };
}

export type ScanPhase =
  | { kind: "idle" }
  | { kind: "scanning"; done: number; total: number }
  | { kind: "done"; summary: ScanSummary }
  | { kind: "error"; message: string };

/**
 * A walk of the shelf, with a count to show while it runs.
 *
 * `run` resolves when the catalogue has been written, so the caller can
 * reload the shelf straight after it rather than watching for a phase.
 */
export function useScan() {
  const [phase, setPhase] = useState<ScanPhase>({ kind: "idle" });

  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const run = useCallback(async (source: LibrarySource) => {
    if (live.current) setPhase({ kind: "scanning", done: 0, total: 0 });
    try {
      const summary = await scanSource(source, (done, total) => {
        if (live.current) setPhase({ kind: "scanning", done, total });
      });
      if (live.current) setPhase({ kind: "done", summary });
    } catch (err) {
      if (live.current) {
        setPhase({
          kind: "error",
          message:
            err instanceof Error
              ? err.message
              : "That shelf couldn't be read all the way through.",
        });
      }
    }
  }, []);

  const dismiss = useCallback(() => setPhase({ kind: "idle" }), []);

  return { phase, run, dismiss };
}
