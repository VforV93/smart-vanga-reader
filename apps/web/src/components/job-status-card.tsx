import { Check, Circle, Loader2 } from "lucide-react";
import { useEffect } from "react";

import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { useJobEvents } from "@/hooks/use-job-events";
import { cn } from "@/lib/utils";
import type { JobError, JobState, JobStatus } from "@/types/api";

interface JobStatusCardProps {
  jobId: string;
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

const STAGES: { state: JobState; label: string }[] = [
  { state: "downloading", label: "Downloading pages" },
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

export function JobStatusCard({ jobId, onOpenable, onFailed }: JobStatusCardProps) {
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
        <StatusLine status={status} />
        <ProgressBlock status={status} />
        <StageBreadcrumb status={status} />
      </CardContent>
    </Card>
  );
}

function StatusLine({ status }: { status: JobStatus | null }) {
  const message = status?.message ?? "Connecting…";
  return (
    <div className="flex items-center gap-2 text-sm">
      <Loader2 className="h-4 w-4 animate-spin text-primary" />
      <span>{message}</span>
    </div>
  );
}

function ProgressBlock({ status }: { status: JobStatus | null }) {
  const p = status?.progress;
  if (!p || p.total === 0) return null;
  const pct = Math.min(100, Math.round((p.current / p.total) * 100));
  const b = status?.batches;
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

function StageBreadcrumb({ status }: { status: JobStatus | null }) {
  const current = status?.state ?? "queued";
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
