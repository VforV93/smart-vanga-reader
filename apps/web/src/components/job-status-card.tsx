import { Check, Circle, Loader2 } from "lucide-react";
import { useEffect } from "react";

import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { useJobEvents } from "@/hooks/use-job-events";
import { cn } from "@/lib/utils";
import type { JobError, JobState, JobStatus } from "@/types/api";

interface JobStatusCardProps {
  jobId: string;
  /** What the chapter calls itself, shown above the progress. */
  label?: string;
  /**
   * Pages sent so far, while this browser is still sending them.
   *
   * The first stage is the one thing the job's own status cannot
   * narrate: the server is waiting on bytes it has not been given, so
   * the only count that exists is the uploader's. `null` once the last
   * page has landed and the job speaks for itself again.
   */
  upload?: { done: number; total: number } | null;
  /** Fired once the chapter can be opened — see `isOpenable`. */
  onOpenable: (jobId: string) => void;
  onFailed: (err: JobError, jobId: string) => void;
}

/**
 * Whether the reader can be opened on this job yet.
 *
 * Detection runs in batches and republishes the manifest after each one,
 * so the chapter becomes readable at the *first* batch rather than the
 * last. Waiting for `ready` here would throw away the entire point of
 * batching: the reader fills in the remaining pages by itself.
 */
function isOpenable(status: JobStatus): boolean {
  return status.state === "ready" || (status.batches?.current ?? 0) > 0;
}

// "Sending", not "Downloading": nothing is fetched any more. The job
// sits in `downloading` while this browser pushes the pages the server
// asked for, so the stage is named for who is doing the work.
const STAGES: { state: JobState; label: string }[] = [
  { state: "downloading", label: "Sending pages" },
  { state: "detecting", label: "Detecting panels" },
  { state: "ready", label: "Ready" },
];

/** Order the state machine puts us through; used to rank stages. */
const ORDER: Record<JobState, number> = {
  queued: 0,
  downloading: 1,
  detecting: 2,
  ready: 3,
  failed: 3, // failed replaces whatever stage was in flight
};

export function JobStatusCard({
  jobId,
  label,
  upload,
  onOpenable,
  onFailed,
}: JobStatusCardProps) {
  const status = useJobEvents(jobId);

  useEffect(() => {
    if (!status) return;
    if (status.state === "failed" && status.error) {
      onFailed(status.error, status.job_id);
      return;
    }
    if (isOpenable(status)) onOpenable(status.job_id);
    // The parent tears this component down on either transition, so
    // re-firing is not a concern in practice.
  }, [status, onOpenable, onFailed]);

  return (
    <Card>
      <CardContent className="space-y-4 pt-6">
        {label && <p className="truncate text-sm font-medium">{label}</p>}
        <StatusLine status={status} upload={upload} />
        <ProgressBlock status={status} upload={upload} />
        <StageBreadcrumb status={status} upload={upload} />
      </CardContent>
    </Card>
  );
}

type Upload = { done: number; total: number } | null | undefined;

function StatusLine({ status, upload }: { status: JobStatus | null; upload: Upload }) {
  const message = upload
    ? "Sending the pages Vanga hasn't seen before…"
    : status?.message ?? "Connecting…";
  return (
    <div className="flex items-center gap-2 text-sm">
      <Loader2 className="h-4 w-4 animate-spin text-primary" />
      <span>{message}</span>
    </div>
  );
}

function ProgressBlock({
  status,
  upload,
}: {
  status: JobStatus | null;
  upload: Upload;
}) {
  const p = upload ? { current: upload.done, total: upload.total } : status?.progress;
  if (!p || p.total === 0) return null;
  const pct = Math.min(100, Math.round((p.current / p.total) * 100));
  const b = upload ? null : status?.batches;
  return (
    <div className="space-y-1">
      <Progress value={pct} />
      <div className="flex justify-between text-xs tabular-nums text-muted-foreground">
        {/* The chapter opens on the first batch, so say so rather than
            letting the page counter imply a wait for all of them. */}
        <span>
          {b && b.total > 0
            ? `batch ${Math.min(b.current + 1, b.total)} / ${b.total}`
            : ""}
        </span>
        <span>
          {p.current} / {p.total}
        </span>
      </div>
    </div>
  );
}

function StageBreadcrumb({
  status,
  upload,
}: {
  status: JobStatus | null;
  upload: Upload;
}) {
  // An upload in progress is the `downloading` stage whatever the job
  // has said so far — the first status may not have arrived yet, and
  // the breadcrumb would otherwise show nothing happening at all.
  const current = upload ? "downloading" : status?.state ?? "queued";
  const currentRank = ORDER[current];
  return (
    <ol className="space-y-1 text-sm">
      {STAGES.map(({ state, label }) => {
        const rank = ORDER[state];
        const done = rank < currentRank || current === "ready";
        const active = rank === currentRank && current !== "ready";
        return (
          <li
            key={state}
            className={cn(
              "flex items-center gap-2",
              done && "text-foreground",
              active && "text-foreground",
              !done && !active && "text-muted-foreground"
            )}
          >
            {done ? (
              <Check className="h-4 w-4 text-primary" />
            ) : active ? (
              <Loader2 className="h-4 w-4 animate-spin text-primary" />
            ) : (
              <Circle className="h-4 w-4 opacity-40" />
            )}
            <span>{label}</span>
          </li>
        );
      })}
    </ol>
  );
}
