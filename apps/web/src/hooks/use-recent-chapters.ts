import { useCallback, useEffect, useState } from "react";

import { getJob } from "@/lib/api";
import {
  progressStorageKey,
  readReaderProgress,
  type ReaderProgress,
} from "@/lib/reader-progress";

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
 * The position the reader last reported for one chapter. Same-origin
 * localStorage means the iframe's writes reach us via the `storage`
 * event; the key and the shape live in `lib/reader-progress.ts`.
 */
export function useReaderProgress(jobId: string): ReaderProgress | null {
  const [progress, setProgress] = useState<ReaderProgress | null>(() =>
    readReaderProgress(jobId)
  );

  useEffect(() => {
    setProgress(readReaderProgress(jobId));
    const key = progressStorageKey(jobId);
    const onStorage = (e: StorageEvent) => {
      if (e.key === key) setProgress(readReaderProgress(jobId));
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [jobId]);

  return progress;
}
