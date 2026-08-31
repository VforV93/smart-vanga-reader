import { AlertTriangle, Loader2, Unplug } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { ErrorCard } from "@/components/error-card";
import { JobStatusCard } from "@/components/job-status-card";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import type { OpenMachine, OpenPhase } from "@/hooks/use-open-chapter";
import type { ReaderReturn } from "@/lib/reader-return";
import type { JobError } from "@/types/api";

/**
 * An open in progress, wherever it was started from.
 *
 * One card is on stage at a time, chosen by the phase the open is in,
 * and this is also the one place that decides a chapter is ready to
 * read: both the ordinary route through the job's own stream and the
 * shortcut a library chapter takes end in a navigation from here, so
 * there is a single answer to "when do we go to the reader".
 *
 * `onReconnect` is what a screen offers when the failure was a folder
 * that can no longer be read. The home page has no folders and passes
 * `null`; the library screens pass whatever their own way back to a
 * connected folder is.
 */
export function OpenProgress({
  machine,
  onReconnect,
}: {
  machine: OpenMachine;
  onReconnect: (() => void) | null;
}) {
  const navigate = useNavigate();
  const { phase, reset } = machine;
  const [failure, setFailure] = useState<
    { error: JobError; jobId: string } | null
  >(null);

  // Both ways out of here go to the reader, and both tell it which screen
  // it was opened from so its corner chip can come back to this one
  // rather than to the front page.
  const { pathname } = useLocation();
  const read = useCallback(
    (id: string) => {
      const state: ReaderReturn = { from: pathname };
      navigate(`/read/${id}`, { state });
    },
    [navigate, pathname]
  );

  // A new open supersedes the last one's failure. Cleared on the way in
  // rather than by the caller, so every entry point gets it.
  useEffect(() => {
    if (phase.kind !== "idle" && phase.kind !== "error") setFailure(null);
  }, [phase.kind]);

  const jobId = phase.kind === "opening" ? phase.jobId : null;
  useEffect(() => {
    if (jobId) read(jobId);
  }, [jobId, read]);
  const onFailed = useCallback(
    (error: JobError, id: string) => {
      setFailure({ error, jobId: id });
      reset();
    },
    [reset]
  );

  return (
    <>
      {failure && <ErrorCard error={failure.error} jobId={failure.jobId} />}
      {phase.kind === "error" && (
        <OpenFailure
          message={phase.message}
          onReconnect={phase.needs === "reconnect" ? onReconnect : null}
        />
      )}
      {(phase.kind === "unpacking" ||
        phase.kind === "submitting" ||
        phase.kind === "opening") && <PreparingCard phase={phase} />}
      {(phase.kind === "sending" || phase.kind === "waiting") && (
        <JobStatusCard
          jobId={phase.jobId}
          label={phase.label}
          upload={
            phase.kind === "sending"
              ? { done: phase.done, total: phase.total }
              : null
          }
          onOpenable={read}
          onFailed={onFailed}
        />
      )}
    </>
  );
}

/**
 * Unpacking and hashing, which happen entirely in this browser and can
 * take a while on a long chapter — hence a counter rather than a spinner.
 */
function PreparingCard({
  phase,
}: {
  phase: Extract<OpenPhase, { kind: "unpacking" | "submitting" | "opening" }>;
}) {
  const total = phase.kind === "unpacking" ? phase.total : 0;
  const done = phase.kind === "unpacking" ? phase.done : 0;
  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <p className="truncate text-sm font-medium">{phase.label}</p>
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin text-primary" />
          <span>{waiting(phase.kind)}</span>
        </div>
        {total > 0 && (
          <div className="space-y-1">
            <Progress value={Math.round((done / total) * 100)} />
            <p className="text-right text-xs tabular-nums text-muted-foreground">
              {done} / {total}
            </p>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function waiting(kind: "unpacking" | "submitting" | "opening"): string {
  if (kind === "unpacking") return "Reading the pages…";
  if (kind === "opening") return "Opening the reader…";
  return "Checking which pages Vanga already knows…";
}

/**
 * A chapter that couldn't be opened, said plainly. A folder that has
 * gone away gets the one button that fixes it — the message alone would
 * leave the user hunting for the panel it lives in.
 */
function OpenFailure({
  message,
  onReconnect,
}: {
  message: string;
  onReconnect: (() => void) | null;
}) {
  return (
    <Card className="border-destructive/40 bg-destructive/5">
      <CardContent className="flex flex-wrap items-center gap-3 pt-6 text-sm">
        <AlertTriangle className="h-4 w-4 shrink-0 text-destructive" />
        <span className="min-w-0 flex-1">{message}</span>
        {onReconnect && (
          <Button type="button" size="sm" onClick={onReconnect}>
            <Unplug className="h-3.5 w-3.5" />
            Reconnect
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
