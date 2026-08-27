import { ArrowLeft } from "lucide-react";
import { useEffect, useRef } from "react";
import { useParams, useNavigate } from "react-router-dom";

import { useJobEvents } from "@/hooks/use-job-events";
import {
  recordChapterView,
  useReaderProgress,
  useRecentChapters,
  type ReaderProgress,
} from "@/hooks/use-recent-chapters";
import { track } from "@/lib/analytics";

/**
 * Reader page. The panel-aware viewer lives at
 * ``/reader/reader.html`` (vanilla JS, served from ``public/``) and is
 * mounted here in an iframe with the manifest URL passed via query.
 *
 * The trade-off is documented in §5.7 of docs/webapp-architecture.md
 * — iframe means zero React port work at the cost of no shared
 * React chrome on top of the reader. The "Home" chip below is the
 * one exception: it sits above the iframe in the letterbox space so
 * users can escape back to the home page.
 */
export function ReaderPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const navigate = useNavigate();
  const { add } = useRecentChapters();
  const frame = useRef<HTMLIFrameElement>(null);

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

  const manifest = encodeURIComponent(`/chapters/${jobId}/manifest`);
  // Debug boxes ("D") are a dev inspection tool. Deployed builds switch
  // them off unless the image was built with VITE_READER_DEBUG=1; the
  // reader treats debug=0 as a hard disable of the toggle.
  const debugAllowed =
    import.meta.env.DEV || import.meta.env.VITE_READER_DEBUG === "1";
  const src = `/reader/reader.html?manifest=${manifest}${debugAllowed ? "" : "&debug=0"}`;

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
        onLoad={() => frame.current?.contentWindow?.focus()}
      />
      <button
        type="button"
        onClick={() => navigate("/")}
        aria-label="Return to home"
        className="absolute left-3 top-[max(0.75rem,env(safe-area-inset-top))] z-10 flex items-center gap-1.5 rounded-md bg-black/60 px-3 py-1.5 text-xs font-medium text-white/85 ring-1 ring-white/10 backdrop-blur-sm transition-colors hover:bg-black/85 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
      >
        <ArrowLeft className="h-3.5 w-3.5" />
        Home
      </button>
    </div>
  );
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
