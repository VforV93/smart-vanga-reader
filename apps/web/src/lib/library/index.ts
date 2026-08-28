/**
 * The library: shelves the user connected, and what is on them.
 *
 * Six pieces. `types` says what a source is, `local` is the only
 * provider so far, `db` is the catalogue a scan writes and the screens
 * read, `scan` is the walk that keeps the two in step, `covers` turns a
 * series into the one picture the grid shows for it, and `reading` joins
 * a catalogue row to where the reader got to. `komga` sits under all of
 * it as the rules for reading a folder someone laid out for another
 * comic server.
 */

import { localSource } from "@/lib/library/local";
import type { SourceRecord } from "@/lib/library/db";
import type { LibrarySource } from "@/lib/library/types";

export {
  applyCatalogWrite,
  deleteSource,
  getChapter,
  getCover,
  getSource,
  listAllChapters,
  listChapters,
  listSeries,
  listSources,
  putChapter,
  putCover,
  putSeries,
  putSource,
  type CatalogWrite,
  type ChapterRow,
  type CoverRow,
  type SeriesRow,
  type SourceRecord,
} from "@/lib/library/db";

export {
  coverFor,
  coverOrigin,
  type CoverOrigin,
} from "@/lib/library/covers";

export {
  compareChapters,
  findSeriesCover,
  isArchiveName,
  isImageName,
  isJunk,
  isSeriesCover,
  naturalCompare,
  parseSeriesJson,
  SERIES_JSON,
  seriesTitle,
  type SeriesMeta,
} from "@/lib/library/komga";

export {
  attachFiles,
  localConfig,
  localSource,
  pickDirectory,
  rebindPickedFiles,
  rootNameOf,
  sourceRecordForFiles,
  supportsDirectoryHandles,
  type LocalConfig,
  type LocalSource,
  type LocalTier,
} from "@/lib/library/local";

export { basename, joinPath, suffix } from "@/lib/library/paths";

export {
  canReopen,
  chapterProgress,
  continueTarget,
  unreadCount,
  type ChapterProgress,
  type ProgressMap,
} from "@/lib/library/reading";

export {
  reconcile,
  scanSource,
  type Catalog,
  type Reconciliation,
  type ScanSummary,
  type ScannedSeries,
} from "@/lib/library/scan";

export {
  SourceUnavailableError,
  type ChapterEntry,
  type LibrarySource,
  type PageEntry,
  type SeriesEntry,
  type SourceCapabilities,
  type SourceStatus,
} from "@/lib/library/types";

/**
 * A stored source row, back as something readable.
 *
 * For the read path, which has a chapter's `sourceId` and wants its
 * bytes and nothing else. Anything that offers to reconnect a folder
 * wants `localSource` instead — reconnecting is provider-shaped, and
 * this deliberately returns the narrow interface.
 */
export function sourceFrom(record: SourceRecord): LibrarySource {
  if (record.kind !== "local") {
    throw new Error(`${record.label} is a kind of source this build can't read.`);
  }
  return localSource(record);
}
