/**
 * Turning something the user picked into a chapter this app can submit.
 *
 * A chapter arrives either as a CBZ or as a folder of images, and both
 * end up in the same shape: pages in reading order, each with the
 * SHA-256 of its bytes and the size it decodes to. The hash is the
 * page's identity everywhere downstream (§4.9) and the dimensions are
 * asked of the client because it has already decoded the image and the
 * API never will.
 *
 * Page names are generated here rather than taken from the archive.
 * The server requires plain basenames that are unique by stem, and
 * archive paths are neither — `ch1/001.jpg` has a separator in it and
 * `001.jpg` next to `001.png` collide. A zero-padded index sidesteps
 * both, and since the manifest names pages by what was submitted, the
 * reader looks them up by the same index.
 *
 * A webtoon is the exception to "the pages are what was opened": its images are
 * joined and cut again where nothing is drawn (`webtoon-cut.ts`), and those
 * pieces are the pages from then on, for the server and the reader alike.
 */

import type { ByteSource, Bytes } from "@/lib/byte-source";
import {
  chapterMeta,
  parseComicInfo,
  type ChapterHint,
} from "@/lib/chapter-meta";
import { isWebtoon, readEdges, type Edges } from "@/lib/webtoon";
import { cutAtGaps } from "@/lib/webtoon-cut";
import { readZipDirectory, readZipEntry, ZipError } from "@/lib/zip";
import type { ChapterMeta } from "@/types/api";

/** The image types the API will serve back. Kept in step with `_ALLOWED_IMAGE_SUFFIXES`. */
const IMAGE_SUFFIXES = [".webp", ".jpg", ".jpeg", ".png"];

const COMIC_INFO = "comicinfo.xml";

/** How many pages are hashed and decoded at once. */
const EXTRACT_CONCURRENCY = 4;

export interface LocalPage {
  /** The name this page is submitted and served under: `0001.jpg`. */
  name: string;
  hash: string;
  width: number;
  height: number;
  blob: Blob;
}

export interface LocalChapter {
  meta: ChapterMeta;
  pages: LocalPage[];
  /** One long drawing, read by scrolling. */
  webtoon: boolean;
}

/** Progress while a chapter is being unpacked, for the open card. */
export interface ExtractProgress {
  done: number;
  total: number;
}

/** A file the user opened that this app can't read. */
export class OpenError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "OpenError";
  }
}

/**
 * One page's bytes, before we know anything about them. Read lazily so
 * a 400-page archive is never held in memory whole.
 */
interface SourceEntry {
  /** Path as the source named it, used for ordering and nothing else. */
  path: string;
  read: () => Promise<Bytes>;
}

export function isArchive(file: File): boolean {
  return /\.(cbz|zip)$/i.test(file.name);
}

/**
 * A file from a folder, with the path it had inside it.
 *
 * The path is carried alongside rather than read off the file because
 * `webkitRelativePath` is only populated by the directory input; a
 * folder that arrives by drag-and-drop is walked entry by entry and its
 * paths are built as we go.
 */
export interface FolderFile {
  source: ByteSource;
  path: string;
}

/**
 * `name` is what to call the chapter: a source has bytes, not a name.
 * `hint` is what the caller already knew about it, which only a chapter
 * opened from a library has — `null` everywhere else.
 */
export async function readArchive(
  source: ByteSource,
  name: string,
  hint: ChapterHint | null,
  onProgress: (p: ExtractProgress) => void
): Promise<LocalChapter> {
  let entries;
  try {
    entries = await readZipDirectory(source);
  } catch (err) {
    throw new OpenError(
      err instanceof ZipError
        ? err.message
        : `${name} couldn't be opened as an archive.`
    );
  }

  const info = entries.find(
    (e) => e.name.toLowerCase().replace(/^.*\//, "") === COMIC_INFO
  );
  const images = entries
    .filter((e) => isPage(e.name) && e.uncompressedSize > 0)
    .sort((a, b) => naturalCompare(a.name, b.name));
  if (images.length === 0) {
    throw new OpenError(`${name} has no images in it.`);
  }

  let meta = chapterMeta(name, hint);
  if (info) {
    try {
      const xml = new TextDecoder().decode(await readZipEntry(source, info));
      meta = parseComicInfo(xml, meta) ?? meta;
    } catch {
      // A ComicInfo we can't read is not a reason to refuse the
      // chapter; the filename parse behind it still stands.
    }
  }

  const extracted = await extract(
    images.map((entry) => ({
      path: entry.name,
      read: () => readZipEntry(source, entry),
    })),
    onProgress
  );
  return { meta, ...extracted };
}

/**
 * Loose images. `label` is what the folder was called, which is the
 * only thing there is to name the chapter after; a handful of images
 * dropped without a folder around them has none.
 */
export async function readFolder(
  label: string | null,
  files: FolderFile[],
  hint: ChapterHint | null,
  onProgress: (p: ExtractProgress) => void
): Promise<LocalChapter> {
  const images = files
    .filter((f) => isPage(f.path) && f.source.size > 0)
    .sort((a, b) => naturalCompare(a.path, b.path));
  if (images.length === 0) {
    throw new OpenError("There are no images in what you opened.");
  }

  const name = label ?? "Untitled chapter";
  const info = files.find((f) => basename(f.path).toLowerCase() === COMIC_INFO);
  let meta = chapterMeta(name, hint);
  if (info) {
    try {
      const xml = new TextDecoder().decode(await info.source.bytes());
      meta = parseComicInfo(xml, meta) ?? meta;
    } catch {
      /* see readArchive */
    }
  }

  const extracted = await extract(
    images.map(({ source, path }) => ({
      path,
      read: () => source.bytes(),
    })),
    onProgress
  );
  return { meta, ...extracted };
}

/**
 * Hash and measure every entry, in order, a few at a time.
 *
 * Each page is read, hashed, decoded for its size and then kept only as
 * a Blob — the browser can spill those to disk, so peak memory is set
 * by the concurrency rather than by the length of the chapter.
 */
async function extract(
  entries: SourceEntry[],
  onProgress: (p: ExtractProgress) => void
): Promise<{ pages: LocalPage[]; webtoon: boolean }> {
  const pages = new Array<LocalPage>(entries.length);
  const edges = new Array<Edges>(entries.length);
  let next = 0;
  let done = 0;
  onProgress({ done: 0, total: entries.length });

  const worker = async () => {
    for (let i = next++; i < entries.length; i = next++) {
      const entry = entries[i];
      const bytes = await entry.read();
      const blob = new Blob([bytes]);
      const [hash, edge] = await Promise.all([
        sha256(bytes),
        measure(blob, entry.path),
      ]);
      edges[i] = edge;
      pages[i] = {
        name: pageName(i, suffix(entry.path)),
        hash,
        width: edge.width,
        height: edge.height,
        blob,
      };
      onProgress({ done: ++done, total: entries.length });
    }
  };

  await Promise.all(
    Array.from({ length: Math.min(EXTRACT_CONCURRENCY, entries.length) }, worker)
  );
  if (!isWebtoon(edges)) return { pages, webtoon: false };

  const pieces = await cutAtGaps(pages, onProgress);
  return {
    webtoon: true,
    pages: await Promise.all(
      pieces.map(async (piece, i) => ({
        ...piece,
        name: pageName(i, ".jpg"),
        hash: await sha256(new Uint8Array(await piece.blob.arrayBuffer())),
      }))
    ),
  };
}

function pageName(index: number, suffix: string): string {
  return `${String(index + 1).padStart(4, "0")}${suffix}`;
}

async function sha256(bytes: Bytes): Promise<string> {
  if (!crypto.subtle) {
    // Only reachable over plain HTTP to something that isn't localhost,
    // where Web Crypto is withheld. Worth naming: the page otherwise
    // fails with a bare "cannot read property digest of undefined".
    throw new OpenError(
      "Opening a file needs a secure connection (https, or localhost)."
    );
  }
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (b) =>
    b.toString(16).padStart(2, "0")
  ).join("");
}

/**
 * Decoded size, which the wire wants and the reader lays pages out with, and the
 * first and last rows, which tell a webtoon from pages.
 */
async function measure(blob: Blob, path: string): Promise<Edges> {
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(blob);
  } catch {
    throw new OpenError(`${basename(path)} isn't an image this browser can read.`);
  }
  const edges = readEdges(bitmap);
  bitmap.close();
  return edges;
}

/**
 * The junk every archive and every macOS folder carries: resource
 * forks, dotfiles, thumbnail databases, and directory entries.
 */
function isPage(path: string): boolean {
  const name = basename(path);
  if (!name || name.startsWith(".")) return false;
  if (path.startsWith("__MACOSX/") || path.includes("/__MACOSX/")) return false;
  if (name.toLowerCase() === "thumbs.db") return false;
  return IMAGE_SUFFIXES.includes(suffix(name).toLowerCase());
}

function basename(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

function suffix(path: string): string {
  const name = basename(path);
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot) : "";
}

/** "9.jpg" before "10.jpg" — the order a human reads them in. */
export function naturalCompare(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" });
}
