/**
 * The catalogue: what was on the shelf the last time we looked.
 *
 * Scanning a folder of a few hundred series is slow enough that the
 * library can't be listed by walking it on every visit, so what the walk
 * found is written here and the screens read this instead. It is a
 * cache, not a record — every row can be rebuilt by scanning again, and
 * the two columns that can't (`jobId`, `lastReadAt`) are carried across
 * a rescan deliberately, in `scan.ts`.
 *
 * A database of its own rather than a store inside `svr:chapters`: that
 * one holds page blobs and evicts the oldest chapter to stay under
 * quota, and a catalogue that gets evicted is a library that empties
 * itself. Different lifetimes, different databases.
 *
 * Everything is keyed by `[sourceId, path]`, so one source's rows are a
 * contiguous key range and dropping a source is a range delete.
 */

import type { SeriesMeta } from "@/lib/library/komga";

const DB_NAME = "svr:library";
const DB_VERSION = 1;
const SOURCES = "sources";
const SERIES = "series";
const CHAPTERS = "chapters";
const COVERS = "covers";
const BY_SERIES = "bySeries";

/**
 * A folder the user connected.
 *
 * `handle` is a `FileSystemDirectoryHandle`, which IndexedDB can store
 * because it is structured-cloneable — that is the whole reason the
 * library can come back after a reload. `config` is the provider's own
 * bag; the database doesn't look inside it.
 */
export interface SourceRecord {
  id: string;
  kind: "local" | "gdrive";
  label: string;
  config: Record<string, unknown>;
  handle?: FileSystemDirectoryHandle;
  addedAt: number;
  lastScan: number | null;
}

export interface SeriesRow {
  sourceId: string;
  path: string;
  name: string;
  coverPath: string | null;
  /**
   * The cover file's own modification time, or 0 where there is no cover
   * file. Carried through the scan because it is what tells a stored
   * thumbnail from a stale one: a folder has no mtime of its own, so the
   * picture beside the chapters stands in for the series' (see
   * `local.ts`), and a cover overwritten in place changes nothing else
   * the catalogue records.
   */
  mtime: number;
  chapterCount: number;
  scannedAt: number;
  meta: SeriesMeta | null;
}

export interface ChapterRow {
  sourceId: string;
  seriesPath: string;
  path: string;
  name: string;
  kind: "archive" | "folder";
  size: number;
  mtime: number;
  /** As `parseChapterName` read it: "7.5", not a number. */
  number: string;
  title: string | null;
  /** The job these bytes were panelled under, once they have been. */
  jobId: string | null;
  lastReadAt: number | null;
}

/** A thumbnail decoded once and kept, keyed by the image it came from. */
export interface CoverRow {
  sourceId: string;
  path: string;
  thumb: Blob;
  mtime: number;
}

let handle: Promise<IDBDatabase> | null = null;

function open(): Promise<IDBDatabase> {
  handle ??= new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      db.createObjectStore(SOURCES, { keyPath: "id" });
      db.createObjectStore(SERIES, { keyPath: ["sourceId", "path"] });
      const chapters = db.createObjectStore(CHAPTERS, {
        keyPath: ["sourceId", "path"],
      });
      // Opening a series lists its chapters and nothing else, which is
      // the only query in the app that isn't a key lookup or a full
      // source read.
      chapters.createIndex(BY_SERIES, ["sourceId", "seriesPath"]);
      db.createObjectStore(COVERS, { keyPath: ["sourceId", "path"] });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  return handle;
}

function done(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

function result<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

/**
 * Every row of one source. An array key sorts element by element and an
 * array sorts after any string, so `[id]` to `[id, []]` covers exactly
 * the keys whose first element is this source.
 */
function sourceRange(sourceId: string): IDBKeyRange {
  return IDBKeyRange.bound([sourceId], [sourceId, []]);
}

export async function listSources(): Promise<SourceRecord[]> {
  const db = await open();
  const tx = db.transaction(SOURCES, "readonly");
  const records = await result<SourceRecord[]>(tx.objectStore(SOURCES).getAll());
  return records.sort((a, b) => a.addedAt - b.addedAt);
}

export async function getSource(id: string): Promise<SourceRecord | null> {
  const db = await open();
  const tx = db.transaction(SOURCES, "readonly");
  const record = await result<SourceRecord | undefined>(
    tx.objectStore(SOURCES).get(id)
  );
  return record ?? null;
}

export async function putSource(record: SourceRecord): Promise<void> {
  const db = await open();
  const tx = db.transaction(SOURCES, "readwrite");
  tx.objectStore(SOURCES).put(record);
  await done(tx);
}

/** Forget a folder and everything the scan learned about it. */
export async function deleteSource(id: string): Promise<void> {
  const db = await open();
  const tx = db.transaction([SOURCES, SERIES, CHAPTERS, COVERS], "readwrite");
  tx.objectStore(SOURCES).delete(id);
  const range = sourceRange(id);
  tx.objectStore(SERIES).delete(range);
  tx.objectStore(CHAPTERS).delete(range);
  tx.objectStore(COVERS).delete(range);
  await done(tx);
}

export async function listSeries(sourceId: string): Promise<SeriesRow[]> {
  const db = await open();
  const tx = db.transaction(SERIES, "readonly");
  return result<SeriesRow[]>(tx.objectStore(SERIES).getAll(sourceRange(sourceId)));
}

/**
 * One series row, rewritten. For the fields a scan doesn't fill in —
 * `meta`, read out of `series.json` the first time the series is opened
 * — which is why this is a put of its own rather than part of the
 * scan's transaction.
 */
export async function putSeries(row: SeriesRow): Promise<void> {
  const db = await open();
  const tx = db.transaction(SERIES, "readwrite");
  tx.objectStore(SERIES).put(row);
  await done(tx);
}

/** Every chapter of a source, which is what a rescan compares against. */
export async function listAllChapters(sourceId: string): Promise<ChapterRow[]> {
  const db = await open();
  const tx = db.transaction(CHAPTERS, "readonly");
  return result<ChapterRow[]>(
    tx.objectStore(CHAPTERS).getAll(sourceRange(sourceId))
  );
}

export async function listChapters(
  sourceId: string,
  seriesPath: string
): Promise<ChapterRow[]> {
  const db = await open();
  const tx = db.transaction(CHAPTERS, "readonly");
  return result<ChapterRow[]>(
    tx
      .objectStore(CHAPTERS)
      .index(BY_SERIES)
      .getAll(IDBKeyRange.only([sourceId, seriesPath]))
  );
}

export async function getChapter(
  sourceId: string,
  path: string
): Promise<ChapterRow | null> {
  const db = await open();
  const tx = db.transaction(CHAPTERS, "readonly");
  const row = await result<ChapterRow | undefined>(
    tx.objectStore(CHAPTERS).get([sourceId, path])
  );
  return row ?? null;
}

/**
 * The catalogue row a job's chapter came from, if it came from a shelf
 * at all.
 *
 * A cursor walk rather than an index on `jobId`: this is asked once, by
 * a reader opened cold on a link with no history behind it, and an index
 * would have to be maintained by every scan of every folder to answer
 * it. It stops at the first match, and a chapter opened from the shelf
 * is usually a recent row.
 */
export async function findChapterByJob(
  jobId: string
): Promise<ChapterRow | null> {
  const db = await open();
  const tx = db.transaction(CHAPTERS, "readonly");
  const request = tx.objectStore(CHAPTERS).openCursor();
  return new Promise((resolve, reject) => {
    request.onsuccess = () => {
      const cursor = request.result;
      if (!cursor) {
        resolve(null);
        return;
      }
      const row = cursor.value as ChapterRow;
      if (row.jobId === jobId) {
        resolve(row);
        return;
      }
      cursor.continue();
    };
    request.onerror = () => reject(request.error);
  });
}

export async function putChapter(row: ChapterRow): Promise<void> {
  const db = await open();
  const tx = db.transaction(CHAPTERS, "readwrite");
  tx.objectStore(CHAPTERS).put(row);
  await done(tx);
}

export async function getCover(
  sourceId: string,
  path: string
): Promise<CoverRow | null> {
  const db = await open();
  const tx = db.transaction(COVERS, "readonly");
  const row = await result<CoverRow | undefined>(
    tx.objectStore(COVERS).get([sourceId, path])
  );
  return row ?? null;
}

export async function putCover(row: CoverRow): Promise<void> {
  const db = await open();
  const tx = db.transaction(COVERS, "readwrite");
  tx.objectStore(COVERS).put(row);
  await done(tx);
}

/** What one scan concluded, ready to be written in a single transaction. */
export interface CatalogWrite {
  series: SeriesRow[];
  chapters: ChapterRow[];
  removedSeries: string[];
  removedChapters: string[];
  removedCovers: string[];
}

/**
 * Land a scan's conclusions, all of them or none.
 *
 * One transaction so a scan interrupted halfway through (a closed tab,
 * a revoked permission) leaves the previous catalogue intact rather than
 * a library with some series deleted and their replacements not yet
 * written.
 */
export async function applyCatalogWrite(
  sourceId: string,
  write: CatalogWrite,
  scannedAt: number
): Promise<void> {
  const db = await open();
  const tx = db.transaction([SOURCES, SERIES, CHAPTERS, COVERS], "readwrite");

  const series = tx.objectStore(SERIES);
  for (const path of write.removedSeries) series.delete([sourceId, path]);
  for (const row of write.series) series.put(row);

  const chapters = tx.objectStore(CHAPTERS);
  for (const path of write.removedChapters) chapters.delete([sourceId, path]);
  for (const row of write.chapters) chapters.put(row);

  const covers = tx.objectStore(COVERS);
  for (const path of write.removedCovers) covers.delete([sourceId, path]);

  const sources = tx.objectStore(SOURCES);
  const record = await result<SourceRecord | undefined>(sources.get(sourceId));
  if (record) sources.put({ ...record, lastScan: scannedAt });

  await done(tx);
}
