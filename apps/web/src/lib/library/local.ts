/**
 * A folder on this machine, read two different ways.
 *
 * Chromium can hand out a `FileSystemDirectoryHandle`, which survives in
 * IndexedDB, so the library is still there tomorrow and only needs a
 * click to re-grant. Firefox and Safari can't: all they offer is a
 * directory `<input>`, which yields a `File[]` good for exactly this
 * session. Both are the same shelf and the same layout, so they are one
 * provider with two tiers rather than two providers — the difference
 * shows up as a capability and a status, not as a second code path for
 * everything above.
 *
 * What neither tier does is watch the folder. The catalogue is only as
 * fresh as the last scan, which is why `scan.ts` reconciles rather than
 * rebuilds.
 */

import { blobSource } from "@/lib/byte-source";
import type { SourceRecord } from "@/lib/library/db";
import {
  findSeriesCover,
  isArchiveName,
  isImageName,
  isJunk,
  naturalCompare,
} from "@/lib/library/komga";
import { joinPath, normaliseName, splitPath } from "@/lib/library/paths";
import {
  SourceUnavailableError,
  type ChapterEntry,
  type LibrarySource,
  type PageEntry,
  type SeriesEntry,
  type SourceCapabilities,
  type SourceStatus,
} from "@/lib/library/types";

/** How a local source reads its bytes, stored in the source's config. */
export type LocalTier = "fsa" | "files";

export interface LocalConfig {
  tier: LocalTier;
  /** The picked folder's own name, which is how a re-pick finds it. */
  rootName: string;
}

/**
 * A local source, plus the two things only the library screen calls:
 * asking whether the folder still reads, and asking for it back.
 * Deliberately off `LibrarySource` — a remote source reconnects by
 * signing in, which is nothing like this.
 */
export interface LocalSource extends LibrarySource {
  status(): Promise<SourceStatus>;
  /** Prompt for the folder again. Must be called from a user gesture. */
  reconnect(): Promise<SourceStatus>;
}

const FSA_CAPABILITIES: SourceCapabilities = {
  persistent: true,
  // The handle comes back after a reload but the permission does not:
  // an ordinary tab has to ask again, and asking needs a click.
  needsGesture: true,
  ranged: true,
};

const FILES_CAPABILITIES: SourceCapabilities = {
  persistent: false,
  needsGesture: true,
  ranged: true,
};

export function supportsDirectoryHandles(): boolean {
  return typeof window !== "undefined" && "showDirectoryPicker" in window;
}

export function localConfig(record: SourceRecord): LocalConfig {
  const config = record.config;
  const tier = config.tier === "fsa" ? "fsa" : "files";
  const rootName = typeof config.rootName === "string" ? config.rootName : record.label;
  return { tier, rootName };
}

/**
 * Ask for a folder. Resolves to `null` when the user dismisses the
 * picker, which is not an error worth showing anyone.
 */
export async function pickDirectory(): Promise<SourceRecord | null> {
  let handle: FileSystemDirectoryHandle;
  try {
    handle = await window.showDirectoryPicker({ id: "svr-library", mode: "read" });
  } catch {
    return null;
  }
  const name = normaliseName(handle.name);
  return {
    id: crypto.randomUUID(),
    kind: "local",
    label: name,
    config: { tier: "fsa", rootName: name } satisfies LocalConfig,
    handle,
    addedAt: Date.now(),
    lastScan: null,
  };
}

/**
 * The files a directory `<input>` produced, as a source.
 *
 * Every file carries the picked folder's name as the first segment of
 * its `webkitRelativePath`, so that name is both the label and the only
 * thing a later pick can be matched against.
 */
export function sourceRecordForFiles(files: File[]): SourceRecord | null {
  const rootName = rootNameOf(files);
  if (!rootName) return null;
  const record: SourceRecord = {
    id: crypto.randomUUID(),
    kind: "local",
    label: rootName,
    config: { tier: "files", rootName } satisfies LocalConfig,
    addedAt: Date.now(),
    lastScan: null,
  };
  attachFiles(record.id, files);
  return record;
}

export function rootNameOf(files: File[]): string | null {
  for (const file of files) {
    const first = splitPath(file.webkitRelativePath)[0];
    if (first) return normaliseName(first);
  }
  return null;
}

/**
 * Files picked this session, by source id.
 *
 * Module-level and not persisted, because that is exactly what these
 * are: a `File` can't outlive the page that was handed it. A source
 * whose files aren't here reports `disconnected` and the library screen
 * offers the folder picker again.
 */
const bound = new Map<string, File[]>();

export function attachFiles(sourceId: string, files: File[]): void {
  bound.set(sourceId, files);
}

/**
 * Re-attach a fresh pick to the source it is the same folder as.
 *
 * Matching on the root folder's name is the whole rule. Nothing better
 * is available — the browser gives no identity for a directory picked
 * this way — and the failure it risks is two shelves called `Comics`
 * being treated as one, which shows up as a scan that rewrites the
 * catalogue rather than as anything lost.
 */
export function rebindPickedFiles(
  records: SourceRecord[],
  files: File[]
): SourceRecord | null {
  const rootName = rootNameOf(files);
  if (!rootName) return null;
  const match = records.find(
    (record) =>
      record.kind === "local" &&
      localConfig(record).tier === "files" &&
      localConfig(record).rootName === rootName
  );
  if (!match) return null;
  attachFiles(match.id, files);
  return match;
}

export function localSource(record: SourceRecord): LocalSource {
  return localConfig(record).tier === "fsa"
    ? handleSource(record)
    : filesSource(record);
}

/* ------------------------------------------------------------------ */
/* The handle tier                                                     */
/* ------------------------------------------------------------------ */

function handleSource(record: SourceRecord): LocalSource {
  const root = record.handle;

  const ready = async (): Promise<FileSystemDirectoryHandle> => {
    if (!root) {
      throw new SourceUnavailableError(
        "disconnected",
        `${record.label} isn't connected any more. Pick the folder again.`
      );
    }
    if ((await root.queryPermission({ mode: "read" })) !== "granted") {
      throw new SourceUnavailableError(
        "needs-permission",
        `${record.label} needs permission before it can be read.`
      );
    }
    return root;
  };

  return {
    id: record.id,
    kind: "local",
    label: record.label,
    capabilities: FSA_CAPABILITIES,

    async status() {
      if (!root) return "disconnected";
      const state = await root.queryPermission({ mode: "read" });
      return state === "granted" ? "ready" : "needs-permission";
    },

    async reconnect() {
      if (!root) return "disconnected";
      const state = await root.requestPermission({ mode: "read" });
      return state === "granted" ? "ready" : "needs-permission";
    },

    async listSeries() {
      const dir = await ready();
      const series: SeriesEntry[] = [];
      for (const [name, handle] of await children(dir)) {
        const folder = asDirectory(handle);
        if (!folder || isJunk(name)) continue;
        const inside = await children(folder);
        const coverName = findSeriesCover(
          [...inside].filter(([, h]) => h.kind === "file").map(([n]) => n)
        );
        const cover = coverName ? asFile(inside.get(coverName)) : null;
        series.push({
          path: joinPath(name),
          name,
          coverPath: coverName ? joinPath(name, coverName) : null,
          // A directory has no modification time through this API, so
          // the cover stands in for one: it is the file whose change
          // means the shelf's own picture has to be re-thumbnailed.
          mtime: cover ? (await cover.getFile()).lastModified : 0,
        });
      }
      return series.sort((a, b) => naturalCompare(a.name, b.name));
    },

    async listChapters(series) {
      const dir = await directoryAt(await ready(), series.path);
      const chapters: ChapterEntry[] = [];
      for (const [name, handle] of await children(dir)) {
        if (isJunk(name)) continue;
        const file = asFile(handle);
        if (file) {
          if (!isArchiveName(name)) continue;
          const blob = await file.getFile();
          if (blob.size === 0) continue;
          chapters.push({
            path: joinPath(series.path, name),
            name,
            kind: "archive",
            size: blob.size,
            mtime: blob.lastModified,
          });
          continue;
        }
        const folder = asDirectory(handle);
        if (!folder) continue;
        const stats = await folderChapterStats(folder);
        if (!stats) continue;
        chapters.push({
          path: joinPath(series.path, name),
          name,
          kind: "folder",
          size: stats.size,
          mtime: stats.mtime,
        });
      }
      return chapters.sort((a, b) => naturalCompare(a.name, b.name));
    },

    async openFile(path) {
      const segments = splitPath(path);
      const name = segments.pop();
      if (!name) throw new Error("A file path can't be empty.");
      const dir = await directoryAt(await ready(), segments.join("/"));
      const handle = asFile((await children(dir)).get(name));
      if (!handle) throw new Error(`${path} is no longer in ${record.label}.`);
      return blobSource(await handle.getFile());
    },

    async listPages(chapter) {
      assertFolderChapter(chapter);
      const dir = await directoryAt(await ready(), chapter.path);
      const pages: PageEntry[] = [];
      for (const [name, handle] of await children(dir)) {
        const file = asFile(handle);
        if (!file || isJunk(name) || !isImageName(name)) continue;
        const blob = await file.getFile();
        if (blob.size === 0) continue;
        pages.push({ path: joinPath(chapter.path, name), source: blobSource(blob) });
      }
      return pages.sort((a, b) => naturalCompare(a.path, b.path));
    },
  };
}

/** NFC name to handle. Names are matched, never re-derived: macOS
 * stores them decomposed and `getFileHandle("Bokurano")` misses. */
async function children(
  dir: FileSystemDirectoryHandle
): Promise<Map<string, FileSystemHandle>> {
  const entries = new Map<string, FileSystemHandle>();
  for await (const handle of dir.values()) {
    entries.set(normaliseName(handle.name), handle);
  }
  return entries;
}

async function directoryAt(
  root: FileSystemDirectoryHandle,
  path: string
): Promise<FileSystemDirectoryHandle> {
  let dir = root;
  for (const segment of splitPath(path)) {
    const next = asDirectory((await children(dir)).get(segment));
    if (!next) throw new Error(`${path} is no longer where it was.`);
    dir = next;
  }
  return dir;
}

/**
 * A folder is a chapter when it has images directly in it. Nothing
 * deeper counts: a folder of folders is a series someone nested, and
 * guessing otherwise would flatten it into one enormous chapter.
 */
async function folderChapterStats(
  dir: FileSystemDirectoryHandle
): Promise<{ size: number; mtime: number } | null> {
  let size = 0;
  let mtime = 0;
  let pages = 0;
  for (const [name, handle] of await children(dir)) {
    const file = asFile(handle);
    if (!file || isJunk(name) || !isImageName(name)) continue;
    const blob = await file.getFile();
    if (blob.size === 0) continue;
    pages += 1;
    size += blob.size;
    mtime = Math.max(mtime, blob.lastModified);
  }
  return pages > 0 ? { size, mtime } : null;
}

/** `kind` is the only discriminator these handles carry. */
function asDirectory(
  handle: FileSystemHandle | undefined
): FileSystemDirectoryHandle | null {
  return handle?.kind === "directory" ? (handle as FileSystemDirectoryHandle) : null;
}

function asFile(handle: FileSystemHandle | undefined): FileSystemFileHandle | null {
  return handle?.kind === "file" ? (handle as FileSystemFileHandle) : null;
}

/* ------------------------------------------------------------------ */
/* The picked-files tier                                               */
/* ------------------------------------------------------------------ */

function filesSource(record: SourceRecord): LocalSource {
  const files = () => {
    const picked = bound.get(record.id);
    if (!picked) {
      throw new SourceUnavailableError(
        "disconnected",
        `${record.label} was only opened for that visit. Pick the folder again to read it.`
      );
    }
    return tree(picked);
  };

  return {
    id: record.id,
    kind: "local",
    label: record.label,
    capabilities: FILES_CAPABILITIES,

    async status() {
      return bound.has(record.id) ? "ready" : "disconnected";
    },

    async reconnect() {
      // Nothing to re-grant: only a fresh pick can attach files, and
      // that goes through `rebindPickedFiles`.
      return bound.has(record.id) ? "ready" : "disconnected";
    },

    async listSeries() {
      const paths = files();
      // The files directly inside each series folder, which is where a
      // cover would be. Gathered in one pass; a shelf is tens of
      // thousands of paths and this runs on every scan.
      const own = new Map<string, string[]>();
      for (const path of paths.keys()) {
        const segments = splitPath(path);
        // A file loose at the root belongs to no series and isn't one.
        if (segments.length < 2) continue;
        const direct = own.get(segments[0]) ?? [];
        if (segments.length === 2) direct.push(segments[1]);
        own.set(segments[0], direct);
      }

      return [...own]
        .map(([name, direct]) => {
          const coverName = findSeriesCover(direct);
          return {
            path: name,
            name,
            coverPath: coverName ? joinPath(name, coverName) : null,
            mtime: coverName
              ? (paths.get(joinPath(name, coverName))?.lastModified ?? 0)
              : 0,
          };
        })
        .sort((a, b) => naturalCompare(a.name, b.name));
    },

    async listChapters(series) {
      const paths = files();
      const chapters = new Map<string, ChapterEntry>();
      for (const [path, file] of paths) {
        const segments = splitPath(path);
        if (segments[0] !== series.path) continue;
        if (segments.length === 2 && isArchiveName(path)) {
          chapters.set(path, {
            path,
            name: segments[1],
            kind: "archive",
            size: file.size,
            mtime: file.lastModified,
          });
        } else if (segments.length === 3 && isImageName(path)) {
          // A folder chapter is summed over its pages: there is no
          // directory to ask for a size or a time.
          const folder = joinPath(segments[0], segments[1]);
          const seen = chapters.get(folder);
          chapters.set(folder, {
            path: folder,
            name: segments[1],
            kind: "folder",
            size: (seen?.size ?? 0) + file.size,
            mtime: Math.max(seen?.mtime ?? 0, file.lastModified),
          });
        }
      }
      return [...chapters.values()].sort((a, b) => naturalCompare(a.name, b.name));
    },

    async openFile(path) {
      const file = files().get(joinPath(...splitPath(path)));
      if (!file) throw new Error(`${path} is no longer in ${record.label}.`);
      return blobSource(file);
    },

    async listPages(chapter) {
      assertFolderChapter(chapter);
      const pages: PageEntry[] = [];
      for (const [path, file] of files()) {
        const segments = splitPath(path);
        if (segments.length !== 3) continue;
        if (joinPath(segments[0], segments[1]) !== chapter.path) continue;
        if (!isImageName(path)) continue;
        pages.push({ path, source: blobSource(file) });
      }
      return pages.sort((a, b) => naturalCompare(a.path, b.path));
    },
  };
}

/**
 * The picked files by root-relative path, junk dropped.
 *
 * `webkitRelativePath` starts at the folder the user chose, and that
 * first segment is the source itself rather than part of any key — the
 * same shelf picked twice must produce the same paths.
 */
function tree(files: File[]): Map<string, File> {
  const paths = new Map<string, File>();
  for (const file of files) {
    const segments = splitPath(file.webkitRelativePath || file.name).slice(1);
    const path = joinPath(...segments);
    // Every segment is checked, not just the filename: a `@eaDir`
    // thumbnail cache sits between the series and its pages.
    if (!path || segments.some((segment) => isJunk(segment))) continue;
    if (isJunk(path, file.size)) continue;
    paths.set(path, file);
  }
  return paths;
}

function assertFolderChapter(chapter: ChapterEntry): void {
  if (chapter.kind !== "folder") {
    throw new Error(
      `${chapter.name} is an archive: open its bytes with openFile instead.`
    );
  }
}
