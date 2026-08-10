import { useCallback, useEffect, useState } from "react";

import { getJob } from "@/lib/api";

/**
 * Client-side "recently viewed" store, backed by localStorage.
 *
 * The API deliberately has no library/history endpoint (§1 non-goals
 * of the architecture doc), so "recent" is scoped to this browser.
 * Cross-tab sync is handled via the `storage` event so both the home
 * page and the reader stay in sync without polling.
 */

export interface RecentChapter {
  job_id: string;
  series: string;
  chapter: string;
  title: string | null;
  viewed_at: number; // epoch millis
}

const STORAGE_KEY = "svr:recent-chapters";
const MAX_ENTRIES = 40;

function read(): RecentChapter[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as RecentChapter[]) : [];
  } catch {
    return [];
  }
}

function write(list: RecentChapter[]): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(list));
  } catch {
    /* quota exceeded / private mode — silently drop */
  }
}

export function useRecentChapters() {
  const [recent, setRecent] = useState<RecentChapter[]>(() => read());

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === STORAGE_KEY) setRecent(read());
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const add = useCallback((entry: Omit<RecentChapter, "viewed_at">) => {
    setRecent((current) => {
      const deduped = current.filter((r) => r.job_id !== entry.job_id);
      const next = [
        { ...entry, viewed_at: Date.now() },
        ...deduped,
      ].slice(0, MAX_ENTRIES);
      write(next);
      return next;
    });
  }, []);

  const clear = useCallback(() => {
    write([]);
    setRecent([]);
  }, []);

  return { recent, add, clear };
}

/**
 * Record a view by fetching /jobs/{id} for the chapter metadata.
 * No-op if the job is missing (stale bookmark) or hasn't recorded
 * chapter meta yet.
 */
export async function recordChapterView(
  jobId: string,
  add: (entry: Omit<RecentChapter, "viewed_at">) => void
): Promise<void> {
  try {
    const status = await getJob(jobId);
    if (!status.chapter) return;
    add({
      job_id: jobId,
      series: status.chapter.series,
      chapter: status.chapter.chapter,
      title: status.chapter.title ?? null,
    });
  } catch {
    /* stale jobId or transient network issue — no history entry */
  }
}

/**
 * Per-chapter reader progress written by the vanilla reader on every
 * state change (see apps/web/public/reader/reader.js). Same-origin
 * localStorage means iframe writes reach us via the `storage` event.
 */

export interface ReaderProgress {
  page_idx: number;
  total_pages: number;
  updated_at: number;
}

export function progressStorageKey(jobId: string): string {
  return `svr:reader-progress:/chapters/${jobId}/manifest`;
}

function readProgress(jobId: string): ReaderProgress | null {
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

export function useReaderProgress(jobId: string): ReaderProgress | null {
  const [progress, setProgress] = useState<ReaderProgress | null>(() =>
    readProgress(jobId)
  );

  useEffect(() => {
    setProgress(readProgress(jobId));
    const key = progressStorageKey(jobId);
    const onStorage = (e: StorageEvent) => {
      if (e.key === key) setProgress(readProgress(jobId));
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [jobId]);

  return progress;
}
