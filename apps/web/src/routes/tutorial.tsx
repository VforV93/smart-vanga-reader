import { ArrowLeft } from "lucide-react";
import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ReaderTour } from "@/components/tutorial/reader-tour";
import {
  markTutorialSeen,
  resetTutorialReaderProgress,
  TUTORIAL_MANIFEST_URL,
} from "@/lib/tutorial";

/**
 * The tour's demo chapter: the same iframe reader as /read/:jobId, but
 * pointed at the static manifest bundled under public/demo/ — no
 * API, no job — with the mask narrating on top. Mirrors ReaderPage's
 * embedding (§5.7 of docs/webapp-architecture.md); recent-chapters and
 * read-progress analytics deliberately don't apply to the demo.
 */
export function TutorialPage() {
  const navigate = useNavigate();
  const frame = useRef<HTMLIFrameElement>(null);

  // Before the iframe's first fetch of the manifest: the demo always
  // starts from page one, and landing here at all counts as having seen
  // the tour. useState so it runs during the initial render, not after.
  useState(() => {
    resetTutorialReaderProgress();
    markTutorialSeen();
  });

  const manifest = encodeURIComponent(TUTORIAL_MANIFEST_URL);
  const debugAllowed =
    import.meta.env.DEV || import.meta.env.VITE_READER_DEBUG === "1";
  const src = `/reader/reader.html?manifest=${manifest}${debugAllowed ? "" : "&debug=0"}`;

  return (
    // h-dvh, not inset-0 — same reason as ReaderPage: keep the reader's
    // bottom HUD above mobile browser chrome.
    <div className="fixed inset-x-0 top-0 h-dvh">
      <iframe
        ref={frame}
        src={src}
        title="Smart Vanga Reader — tutorial chapter"
        className="h-full w-full border-0"
        allow="fullscreen"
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
      <ReaderTour frame={frame} />
    </div>
  );
}
