import { ArrowLeft } from "lucide-react";
import { useEffect, useRef } from "react";
import { useParams, useNavigate } from "react-router-dom";

import { recordChapterView, useRecentChapters } from "@/hooks/use-recent-chapters";

/**
 * Reader page. The panel-aware viewer lives at
 * ``/reader/reader.html`` (vanilla JS, served from ``public/``) and is
 * mounted here in an iframe with the manifest URL passed via query.
 *
 * The trade-off is documented in §5.7 of docs/webapp-architecture.md
 * — iframe means zero React port work at the cost of no shared
 * React chrome on top of the reader. The "Home" chip below is the
 * one exception: it sits above the iframe in the letterbox space so
 * users can escape back to the URL form.
 */
export function ReaderPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const navigate = useNavigate();
  const { add } = useRecentChapters();
  const frame = useRef<HTMLIFrameElement>(null);

  useEffect(() => {
    if (!jobId) return;
    void recordChapterView(jobId, add);
  }, [jobId, add]);

  if (!jobId) return null;

  const manifest = encodeURIComponent(`/chapters/${jobId}/manifest`);
  const src = `/reader/reader.html?manifest=${manifest}`;

  return (
    <div className="fixed inset-0">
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
        className="absolute left-3 top-3 z-10 flex items-center gap-1.5 rounded-md bg-black/60 px-3 py-1.5 text-xs font-medium text-white/85 ring-1 ring-white/10 backdrop-blur-sm transition-colors hover:bg-black/85 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
      >
        <ArrowLeft className="h-3.5 w-3.5" />
        Home
      </button>
    </div>
  );
}
