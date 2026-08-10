import { Check, Circle, Loader2 } from "lucide-react";
import { useEffect } from "react";

import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { useJobEvents } from "@/hooks/use-job-events";
import { cn } from "@/lib/utils";
import type { JobError, JobState, JobStatus } from "@/types/api";

interface JobStatusCardProps {
  jobId: string;
  onReady: (jobId: string) => void;
  onFailed: (err: JobError, jobId: string) => void;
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

export function JobStatusCard({ jobId, onReady, onFailed }: JobStatusCardProps) {
  const status = useJobEvents(jobId);

  useEffect(() => {
    if (!status) return;
    if (status.state === "ready") onReady(status.job_id);
    if (status.state === "failed" && status.error) {
      onFailed(status.error, status.job_id);
    }
    // The parent tears this component down on either transition, so
    // re-firing is not a concern in practice.
  }, [status, onReady, onFailed]);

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
  return (
    <div className="space-y-1">
      <Progress value={pct} />
      <p className="text-right text-xs tabular-nums text-muted-foreground">
        {p.current} / {p.total}
      </p>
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
