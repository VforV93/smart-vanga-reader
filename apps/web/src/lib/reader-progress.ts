/**
 * Where the reader got to, as the reader itself records it.
 *
 * The vanilla reader writes its position to localStorage on every state
 * change (see `apps/web/public/reader/reader.js`), keyed by the manifest
 * URL it was opened on. That key is the contract between the two halves
 * of this app and nothing else may change its shape.
 *
 * Reading it is a plain function rather than a hook because the library
 * screens want it for a whole shelf at once, before any of it is
 * rendered. `useReaderProgress` is the subscribing version, for the one
 * chapter the reader page has open.
 */

export interface ReaderProgress {
  page_idx: number;
  total_pages: number;
  updated_at: number;
}

/** Every progress key starts with this, which is how a `storage` event
 * is recognised without knowing which chapter it was for. */
export const PROGRESS_PREFIX = "svr:reader-progress:";

export function progressStorageKey(jobId: string): string {
  return `${PROGRESS_PREFIX}/chapters/${jobId}/manifest`;
}

/** `null` for a chapter this browser has never opened. */
export function readReaderProgress(jobId: string): ReaderProgress | null {
  try {
    const raw = localStorage.getItem(progressStorageKey(jobId));
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (
      typeof data?.page_idx !== "number" ||
      typeof data?.total_pages !== "number"
    ) return null;
    return {
      page_idx: data.page_idx,
      total_pages: data.total_pages,
      updated_at: typeof data.updated_at === "number" ? data.updated_at : 0,
    };
  } catch {
    return null;
  }
}
