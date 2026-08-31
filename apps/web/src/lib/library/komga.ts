/**
 * The conventions a shelf on disk already follows.
 *
 * People who keep comics in folders mostly keep them the way Komga,
 * Kavita and Mylar expect, because that is what their existing server
 * reads. So this reader doesn't invent a layout: series are folders,
 * chapters are the archives and image folders inside them, the cover is
 * whichever file is called `cover`, and `series.json` is where the
 * metadata is if there is any. Following that means a shelf that works
 * elsewhere works here untouched, and nothing has to be reorganised to
 * try this out.
 *
 * All of it is guesswork over filenames, so all of it fails soft: an
 * unrecognised name is skipped, a malformed `series.json` is ignored,
 * and the scan carries on.
 */

import { naturalCompare } from "@/lib/chapter-source";
import { basename, suffix } from "@/lib/library/paths";

export { naturalCompare };

/** Kept in step with the API's `_ALLOWED_IMAGE_SUFFIXES`. */
const IMAGE_SUFFIXES = [".webp", ".jpg", ".jpeg", ".png"];

/** The two container names a comic shelf actually uses. */
const ARCHIVE_SUFFIXES = [".cbz", ".zip"];

const COVER_STEMS = ["cover", "folder", "poster", "default"];

export const SERIES_JSON = "series.json";

/**
 * Bookkeeping a scan must not mistake for content.
 *
 * The counterpart of `chapter-source`'s page filter, which asks a
 * narrower question — that one decides whether an entry is a *page*, so
 * it can require an image extension. A scan meets folders and archives
 * too, and only wants to know whether the thing is real.
 */
export function isJunk(path: string, size?: number): boolean {
  const name = basename(path);
  if (!name || name.startsWith(".")) return true;
  if (path === "__MACOSX" || path.startsWith("__MACOSX/")) return true;
  if (path.includes("/__MACOSX/")) return true;
  // Synology's per-folder thumbnail cache, and Windows'.
  if (name === "@eaDir" || name.toLowerCase() === "thumbs.db") return true;
  if (size === 0) return true;
  return false;
}

export function isImageName(path: string): boolean {
  return IMAGE_SUFFIXES.includes(suffix(path));
}

export function isArchiveName(path: string): boolean {
  return ARCHIVE_SUFFIXES.includes(suffix(path));
}

/** `cover.jpg`, `Folder.png`, `poster.webp` — the series' own picture. */
export function isSeriesCover(name: string): boolean {
  const file = basename(name);
  if (!isImageName(file)) return false;
  const stem = file.slice(0, file.length - suffix(file).length);
  return COVER_STEMS.includes(stem.toLowerCase());
}

/**
 * Pick the cover out of a series folder's own files. More than one
 * candidate is unusual; taking the first in reading order at least
 * makes the choice stable between scans.
 */
export function findSeriesCover(names: string[]): string | null {
  const covers = names.filter(isSeriesCover).sort(naturalCompare);
  return covers[0] ?? null;
}

/**
 * Reading order for the chapters of one series.
 *
 * By the number the scan parsed out of the name, so "2" comes before
 * "10" and "7.5" lands between its neighbours. A chapter whose name
 * carried no number at all — an extras folder, an artbook — sorts by
 * name instead, which at least keeps it in the same place every visit.
 */
export function compareChapters(
  a: { number: string; name: string },
  b: { number: string; name: string }
): number {
  const first = Number.parseFloat(a.number);
  const second = Number.parseFloat(b.number);
  if (!Number.isNaN(first) && !Number.isNaN(second) && first !== second) {
    return first - second;
  }
  return naturalCompare(a.name, b.name);
}

/** What a `series.json` is worth reading for. Every field optional. */
export interface SeriesMeta {
  name?: string;
  description?: string;
  publisher?: string;
  status?: string;
}

/**
 * What to call a series: what its sidecar says, else the folder name.
 * The folder is the identity either way — this is only the label, and
 * it is also what a chapter opened from the shelf is filed under.
 */
export function seriesTitle(series: {
  name: string;
  meta: SeriesMeta | null;
}): string {
  return series.meta?.name || series.name;
}

/**
 * Mylar writes `series.json` with everything under a `metadata` object;
 * some tools write the fields flat. Both are accepted, anything else
 * silently yields nothing — a shelf with a broken sidecar is still a
 * shelf, and the folder name is a perfectly good series name.
 */
export function parseSeriesJson(bytes: Uint8Array): SeriesMeta | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) return null;

  const outer = parsed as Record<string, unknown>;
  const inner = outer.metadata;
  const fields =
    typeof inner === "object" && inner !== null
      ? (inner as Record<string, unknown>)
      : outer;

  const meta: SeriesMeta = {};
  const text = (value: unknown): string | undefined => {
    if (typeof value !== "string") return undefined;
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : undefined;
  };
  meta.name = text(fields.name);
  meta.description = text(fields.description);
  meta.publisher = text(fields.publisher);
  meta.status = text(fields.status);

  const filled = Object.values(meta).some((value) => value !== undefined);
  return filled ? meta : null;
}
