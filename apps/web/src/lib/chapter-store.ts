/**
 * Where an opened chapter's pages live: this browser, and nowhere else.
 *
 * The server sees a page's bytes only while it is being panelled, and
 * for a page some other chapter already had panelled it never sees them
 * at all. So the images the reader draws have to come from here, and a
 * chapter that has been evicted (or opened in a different browser) can
 * be recognised and explained rather than showing broken pages.
 *
 * Keyed by the job id the API answered with, which is the same id the
 * `/read/:jobId` route carries, so returning to a chapter needs nothing
 * but the URL.
 */

import type { LocalChapter } from "@/lib/chapter-source";
import type { ChapterMeta } from "@/types/api";

const DB_NAME = "svr:chapters";
const DB_VERSION = 1;
const CHAPTERS = "chapters";
const PAGES = "pages";

/** How many chapters stay openable before the oldest is dropped. */
const KEEP_CHAPTERS = 10;

export interface StoredChapter {
  job_id: string;
  meta: ChapterMeta;
  /** Page names in reading order — the manifest's `image` fields. */
  names: string[];
  /** Read by scrolling. Absent on chapters stored before webtoons were told apart. */
  webtoon?: boolean;
  opened_at: number;
}

let handle: Promise<IDBDatabase> | null = null;

function open(): Promise<IDBDatabase> {
  handle ??= new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      db.createObjectStore(CHAPTERS, { keyPath: "job_id" });
      // Out-of-line keys of the form `${job_id}/${name}`, so every page
      // of one chapter is a contiguous key range — which is all a
      // delete or a bulk read needs, without a second index.
      db.createObjectStore(PAGES);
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

function pageRange(jobId: string): IDBKeyRange {
  return IDBKeyRange.bound(`${jobId}/`, `${jobId}/\uffff`);
}

/**
 * Keep this chapter's pages for next time.
 *
 * Failure is survivable: the chapter is already submitted and readable
 * in this tab. What is lost is the ability to reopen it later, so the
 * caller is told rather than the error being swallowed.
 */
export async function saveChapter(
  jobId: string,
  { meta, pages, webtoon }: LocalChapter
): Promise<void> {
  const db = await open();
  const tx = db.transaction([CHAPTERS, PAGES], "readwrite");
  tx.objectStore(CHAPTERS).put({
    job_id: jobId,
    meta,
    names: pages.map((p) => p.name),
    webtoon,
    opened_at: Date.now(),
  } satisfies StoredChapter);
  const store = tx.objectStore(PAGES);
  for (const page of pages) store.put(page.blob, `${jobId}/${page.name}`);
  await done(tx);
  await evictOldest();
}

/** A chapter as this browser holds it: its images by name, and how it is read. */
export interface HeldChapter {
  pages: Map<string, Blob>;
  webtoon: boolean;
}

/**
 * Every page of a chapter, by name, or `null` if this browser doesn't
 * hold it — never opened here, or evicted since.
 */
export async function loadChapterPages(
  jobId: string
): Promise<HeldChapter | null> {
  const db = await open();
  const tx = db.transaction([CHAPTERS, PAGES], "readonly");
  const record = await result<StoredChapter | undefined>(
    tx.objectStore(CHAPTERS).get(jobId)
  );
  if (!record) return null;
  const store = tx.objectStore(PAGES);
  const blobs = await Promise.all(
    record.names.map((name) => result<Blob | undefined>(store.get(`${jobId}/${name}`)))
  );
  const pages = new Map<string, Blob>();
  record.names.forEach((name, i) => {
    const blob = blobs[i];
    if (blob) pages.set(name, blob);
  });
  return pages.size > 0 ? { pages, webtoon: record.webtoon === true } : null;
}

/**
 * Whether this browser still holds a chapter's pages, without reading
 * any of them.
 *
 * The library asks before reusing a job id it stored earlier: the
 * server has none of these bytes, so a chapter whose pages were evicted
 * has to be extracted again rather than opened onto the reader's
 * missing-pages notice.
 */
export async function hasChapterPages(jobId: string): Promise<boolean> {
  const db = await open();
  const tx = db.transaction(PAGES, "readonly");
  return (await result<number>(tx.objectStore(PAGES).count(pageRange(jobId)))) > 0;
}

/** Mark a chapter as just used, so eviction reaches for something else. */
export async function touchChapter(jobId: string): Promise<void> {
  const db = await open();
  const tx = db.transaction(CHAPTERS, "readwrite");
  const store = tx.objectStore(CHAPTERS);
  const record = await result<StoredChapter | undefined>(store.get(jobId));
  if (record) store.put({ ...record, opened_at: Date.now() });
  await done(tx);
}

/**
 * Drop the least recently opened chapters past the cap.
 *
 * A chapter is tens to hundreds of megabytes, so without this the first
 * quota error would arrive silently, mid-upload, on whichever chapter
 * happened to be next.
 */
async function evictOldest(): Promise<void> {
  const db = await open();
  const tx = db.transaction([CHAPTERS, PAGES], "readwrite");
  const chapters = await result<StoredChapter[]>(tx.objectStore(CHAPTERS).getAll());
  const stale = chapters
    .sort((a, b) => b.opened_at - a.opened_at)
    .slice(KEEP_CHAPTERS);
  for (const chapter of stale) {
    tx.objectStore(CHAPTERS).delete(chapter.job_id);
    tx.objectStore(PAGES).delete(pageRange(chapter.job_id));
  }
  await done(tx);
}
