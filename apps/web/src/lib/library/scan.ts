/**
 * Bringing the catalogue back in line with the shelf.
 *
 * A scan is a reconciliation, not a rebuild, because two columns can't
 * be re-derived by walking a folder: `jobId`, which says these bytes
 * have already been panelled, and `lastReadAt`, which says where the
 * reader got to. Dropping the catalogue and re-walking would lose both,
 * so instead the walk is compared against what is stored and only the
 * differences are written.
 *
 * The comparison is `reconcile`, deliberately pure: given the rows there
 * were and the entries there are, it says what to write and what to
 * delete. Everything that touches a disk or a database is in
 * `scanSource` around it, which is what makes the rule that actually
 * matters — when a chapter's bytes change, its `jobId` no longer
 * describes them and has to go — something that can be checked without
 * a browser.
 */

import { parseChapterName } from "@/lib/chapter-meta";
import {
  applyCatalogWrite,
  listAllChapters,
  listSeries,
  type CatalogWrite,
  type ChapterRow,
  type SeriesRow,
} from "@/lib/library/db";
import type { ChapterEntry, LibrarySource, SeriesEntry } from "@/lib/library/types";

/** One series as the walk found it. */
export interface ScannedSeries {
  entry: SeriesEntry;
  chapters: ChapterEntry[];
}

/** The catalogue rows a source already has. */
export interface Catalog {
  series: SeriesRow[];
  chapters: ChapterRow[];
}

export interface Reconciliation extends CatalogWrite {
  /**
   * Chapters whose bytes changed under a job id, which is now gone.
   * Reported so a scan can say what it invalidated.
   */
  clearedJobIds: string[];
}

export interface ScanSummary {
  series: number;
  chapters: number;
  removed: number;
  clearedJobIds: number;
  scannedAt: number;
}

/**
 * What the catalogue should say, given what it says now and what is on
 * the shelf. No I/O — every input is an argument, `scannedAt` included,
 * so the same inputs always produce the same plan.
 */
export function reconcile(
  sourceId: string,
  previous: Catalog,
  scanned: ScannedSeries[],
  scannedAt: number
): Reconciliation {
  const oldSeries = new Map(previous.series.map((row) => [row.path, row]));
  const oldChapters = new Map(previous.chapters.map((row) => [row.path, row]));

  const series: SeriesRow[] = [];
  const chapters: ChapterRow[] = [];
  const clearedJobIds: string[] = [];
  const covers = new Set<string>();
  const seenSeries = new Set<string>();
  const seenChapters = new Set<string>();

  for (const found of scanned) {
    // A folder with nothing readable in it isn't a series. It is much
    // more often a stray directory than a series we failed to parse,
    // and listing it would give the user a shelf they can't open.
    if (found.chapters.length === 0) continue;

    const { entry } = found;
    const was = oldSeries.get(entry.path);
    seenSeries.add(entry.path);
    series.push({
      sourceId,
      path: entry.path,
      name: entry.name,
      coverPath: entry.coverPath,
      mtime: entry.mtime,
      chapterCount: found.chapters.length,
      scannedAt,
      // Read from `series.json` lazily, later; a scan must not throw
      // away what a previous read of it found.
      meta: was?.meta ?? null,
    });
    if (was && was.coverPath && was.coverPath !== entry.coverPath) {
      covers.add(was.coverPath);
    }

    for (const chapter of found.chapters) {
      const before = oldChapters.get(chapter.path);
      const changed =
        before !== undefined &&
        (before.size !== chapter.size || before.mtime !== chapter.mtime);
      if (changed && before.jobId !== null) clearedJobIds.push(chapter.path);
      // A rewritten chapter's thumbnail is of the old bytes.
      if (changed) covers.add(chapter.path);
      seenChapters.add(chapter.path);

      // `parseChapterName` reads a whole release name — series, then a
      // marker, then a title — and gives up on a number with nothing in
      // front of it, since that is a chapter naming itself and no
      // series. Inside a library that is the *normal* case: a folder
      // called "Chapter 2 - The Sea" is only named relative to the
      // series folder above it. Putting the series name back in front
      // hands the parser the shape it expects, and the series it reads
      // back out is discarded — the folder already said that.
      const parsed = parseChapterName(`${entry.name} ${chapter.name}`);
      chapters.push({
        sourceId,
        seriesPath: entry.path,
        path: chapter.path,
        name: chapter.name,
        kind: chapter.kind,
        size: chapter.size,
        mtime: chapter.mtime,
        number: parsed.chapter,
        title: parsed.title,
        // The job id names a set of page hashes. Different bytes hash
        // differently, so the old id describes a different chapter.
        jobId: changed ? null : (before?.jobId ?? null),
        // Where someone got to is about the chapter, not the bytes, so
        // it survives a re-encode or a re-download.
        lastReadAt: before?.lastReadAt ?? null,
      });
    }
  }

  const removedSeries: string[] = [];
  for (const row of previous.series) {
    if (seenSeries.has(row.path)) continue;
    removedSeries.push(row.path);
    if (row.coverPath) covers.add(row.coverPath);
  }

  const removedChapters: string[] = [];
  for (const row of previous.chapters) {
    if (seenChapters.has(row.path)) continue;
    removedChapters.push(row.path);
    covers.add(row.path);
  }

  return {
    series,
    chapters,
    removedSeries,
    removedChapters,
    removedCovers: [...covers],
    clearedJobIds,
  };
}

/**
 * Walk a source and land what it found.
 *
 * Series are walked one at a time rather than in parallel: the local
 * provider's cost is thousands of small `getFile` calls and running
 * them all at once buys nothing while making the progress meaningless.
 */
export async function scanSource(
  source: LibrarySource,
  onProgress: (seriesDone: number, seriesTotal: number) => void
): Promise<ScanSummary> {
  const entries = await source.listSeries();
  onProgress(0, entries.length);

  const scanned: ScannedSeries[] = [];
  for (const entry of entries) {
    scanned.push({ entry, chapters: await source.listChapters(entry) });
    onProgress(scanned.length, entries.length);
  }

  const previous: Catalog = {
    series: await listSeries(source.id),
    chapters: await listAllChapters(source.id),
  };
  const scannedAt = Date.now();
  const plan = reconcile(source.id, previous, scanned, scannedAt);
  await applyCatalogWrite(source.id, plan, scannedAt);

  return {
    series: plan.series.length,
    chapters: plan.chapters.length,
    removed: plan.removedSeries.length + plan.removedChapters.length,
    clearedJobIds: plan.clearedJobIds.length,
    scannedAt,
  };
}
