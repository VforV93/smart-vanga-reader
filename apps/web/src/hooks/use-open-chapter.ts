import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, submitChapter, uploadPage } from "@/lib/api";
import { blobSource } from "@/lib/byte-source";
import { saveChapter } from "@/lib/chapter-store";
import {
  OpenError,
  readArchive,
  readFolder,
  type FolderFile,
  type LocalPage,
} from "@/lib/chapter-source";
import { describeChapter } from "@/lib/chapter-meta";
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
  | { kind: "error"; message: string };

/** What the user picked: one archive, or the images of one folder. */
export type ChapterSource =
  | { kind: "archive"; file: File }
  | { kind: "folder"; label: string | null; files: FolderFile[] };

export function useOpenChapter() {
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

  const open = useCallback(
    async (source: ChapterSource) => {
      try {
        const label = sourceLabel(source);
        show({ kind: "unpacking", label, done: 0, total: 0 });
        const chapter =
          source.kind === "archive"
            ? await readArchive(blobSource(source.file), source.file.name, (p) =>
                show({ kind: "unpacking", label, ...p })
              )
            : await readFolder(source.label, source.files, (p) =>
                show({ kind: "unpacking", label, ...p })
              );

        const title = describeChapter(chapter.meta);
        show({ kind: "submitting", label: title });
        track("chapter_opened", {
          source: source.kind,
          pages: chapter.pages.length,
        });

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
      } catch (err) {
        show({ kind: "error", message: describeFailure(err) });
      }
    },
    [show]
  );

  return { phase, open, reset };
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

/** What went wrong, in words worth showing. */
function describeFailure(err: unknown): string {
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
