import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, getJob, submitChapter, uploadPage } from "@/lib/api";
import { blobSource } from "@/lib/byte-source";
import { hasChapterPages, saveChapter } from "@/lib/chapter-store";
import {
  OpenError,
  readArchive,
  readFolder,
  type ExtractProgress,
  type FolderFile,
  type LocalChapter,
  type LocalPage,
} from "@/lib/chapter-source";
import { chapterMeta, describeChapter, type ChapterHint } from "@/lib/chapter-meta";
import {
  basename,
  canReopen,
  putChapter,
  SourceUnavailableError,
  type ChapterRow,
  type LibrarySource,
} from "@/lib/library";
import { track } from "@/lib/analytics";

/**
 * Opening a chapter, start to finish.
 *
 * Four things happen in order and each can take long enough to need
 * saying out loud: the archive is unpacked and every page hashed, the
 * page list is negotiated with the API, the pages it asked for are
 * sent, and then the job takes over. The last phase hands off to
 * `JobStatusCard`, which has always rendered the job's own SSE stream
 * and is unchanged by any of this.
 *
 * Two ways in, one machine. A file the user picked and a chapter clicked
 * on a library shelf differ only in where the bytes come from and in how
 * much is known about the chapter before it is opened; from the hashing
 * on they are the same four phases. The library way has one shortcut in
 * front of it — a chapter this browser has already read can skip
 * straight to the reader — and one thing after it, writing the job id
 * back onto the catalogue row so the shortcut exists next time.
 *
 * A local discriminated union rather than a store: this is one screen's
 * worth of state and it dies with the screen.
 */

/** How many pages are in flight at once. */
const UPLOAD_CONCURRENCY = 4;

export type OpenPhase =
  | { kind: "idle" }
  | { kind: "unpacking"; label: string; done: number; total: number }
  | { kind: "submitting"; label: string }
  | { kind: "sending"; jobId: string; label: string; done: number; total: number }
  | { kind: "waiting"; jobId: string; label: string }
  /** Panelled already: nothing to do but go to the reader. */
  | { kind: "opening"; jobId: string; label: string }
  | { kind: "error"; message: string; needs: "reconnect" | null };

/** What the user picked: one archive, or the images of one folder. */
export type ChapterSource =
  | { kind: "archive"; file: File }
  | { kind: "folder"; label: string | null; files: FolderFile[] };

export interface OpenMachine {
  phase: OpenPhase;
  /** True while an open is in flight, so a screen can bar a second one. */
  busy: boolean;
  open: (source: ChapterSource) => Promise<void>;
  openLibraryChapter: (
    source: LibrarySource,
    seriesName: string,
    chapter: ChapterRow
  ) => Promise<void>;
  reset: () => void;
}

export function useOpenChapter(): OpenMachine {
  const [phase, setPhase] = useState<OpenPhase>({ kind: "idle" });

  // An open can outlive the page: the user hits Home mid-upload, or
  // closes the card. Nothing should be reported after that.
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const show = useCallback((next: OpenPhase) => {
    if (live.current) setPhase(next);
  }, []);

  const reset = useCallback(() => show({ kind: "idle" }), [show]);

  /**
   * The shared half: hash, negotiate, send, wait.
   *
   * `read` is where the bytes come from and is the only thing the two
   * entry points disagree about. `onSubmitted` runs the moment the job
   * has a name, before a single page is uploaded — the library uses it
   * to remember the job id, which is what makes an upload interrupted
   * halfway resumable rather than repeated.
   */
  const run = useCallback(
    async (
      label: string,
      origin: string,
      read: (onProgress: (p: ExtractProgress) => void) => Promise<LocalChapter>,
      onSubmitted?: (jobId: string) => Promise<void>
    ) => {
      show({ kind: "unpacking", label, done: 0, total: 0 });
      const chapter = await read((p) => show({ kind: "unpacking", label, ...p }));

      const title = describeChapter(chapter.meta);
      show({ kind: "submitting", label: title });
      track("chapter_opened", { source: origin, pages: chapter.pages.length });

      const { status, needed_pages } = await submitChapter({
        chapter: chapter.meta,
        pages: chapter.pages.map(({ name, hash, width, height }) => ({
          name,
          hash,
          width,
          height,
        })),
      });
      const jobId = status.job_id;
      await onSubmitted?.(jobId);

      // Stored before the upload rather than after it: these bytes are
      // the only copy the reader will ever have (a page answered from
      // the prediction cache is never uploaded at all), so they must
      // survive a tab closed halfway through sending.
      try {
        await saveChapter(jobId, chapter.meta, chapter.pages);
      } catch {
        // Out of quota, or private browsing. The chapter still opens
        // in this tab; it just won't reopen later, and the reader
        // says so plainly when that happens.
      }

      if (needed_pages.length > 0) {
        show({
          kind: "sending",
          jobId,
          label: title,
          done: 0,
          total: needed_pages.length,
        });
        await sendPages(jobId, needed_pages, chapter.pages, (done) =>
          show({
            kind: "sending",
            jobId,
            label: title,
            done,
            total: needed_pages.length,
          })
        );
      }
      show({ kind: "waiting", jobId, label: title });
    },
    [show]
  );

  const open = useCallback(
    async (source: ChapterSource) => {
      try {
        const label = sourceLabel(source);
        await run(label, source.kind, (onProgress) =>
          source.kind === "archive"
            ? readArchive(blobSource(source.file), source.file.name, null, onProgress)
            : readFolder(source.label, source.files, null, onProgress)
        );
      } catch (err) {
        show(failure(err));
      }
    },
    [run, show]
  );

  const openLibraryChapter = useCallback(
    async (source: LibrarySource, seriesName: string, chapter: ChapterRow) => {
      // The folder above the chapter names the series, and the row was
      // parsed with that name in front of it — both are better than
      // anything the file's own name can be made to say. A `ComicInfo`
      // inside the archive still outranks them.
      const hint: ChapterHint = {
        series: seriesName,
        chapter: chapter.number,
        title: chapter.title,
      };
      const name = basename(chapter.path);
      const label = describeChapter(chapterMeta(name, hint));

      try {
        show({ kind: "submitting", label });
        const jobId = await reopenable(chapter);
        if (jobId) {
          await remember(chapter, jobId);
          show({ kind: "opening", jobId, label });
          return;
        }

        await run(
          label,
          "library",
          async (onProgress) => {
            if (chapter.kind === "archive") {
              const bytes = await source.openFile(chapter.path);
              return readArchive(bytes, name, hint, onProgress);
            }
            // A `PageEntry` is a `FolderFile`: a path and something to
            // read the bytes with, which is all the extractor wants.
            return readFolder(name, await source.listPages(chapter), hint, onProgress);
          },
          (id) => remember(chapter, id)
        );
      } catch (err) {
        show(failure(err));
      }
    },
    [run, show]
  );

  return { phase, busy: isBusy(phase), open, openLibraryChapter, reset };
}

/** Whether an open is running — anything but the two resting states. */
function isBusy(phase: OpenPhase): boolean {
  return phase.kind !== "idle" && phase.kind !== "error";
}

/**
 * The job this chapter's bytes were panelled under, if it can still be
 * opened as it stands, else `null` and the chapter is opened the long
 * way. See `canReopen` for why each of the three conditions is there.
 */
async function reopenable(chapter: ChapterRow): Promise<string | null> {
  const jobId = chapter.jobId;
  if (!jobId) return null;
  try {
    if (!(await hasChapterPages(jobId))) return null;
    return canReopen(chapter, true, await getJob(jobId)) ? jobId : null;
  } catch {
    // A job the API has forgotten, or a store that won't answer. Both
    // mean the long way round, which ends in the same place.
    return null;
  }
}

/**
 * Tie a catalogue row to the job its bytes were panelled under, and
 * mark it as being read now.
 *
 * A row that already named a *different* job is overwritten: a job id
 * names a set of page hashes, so a different one means these bytes
 * changed under it and the old id describes a chapter that no longer
 * exists here.
 */
async function remember(chapter: ChapterRow, jobId: string): Promise<void> {
  try {
    await putChapter({ ...chapter, jobId, lastReadAt: Date.now() });
  } catch {
    // The catalogue is a cache and this is the cheapest thing in it to
    // lose: the chapter opens anyway, it just won't take the shortcut
    // next time.
  }
}

/**
 * Send the pages the API asked for, a few at a time.
 *
 * The list is of hashes and may be shorter than the chapter — pages
 * already panelled for somebody are skipped, and a page that repeats
 * within a chapter is asked for once.
 */
async function sendPages(
  jobId: string,
  needed: string[],
  pages: LocalPage[],
  onProgress: (done: number) => void
): Promise<void> {
  const bytes = new Map(pages.map((p) => [p.hash, p.blob]));
  let next = 0;
  let done = 0;
  // The job stops collecting pages once the last one lands, and a
  // second tab uploading the same chapter can get there first. That
  // makes 409 an ordinary finish, not a failure.
  let closed = false;

  const worker = async () => {
    for (let i = next++; i < needed.length && !closed; i = next++) {
      const blob = bytes.get(needed[i]);
      if (!blob) continue;
      try {
        await send(jobId, needed[i], blob);
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          closed = true;
          return;
        }
        throw err;
      }
      onProgress(++done);
    }
  };

  await Promise.all(
    Array.from({ length: Math.min(UPLOAD_CONCURRENCY, needed.length) }, worker)
  );
}

/**
 * One page, retried once. A dropped connection part-way through a long
 * chapter is the common case, and the endpoint is idempotent, so the
 * cheap retry is worth it; a refusal the server means (a bad hash, a
 * page too large) is not retried into the same answer twice.
 */
async function send(jobId: string, hash: string, blob: Blob): Promise<void> {
  try {
    await uploadPage(jobId, hash, blob);
  } catch (err) {
    if (err instanceof ApiError && err.status < 500 && err.status !== 429) throw err;
    await uploadPage(jobId, hash, blob);
  }
}

function sourceLabel(source: ChapterSource): string {
  if (source.kind === "archive") return source.file.name;
  return source.label ?? "your images";
}

/** What went wrong, in words worth showing, and what would fix it. */
function failure(err: unknown): Extract<OpenPhase, { kind: "error" }> {
  return { kind: "error", message: describeFailure(err), needs: fixFor(err) };
}

/**
 * A folder that has gone away is the one failure the user can do
 * something about from here, so it is the one the phase names.
 */
function fixFor(err: unknown): "reconnect" | null {
  return err instanceof SourceUnavailableError ? "reconnect" : null;
}

function describeFailure(err: unknown): string {
  if (err instanceof SourceUnavailableError) return err.message;
  if (err instanceof OpenError) return err.message;
  if (err instanceof ApiError) {
    if (err.status === 413) {
      return "One of the pages is too large to send.";
    }
    return err.message;
  }
  if (err instanceof TypeError) {
    // What `fetch` throws when the request never reached anyone.
    return "Couldn't reach Vanga. Check your connection and try again.";
  }
  return "Something went wrong opening this chapter.";
}
