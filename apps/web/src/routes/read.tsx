import { ArrowLeft, FolderOpen } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useLocation, useParams, useNavigate } from "react-router-dom";

import { useJobEvents } from "@/hooks/use-job-events";
import {
  recordChapterView,
  useReaderProgress,
  useRecentChapters,
} from "@/hooks/use-recent-chapters";
import { track } from "@/lib/analytics";
import { getJob } from "@/lib/api";
import type { JobStatus } from "@/types/api";
import { loadChapterPages, touchChapter } from "@/lib/chapter-store";
import { findChapterByJob } from "@/lib/library";
import type { ReaderProgress } from "@/lib/reader-progress";
import { backTo, type ReaderReturn } from "@/lib/reader-return";
import { onReaderEvent } from "@/lib/tutorial";

/**
 * Reader page. The panel-aware viewer lives at
 * ``/reader/reader.html`` (vanilla JS, served from ``public/``) and is
 * mounted here in an iframe with the manifest URL passed via query.
 *
 * The trade-off is documented in §5.7 of docs/webapp-architecture.md
 * — iframe means zero React port work at the cost of no shared
 * React chrome on top of the reader. The chip in the corner below is
 * the one exception: it sits above the iframe in the letterbox space
 * so users can escape, and it goes back to whichever screen the
 * chapter was opened from (`useReturn`).
 *
 * Page images are the other exception, and they run the other way. The
 * server has the bytes of a page only for as long as it took to panel
 * it, and never at all for a page answered from the prediction cache —
 * so the images come out of this browser's own store and are handed to
 * the iframe as blob URLs. `local=1` tells the reader to wait for them
 * instead of racing the manifest against a message that hasn't arrived.
 * `scroll=1` opens a webtoon as one long scroll instead of pages to turn;
 * only the store knows, because only the browser saw what was opened.
 */
export function ReaderPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const navigate = useNavigate();
  const back = useReturn(jobId ?? null);
  const { add } = useRecentChapters();
  const frame = useRef<HTMLIFrameElement>(null);
  const pages = useLocalPages(jobId ?? null);
  const [missing, setMissing] = useState(false);
  const [failed, setFailed] = useState<JobStatus | null>(null);

  // Pre-flight: a failed job's manifest route answers 409, which the
  // iframe can only render as a raw error. The API's own message says
  // what actually happened and what to do (re-open to rebuild), so ask
  // once and say that instead. Recents and browser history land here
  // directly, with none of the shelf's openability checks in front.
  useEffect(() => {
    if (!jobId) return;
    let cancelled = false;
    getJob(jobId)
      .then((s) => {
        if (!cancelled && s.state === "failed") setFailed(s);
      })
      .catch(() => {
        // Unknown job: let the iframe's own 404 handling speak.
      });
    return () => {
      cancelled = true;
    };
  }, [jobId]);

  // The reader can't say "this page 404'd" in the manifest — it only
  // finds out when an <img> fails — so it reports it back up here,
  // where there is somewhere to go from.
  useEffect(
    () =>
      onReaderEvent((e) => {
        if (e.event === "missing") setMissing(true);
      }),
    []
  );

  // Subscribed for the connection, not the payload. A chapter opens on
  // its first detection batch and the rest arrives underneath the reader,
  // and the API drops a job nobody appears to be waiting for (§4.16).
  // Without this the only thing speaking for a chapter being read is the
  // iframe's 2.5s manifest poll — a `setTimeout`, which browsers throttle
  // to about once a minute in a background tab and stop altogether in a
  // frozen one. An open stream needs no timer to keep ticking. The hook
  // closes it as soon as the job is terminal, so a finished chapter costs
  // one request.
  useJobEvents(jobId ?? null);

  // The reader writes its position to localStorage on every state change
  // and this hook picks it up through the `storage` event, so the ref
  // always holds the last position the iframe reported.
  const progress = useReaderProgress(jobId ?? "");
  const lastProgress = useRef<ReaderProgress | null>(null);
  useEffect(() => {
    lastProgress.current = progress;
  }, [progress]);

  useEffect(() => {
    if (!jobId) return;
    void recordChapterView(jobId, add);
  }, [jobId, add]);

  // How far a reader gets is only knowable once they leave, and there
  // are two ways out: back into the app, which unmounts this, and out of
  // the site altogether, which unmounts nothing. Reporting only the
  // first would measure the people who came back and no one else.
  useEffect(() => {
    if (!jobId) return;
    track("reader_opened");
    let closed = false;
    const close = () => {
      if (closed) return;
      closed = true;
      track("reader_closed", { progress_pct: percentRead(lastProgress.current) });
    };
    window.addEventListener("pagehide", close);
    return () => {
      window.removeEventListener("pagehide", close);
      close();
    };
  }, [jobId]);

  if (!jobId) return null;

  if (failed) {
    return (
      <div className="fixed inset-x-0 top-0 grid h-dvh place-items-center bg-background px-6">
        <div className="max-w-sm space-y-3 text-center">
          <h2 className="text-base font-semibold">
            This chapter needs to be opened again
          </h2>
          <p className="text-sm text-muted-foreground">
            {failed.error?.message ??
              "Processing stopped before this chapter finished."}{" "}
            Everything already panelled is kept, so it picks up where it
            stopped.
          </p>
          <button
            type="button"
            onClick={() => navigate(back.to)}
            className="inline-flex items-center gap-2 rounded-md border border-border bg-secondary px-4 py-2 text-sm font-medium transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            <ArrowLeft className="h-4 w-4" />
            {back.label === "Back" ? "Back to your shelf" : "Back home"}
          </button>
        </div>
      </div>
    );
  }

  // Nothing is mounted until the lookup answers: the reader is told at
  // boot whether to expect local pages, and it can only be told once.
  if (pages === undefined) {
    return (
      <div className="fixed inset-x-0 top-0 grid h-dvh place-items-center bg-background text-sm text-muted-foreground">
        Opening…
      </div>
    );
  }

  const manifest = encodeURIComponent(`/chapters/${jobId}/manifest`);
  // Debug boxes ("D") are a dev inspection tool. Deployed builds switch
  // them off unless the image was built with VITE_READER_DEBUG=1; the
  // reader treats debug=0 as a hard disable of the toggle.
  const debugAllowed =
    import.meta.env.DEV || import.meta.env.VITE_READER_DEBUG === "1";
  const src =
    `/reader/reader.html?manifest=${manifest}` +
    (pages ? "&local=1" : "") +
    (pages?.webtoon ? "&scroll=1" : "") +
    (debugAllowed ? "" : "&debug=0");

  return (
    // h-dvh, not inset-0: on mobile the layout viewport extends under the
    // browser's collapsing toolbars, which would push the reader's bottom
    // HUD off screen. The dynamic viewport height tracks what's visible.
    <div className="fixed inset-x-0 top-0 h-dvh">
      <iframe
        ref={frame}
        src={src}
        title="Smart Vanga Reader"
        className="h-full w-full border-0"
        allow="fullscreen"
        // The reader binds keydown on its own document, so the arrow keys stay
        // dead until the iframe holds focus. Hand it over on load instead of
        // making the user click into the page first.
        onLoad={() => {
          const win = frame.current?.contentWindow;
          if (!win) return;
          if (pages) {
            win.postMessage(
              { type: "svr-reader-pages", urls: pages.urls },
              window.location.origin
            );
          }
          win.focus();
        }}
      />
      <button
        type="button"
        onClick={() => navigate(back.to)}
        aria-label={
          back.label === "Back" ? "Back to the series" : "Return to home"
        }
        className="absolute left-3 top-[max(0.75rem,env(safe-area-inset-top))] z-10 flex items-center gap-1.5 rounded-md bg-black/60 px-3 py-1.5 text-xs font-medium text-white/85 ring-1 ring-white/10 backdrop-blur-sm transition-colors hover:bg-black/85 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
      >
        <ArrowLeft className="h-3.5 w-3.5" />
        {back.label}
      </button>
      {missing && <MissingPages onOpen={() => navigate("/")} />}
    </div>
  );
}

/**
 * Shown when a page image can't be fetched.
 *
 * This is the expected end of a chapter's life rather than a fault: the
 * images were never the server's to keep, so a link shared with someone
 * else, a different browser, or a chapter aged out of this one's store
 * all land here. The copy says which of those it is without accusing
 * the user of anything.
 */
function MissingPages({ onOpen }: { onOpen: () => void }) {
  return (
    <div className="absolute inset-0 z-20 grid place-items-center bg-background/95 px-6 backdrop-blur-sm">
      <div className="max-w-sm space-y-3 text-center">
        <h2 className="text-base font-semibold">
          This chapter's pages aren't on this device
        </h2>
        <p className="text-sm text-muted-foreground">
          Vanga keeps your comic's images in the browser you opened them
          in, and never on the server. Open the file again to read this
          chapter here.
        </p>
        <button
          type="button"
          onClick={onOpen}
          className="inline-flex items-center gap-2 rounded-md border border-border bg-secondary px-4 py-2 text-sm font-medium transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          <FolderOpen className="h-4 w-4" />
          Open a chapter
        </button>
      </div>
    </div>
  );
}

/**
 * Where the corner chip goes, and what it says.
 *
 * Two answers, in order. The screen that opened the reader put its own
 * path in the router state, which is the exact answer and costs nothing
 * — a chapter opened from a series page goes back to that series page.
 *
 * A reload, a bookmark or a link from elsewhere loses that state, so the
 * catalogue is asked instead: a chapter that came off a shelf has a row
 * with this job on it, and the row names the folder and the series. That
 * lookup is a read, so the chip starts out saying "Home" and settles a
 * moment later — the alternative is a chip that isn't there yet on a
 * screen whose whole job is to be one keystroke deep.
 */
function useReturn(jobId: string | null): { to: string; label: string } {
  const state = useLocation().state as ReaderReturn | null;
  const [found, setFound] = useState<string | null>(null);

  useEffect(() => {
    if (!jobId || state?.from) return;
    let live = true;
    findChapterByJob(jobId)
      .then((row) => {
        if (!live || !row) return;
        setFound(
          `/library/${row.sourceId}/${encodeURIComponent(row.seriesPath)}`
        );
      })
      .catch(() => {
        // No catalogue, or none that can be read: the chip says Home.
      });
    return () => {
      live = false;
    };
  }, [jobId, state?.from]);

  return backTo(state?.from ?? found);
}

interface LocalPages {
  urls: Record<string, string>;
  webtoon: boolean;
}

/**
 * Blob URLs for every page this browser holds for a job.
 *
 * `undefined` while the store is being read, `null` once it is known to
 * hold nothing. The URLs are revoked on the way out — they pin the
 * blobs in memory for as long as they live.
 */
function useLocalPages(jobId: string | null): LocalPages | null | undefined {
  const [held, setHeld] = useState<LocalPages | null | undefined>(undefined);

  useEffect(() => {
    if (!jobId) {
      setHeld(null);
      return;
    }
    setHeld(undefined);
    let live = true;
    const created: string[] = [];
    loadChapterPages(jobId)
      .then((chapter) => {
        if (!live) return;
        if (!chapter) {
          setHeld(null);
          return;
        }
        const map: Record<string, string> = {};
        for (const [name, blob] of chapter.pages) {
          const url = URL.createObjectURL(blob);
          created.push(url);
          map[name] = url;
        }
        setHeld({ urls: map, webtoon: chapter.webtoon });
        // Opening a chapter is what keeps it out of the eviction queue.
        void touchChapter(jobId).catch(() => {});
      })
      .catch(() => {
        if (live) setHeld(null);
      });
    return () => {
      live = false;
      for (const url of created) URL.revokeObjectURL(url);
    };
  }, [jobId]);

  return held;
}

/**
 * Reading position as a percentage, or `null` if the reader never
 * reported one — a manifest that failed to load looks the same as a
 * chapter closed on page one otherwise.
 */
function percentRead(progress: ReaderProgress | null): number | null {
  if (!progress || progress.total_pages <= 0) return null;
  return Math.round(((progress.page_idx + 1) / progress.total_pages) * 100);
}
