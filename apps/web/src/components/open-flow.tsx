import { AlertTriangle, FilePlus2, Loader2, X } from "lucide-react";
import { useCallback, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ErrorCard } from "@/components/error-card";
import { JobStatusCard } from "@/components/job-status-card";
import { OpenChapter } from "@/components/open-chapter";
import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import {
  useOpenChapter,
  type ChapterSource,
  type OpenPhase,
} from "@/hooks/use-open-chapter";
import type { JobError } from "@/types/api";

/**
 * From "here is my file" to "the chapter is open".
 *
 * One card is on stage at a time, chosen by the phase the open is in.
 * The last two phases hand over to `JobStatusCard`, which renders the
 * job's own SSE stream exactly as it did when chapters arrived by URL —
 * the only thing the pivot changed about that half is who supplies the
 * pages. Its stream also keeps the job from being judged abandoned
 * while a long upload is still running (§4.16).
 *
 * Two presentations of the same flow. On a browser with no library this
 * is the whole point of the page, so the picker is a card that is always
 * open. On the library screen it is the thing you do for the one file
 * that isn't on your shelf, so it starts as a line of text and unfolds
 * into the same picker when asked. The machine underneath is identical.
 */
export function OpenFlow({ variant }: { variant: "card" | "compact" }) {
  const navigate = useNavigate();
  const { phase, open, reset } = useOpenChapter();
  const [failure, setFailure] = useState<
    { error: JobError; jobId: string } | null
  >(null);
  const [unfolded, setUnfolded] = useState(false);

  const start = useCallback(
    (source: ChapterSource) => {
      setFailure(null);
      void open(source);
    },
    [open]
  );

  const onOpenable = useCallback(
    (jobId: string) => navigate(`/read/${jobId}`),
    [navigate]
  );
  const onFailed = useCallback(
    (error: JobError, jobId: string) => {
      setFailure({ error, jobId });
      reset();
    },
    [reset]
  );

  const idle = phase.kind === "idle" || phase.kind === "error";
  const showPicker = idle && (variant === "card" || unfolded);

  return (
    <div className="space-y-4">
      {failure && <ErrorCard error={failure.error} jobId={failure.jobId} />}
      {phase.kind === "error" && <OpenFailure message={phase.message} />}
      {idle && variant === "compact" && (
        <Prompt unfolded={unfolded} onToggle={() => setUnfolded(!unfolded)} />
      )}
      {showPicker && <OpenChapter onOpen={start} />}
      {(phase.kind === "unpacking" || phase.kind === "submitting") && (
        <PreparingCard phase={phase} />
      )}
      {(phase.kind === "sending" || phase.kind === "waiting") && (
        <JobStatusCard
          jobId={phase.jobId}
          label={phase.label}
          upload={
            phase.kind === "sending"
              ? { done: phase.done, total: phase.total }
              : null
          }
          onOpenable={onOpenable}
          onFailed={onFailed}
        />
      )}
    </div>
  );
}

/**
 * The demoted entry point. A line rather than a card, because on the
 * library screen the shelf is the answer to "what do I read" and this
 * is only for the file that isn't on it yet.
 */
function Prompt({
  unfolded,
  onToggle,
}: {
  unfolded: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className="inline-flex items-center gap-2 rounded-md px-2 py-1 text-xs text-muted-foreground transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
    >
      {unfolded ? (
        <X className="h-3.5 w-3.5" aria-hidden />
      ) : (
        <FilePlus2 className="h-3.5 w-3.5" aria-hidden />
      )}
      {unfolded ? "Never mind" : "Open a single file instead"}
    </button>
  );
}

/**
 * Unpacking and hashing, which happen entirely in this browser and can
 * take a while on a long chapter — hence a counter rather than a spinner.
 */
function PreparingCard({
  phase,
}: {
  phase: Extract<OpenPhase, { kind: "unpacking" | "submitting" }>;
}) {
  const total = phase.kind === "unpacking" ? phase.total : 0;
  const done = phase.kind === "unpacking" ? phase.done : 0;
  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <p className="truncate text-sm font-medium">{phase.label}</p>
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin text-primary" />
          <span>
            {phase.kind === "submitting"
              ? "Checking which pages Vanga already knows…"
              : "Reading the pages…"}
          </span>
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

/** A file that couldn't be opened, said plainly, with the picker below. */
function OpenFailure({ message }: { message: string }) {
  return (
    <Card className="border-destructive/40 bg-destructive/5">
      <CardContent className="flex items-center gap-2 pt-6 text-sm">
        <AlertTriangle className="h-4 w-4 shrink-0 text-destructive" />
        <span>{message}</span>
      </CardContent>
    </Card>
  );
}
