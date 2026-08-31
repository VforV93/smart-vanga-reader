/**
 * What a library source is, from the catalogue's point of view.
 *
 * A source is somewhere a shelf of comics lives: a folder on this
 * machine, later a folder in someone's Drive. The catalogue never wants
 * to know which — it wants a list of series, a list of chapters under
 * one of them, and bytes for a path. Everything a provider does that
 * doesn't fit those four questions (asking for a permission back,
 * re-attaching a folder the user re-picked) stays on the provider's own
 * type, because only the screen that offers that affordance calls it.
 *
 * Paths are the identity here. Always relative to the source root,
 * "/"-joined, and NFC-normalised — macOS hands out decomposed names and
 * Drive hands out composed ones, and the same shelf synced through both
 * has to produce the same keys.
 */

import type { ByteSource } from "@/lib/byte-source";

/**
 * What a source can and can't do, so the UI can say so up front rather
 * than finding out at the point of failure.
 *
 * `persistent` — survives a reload, so the library is still there
 * tomorrow. `needsGesture` — reconnecting takes a click, it can't be
 * done on page load. `ranged` — can answer a byte range, which is what
 * lets a CBZ be opened without downloading it whole.
 */
export interface SourceCapabilities {
  persistent: boolean;
  needsGesture: boolean;
  ranged: boolean;
}

export interface SeriesEntry {
  /** Relative to the source root: the series folder. */
  path: string;
  name: string;
  /** A `cover.jpg`-style file beside the chapters, if the shelf has one. */
  coverPath: string | null;
  mtime: number;
}

export interface ChapterEntry {
  path: string;
  name: string;
  kind: "archive" | "folder";
  size: number;
  mtime: number;
}

/** One page of a folder chapter, in the shape the extractor takes. */
export interface PageEntry {
  path: string;
  source: ByteSource;
}

export interface LibrarySource {
  readonly id: string;
  readonly kind: "local" | "gdrive";
  readonly label: string;
  readonly capabilities: SourceCapabilities;
  listSeries(): Promise<SeriesEntry[]>;
  listChapters(series: SeriesEntry): Promise<ChapterEntry[]>;
  openFile(path: string): Promise<ByteSource>;
  listPages(chapter: ChapterEntry): Promise<PageEntry[]>;
}

/**
 * Whether a source can be read right now.
 *
 * `needs-permission` and `disconnected` differ in what fixes them: the
 * first wants a click on a folder we still hold a handle to, the second
 * wants the folder picked again from scratch.
 */
export type SourceStatus = "ready" | "needs-permission" | "disconnected";

/**
 * A source together with the two questions only the screens that manage
 * shelves ask: whether it reads right now, and can it please read again.
 *
 * Off `LibrarySource` on purpose. What these *do* is provider-shaped and
 * nothing alike — a folder re-grants a directory permission, a Drive
 * asks Google for a new token — so the read path takes the narrow
 * interface above and cannot reach either. What they share is only their
 * shape, which is enough for one Reconnect button to serve both.
 */
export interface ConnectedSource extends LibrarySource {
  status(): Promise<SourceStatus>;
  /** Ask for the source back. Must be called from a user gesture. */
  reconnect(): Promise<SourceStatus>;
}

/** Reading was attempted on a source that isn't `ready`. */
export class SourceUnavailableError extends Error {
  constructor(
    readonly status: Exclude<SourceStatus, "ready">,
    message: string
  ) {
    super(message);
    this.name = "SourceUnavailableError";
  }
}
