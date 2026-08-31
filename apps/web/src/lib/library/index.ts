/**
 * The library: shelves the user connected, and what is on them.
 *
 * `types` says what a source is, `local` and `gdrive` are the two
 * providers that answer it, `db` is the catalogue a scan writes and the
 * screens read, `scan` is the walk that keeps the two in step, `covers`
 * turns a series into the one picture the grid shows for it, and
 * `reading` joins a catalogue row to where the reader got to. `komga`
 * sits under all of it as the rules for reading a folder someone laid
 * out for another comic server.
 */

import { gdriveSource } from "@/lib/library/gdrive";
import { localSource } from "@/lib/library/local";
import type { SourceRecord } from "@/lib/library/db";
import type { ConnectedSource, LibrarySource } from "@/lib/library/types";

export {
  applyCatalogWrite,
  deleteSource,
  findChapterByJob,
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
  connectDriveFolder,
  gdriveConfig,
  gdriveSource,
  type GDriveConfig,
} from "@/lib/library/gdrive";

export {
  DRIVE_NOT_CONFIGURED,
  FOLDER_ACQUISITION,
  isDriveConfigured,
  parseDriveFolderLink,
  pickDriveFolder,
  watchDriveAuth,
} from "@/lib/library/gdrive-auth";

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
  type ConnectedSource,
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
 * bytes and nothing else — so it deliberately hands back the narrow
 * interface, with no way to reach a permission prompt or a sign-in from
 * a screen that is only trying to open a chapter.
 */
export function sourceFrom(record: SourceRecord): LibrarySource {
  return connectedSource(record);
}

/**
 * The same source, for the screens that manage shelves rather than read
 * them: the folder panel, the shelf header, the series page's Reconnect.
 * They ask the same two questions of both providers and get provider-
 * shaped answers — a directory permission for a folder, a Google token
 * for a Drive.
 */
export function connectedSource(record: SourceRecord): ConnectedSource {
  return record.kind === "gdrive" ? gdriveSource(record) : localSource(record);
}
