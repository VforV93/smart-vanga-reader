import { useParams } from "react-router-dom";

/**
 * Reader page. The panel-aware viewer lives at
 * ``/reader/reader.html`` (vanilla JS, served from ``public/``) and is
 * mounted here in an iframe with the manifest URL passed via query.
 *
 * The trade-off is documented in §5.7 of docs/webapp-architecture.md
 * — iframe means zero React port work at the cost of no shared
 * React chrome on top of the reader.
 */
export function ReaderPage() {
  const { jobId } = useParams<{ jobId: string }>();
  if (!jobId) return null;

  const manifest = encodeURIComponent(`/chapters/${jobId}/manifest`);
  const src = `/reader/reader.html?manifest=${manifest}`;

  return (
    <iframe
      src={src}
      title="Smart Vanga Reader"
      className="fixed inset-0 h-full w-full border-0"
      allow="fullscreen"
    />
  );
}
