/**
 * What the library knows about *reading*, as opposed to what is on the
 * shelf.
 *
 * Two records answer that, and neither is the catalogue. The reader
 * writes where it got to into localStorage under the job's manifest URL,
 * and this browser's chapter store holds the page images the reader
 * draws — the server has neither. The catalogue only remembers which job
 * a chapter's bytes were panelled under, which is the key that joins the
 * three.
 *
 * Everything here is pure: rows in, an answer out. The screens read the
 * two stores and hand the results in, so the rules that decide what
 * "continue" means and when a chapter can be reopened without unpacking
 * it again can be checked without a browser.
 */

import { isOpenable } from "@/lib/api";
import type { ChapterRow } from "@/lib/library/db";
import type { JobStatus } from "@/types/api";

/** How far into a chapter the reader got, in the terms a row shows. */
export interface ChapterProgress {
  /** 1-based, for printing: "p. 12 / 40". */
  page: number;
  total: number;
  percent: number;
  finished: boolean;
  /** When the reader last wrote, so "most recent" can be ranked. */
  updatedAt: number;
}

/** Chapter progress by chapter path — a source's paths are unique. */
export type ProgressMap = Map<string, ChapterProgress>;

/**
 * The reader's raw record as a row's progress, or `null` if it says
 * nothing usable. A manifest that never loaded leaves a zero total
 * behind, which is not a chapter anyone has read a page of.
 */
export function chapterProgress(
  raw: { page_idx: number; total_pages: number; updated_at?: number } | null
): ChapterProgress | null {
  if (!raw || raw.total_pages <= 0) return null;
  const page = Math.min(raw.page_idx + 1, raw.total_pages);
  return {
    page,
    total: raw.total_pages,
    percent: Math.round((page / raw.total_pages) * 100),
    finished: page >= raw.total_pages,
    updatedAt: raw.updated_at ?? 0,
  };
}

/**
 * Whether a chapter can be opened on the job it was panelled under
 * last time, with no unpacking, hashing or uploading at all.
 *
 * Three things have to hold and they are asked in this order, because
 * each is more expensive than the last: the row has to remember a job,
 * this browser has to still hold that job's pages, and the API has to
 * still be able to answer for it. The middle one is the one that
 * actually bites — the chapter store keeps ten chapters and evicts the
 * oldest, so a job id can easily outlive the images it names, and
 * opening the reader on it would land straight in the missing-pages
 * notice. Falling through to a normal open costs almost nothing: the
 * pages hash to what the server already predicted, so nothing is
 * uploaded and the job is answered from the cache.
 */
export function canReopen(
  row: ChapterRow,
  hasPages: boolean,
  job: JobStatus | null
): boolean {
  return row.jobId !== null && hasPages && job !== null && isOpenable(job);
}

/**
 * How many chapters have not been opened. A chapter counts as read the
 * moment the reader wrote a position for it — where in it the reader
 * got to is the row's own business, not the shelf's.
 */
export function unreadCount(
  chapters: ChapterRow[],
  progress: ProgressMap
): number {
  let unread = 0;
  for (const row of chapters) {
    if (!row.jobId || !progress.has(row.path)) unread += 1;
  }
  return unread;
}

/**
 * The chapter "Continue" should open.
 *
 * Whatever was last being read and isn't finished, and failing that the
 * first chapter never opened — which is what continuing means once a
 * series has been read up to date. A series read to the end has neither
 * and offers nothing.
 */
export function continueTarget(
  chapters: ChapterRow[],
  progress: ProgressMap
): ChapterRow | null {
  let resume: ChapterRow | null = null;
  let resumeAt = -1;
  for (const row of chapters) {
    const seen = progress.get(row.path);
    if (!seen || seen.finished) continue;
    const at = Math.max(seen.updatedAt, row.lastReadAt ?? 0);
    if (at > resumeAt) {
      resume = row;
      resumeAt = at;
    }
  }
  if (resume) return resume;
  return chapters.find((row) => !row.jobId || !progress.has(row.path)) ?? null;
}
