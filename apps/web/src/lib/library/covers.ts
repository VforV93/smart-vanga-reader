/**
 * The picture on the shelf.
 *
 * A cover is the one thing in the library that costs real work: the
 * bytes have to be found, decoded, and scaled down, and a grid of two
 * hundred series would do that two hundred times on every visit. So it
 * happens once. The thumbnail goes into the catalogue's `covers` store
 * and every later visit is a key lookup, which is why the grid can fill
 * instantly on a shelf that took a minute to scan.
 *
 * What a thumbnail is keyed by is the file it was made from, not the
 * series it belongs to. That is what makes it self-invalidating: the
 * scan already deletes the cover row of a chapter whose bytes changed
 * and of a cover file that was replaced (see `reconcile`), so a shelf
 * edited on disk shows the new picture after the next scan without
 * anything here having to notice. Keying by the series would have needed
 * a second invalidation rule that nothing writes.
 *
 * Deciding *which* file is `coverOrigin`, and it is pure: a series with
 * its own `cover.jpg` uses that, otherwise the first chapter stands in
 * for the series, and a series with neither has no cover. Nothing is
 * read to make that decision — the catalogue rows already say — so the
 * cached case never touches the shelf at all.
 */

import type { ByteSource } from "@/lib/byte-source";
import {
  getCover,
  putCover,
  type ChapterRow,
  type SeriesRow,
} from "@/lib/library/db";
import { isImageName, isJunk, naturalCompare } from "@/lib/library/komga";
import { SourceUnavailableError, type LibrarySource } from "@/lib/library/types";
import { readZipDirectory, readZipEntry } from "@/lib/zip";

/** Wide enough for a 2:3 tile at 2x on a phone, small enough to keep. */
const TARGET_WIDTH = 320;

const QUALITY = 0.8;

/**
 * How many covers are built at once. Three because the work is a read
 * plus a decode plus an encode and the decode is the long pole: more
 * parallel decodes make the whole grid arrive later rather than the
 * first row arriving sooner.
 */
const CONCURRENCY = 3;

/** The file a series' picture comes from. */
export type CoverOrigin =
  | { kind: "image"; path: string; mtime: number }
  | { kind: "chapter"; path: string; mtime: number; chapter: ChapterRow };

/**
 * Which file stands for this series, from the catalogue alone.
 *
 * The first chapter is the one first in reading order, matched to what
 * the series page lists at the top — a shelf whose cover is page one of
 * something other than its first chapter looks like a bug.
 */
export function coverOrigin(
  series: SeriesRow,
  chapters: ChapterRow[]
): CoverOrigin | null {
  if (series.coverPath) {
    return { kind: "image", path: series.coverPath, mtime: series.mtime };
  }
  let first: ChapterRow | null = null;
  for (const chapter of chapters) {
    if (!first || naturalCompare(chapter.name, first.name) < 0) first = chapter;
  }
  if (!first) return null;
  return {
    kind: "chapter",
    path: first.path,
    mtime: first.mtime,
    chapter: first,
  };
}

/**
 * This series' thumbnail, from the store if it is there and from the
 * shelf if it isn't. `null` when the series has nothing to show or the
 * bytes wouldn't decode — the grid draws its own placeholder for both,
 * so neither is an error worth reporting.
 */
export async function coverFor(
  source: LibrarySource,
  series: SeriesRow,
  chapters: ChapterRow[]
): Promise<Blob | null> {
  const origin = coverOrigin(series, chapters);
  if (!origin) return null;

  const key = `${source.id}\n${origin.path}`;
  // A cover that failed once fails the same way for the rest of the
  // visit — a corrupt archive, a page in a format this browser won't
  // decode — and a grid that retries on every scroll would grind. Kept
  // in memory rather than written, so a reload is a fresh chance.
  if (failures.has(key)) return null;

  const cached = await getCover(source.id, origin.path);
  if (cached && cached.mtime === origin.mtime) return cached.thumb;

  // Two tiles for one series happen: a re-render mid-build, or the same
  // series on screen twice while the grid re-filters.
  const running = building.get(key);
  if (running) return running;
  const work = build(source, origin, key).finally(() => building.delete(key));
  building.set(key, work);
  return work;
}

const failures = new Set<string>();
const building = new Map<string, Promise<Blob | null>>();

async function build(
  source: LibrarySource,
  origin: CoverOrigin,
  key: string
): Promise<Blob | null> {
  return gate(async () => {
    let thumb: Blob | null = null;
    try {
      const bytes = await readOrigin(source, origin);
      thumb = bytes ? await thumbnail(bytes) : null;
    } catch (err) {
      // A folder that isn't connected right now is the one failure that
      // isn't about these bytes: reconnecting fixes every cover on the
      // shelf at once, and remembering the failure would leave them all
      // blank until a reload.
      if (err instanceof SourceUnavailableError) return null;
      // An unreadable archive, a page in a format the browser won't
      // decode, an entry that went missing. All the same to a tile.
      thumb = null;
    }
    if (!thumb) {
      failures.add(key);
      return null;
    }
    try {
      await putCover({
        sourceId: source.id,
        path: origin.path,
        thumb,
        mtime: origin.mtime,
      });
    } catch {
      // Out of quota, or private browsing. The cover still shows this
      // visit; it just gets built again next time.
    }
    return thumb;
  });
}

/**
 * The cover's bytes, whole, ready to decode.
 *
 * The archive case is the reason the whole pipeline reads through
 * `ByteSource`: a cover comes out of a 400 MB CBZ as the end of the
 * file, the central directory, and one entry — a few hundred kilobytes,
 * not the archive.
 */
async function readOrigin(
  source: LibrarySource,
  origin: CoverOrigin
): Promise<Blob | null> {
  if (origin.kind === "image") {
    return whole(await source.openFile(origin.path));
  }
  if (origin.chapter.kind === "archive") {
    return firstArchiveImage(await source.openFile(origin.path));
  }
  // `listPages` is defined to answer in reading order, so the first
  // entry is page one and no sorting is repeated here.
  const pages = await source.listPages(origin.chapter);
  return pages.length > 0 ? whole(pages[0].source) : null;
}

async function whole(bytes: ByteSource): Promise<Blob> {
  return new Blob([await bytes.bytes()]);
}

async function firstArchiveImage(archive: ByteSource): Promise<Blob | null> {
  const images = (await readZipDirectory(archive))
    .filter((entry) => isImageName(entry.name))
    .filter((entry) => !isJunk(entry.name, entry.uncompressedSize))
    .sort((a, b) => naturalCompare(a.name, b.name));
  if (images.length === 0) return null;
  return new Blob([await readZipEntry(archive, images[0])]);
}

/**
 * Down to tile size, as WebP.
 *
 * A cover page is often three thousand pixels tall, and keeping two
 * hundred of those would be a library that fills its own quota. Scaled
 * only down: a small cover blown up to 320 would be bigger than the
 * file it came from and no better to look at.
 */
async function thumbnail(image: Blob): Promise<Blob | null> {
  const bitmap = await createImageBitmap(image);
  try {
    const scale = Math.min(1, TARGET_WIDTH / bitmap.width);
    return await encode(
      bitmap,
      Math.max(1, Math.round(bitmap.width * scale)),
      Math.max(1, Math.round(bitmap.height * scale))
    );
  } finally {
    bitmap.close();
  }
}

/**
 * `OffscreenCanvas` keeps the decode off the layout path, but Safari
 * only grew `convertToBlob` in 17 — hence the DOM canvas behind it,
 * which every browser that can run this app has.
 */
async function encode(
  bitmap: ImageBitmap,
  width: number,
  height: number
): Promise<Blob | null> {
  if (typeof OffscreenCanvas === "function") {
    const canvas = new OffscreenCanvas(width, height);
    const context = canvas.getContext("2d");
    if (context && typeof canvas.convertToBlob === "function") {
      context.drawImage(bitmap, 0, 0, width, height);
      return canvas.convertToBlob({ type: "image/webp", quality: QUALITY });
    }
  }
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) return null;
  context.drawImage(bitmap, 0, 0, width, height);
  return new Promise((resolve) =>
    canvas.toBlob(resolve, "image/webp", QUALITY)
  );
}

let active = 0;
const waiting: (() => void)[] = [];

async function gate<T>(work: () => Promise<T>): Promise<T> {
  if (active >= CONCURRENCY) {
    await new Promise<void>((resolve) => waiting.push(resolve));
  }
  active += 1;
  try {
    return await work();
  } finally {
    active -= 1;
    waiting.shift()?.();
  }
}
