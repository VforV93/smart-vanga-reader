import { useEffect, useState } from "react";

import type { JobStatus } from "@/types/api";

/**
 * Subscribes to the SSE stream at ``/jobs/{jobId}/events`` and returns
 * the most recent status. Returns ``null`` before the first event.
 *
 * Reconnects are handled by the browser via ``Last-Event-ID`` — we
 * only tear down the connection on unmount (unmount = user navigated
 * away, or jobId changed).
 */
export function useJobEvents(jobId: string | null): JobStatus | null {
  const [status, setStatus] = useState<JobStatus | null>(null);

  useEffect(() => {
    if (!jobId) {
      setStatus(null);
      return;
    }
    setStatus(null); // fresh state on jobId change
    const es = new EventSource(`/jobs/${jobId}/events`);
    const onStatus = (e: MessageEvent) => {
      try {
        const next = JSON.parse(e.data) as JobStatus;
        setStatus(next);
        // The server closes the stream once a job is terminal, and an
        // EventSource cannot tell a deliberate close from a dropped
        // connection — it just reconnects, forever. Harmless while this
        // hook only ran on the status card (which unmounts long before
        // `ready`), but the reader subscribes to finished chapters all
        // the time, and every one of those would reopen the stream every
        // few seconds for as long as the tab stayed open.
        if (next.state === "ready" || next.state === "failed") es.close();
      } catch {
        // Server should always send valid JSON; ignore malformed frames.
      }
    };
    es.addEventListener("status", onStatus as EventListener);
    return () => {
      es.removeEventListener("status", onStatus as EventListener);
      es.close();
    };
  }, [jobId]);

  return status;
}
