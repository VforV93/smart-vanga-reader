import { AlertTriangle, Check, Loader2, X } from "lucide-react";
import { useEffect, useState } from "react";

import { Progress } from "@/components/ui/progress";
import type { ScanPhase } from "@/hooks/use-library";
import { cn } from "@/lib/utils";

/** Long enough to read a one-line count, short enough not to be furniture. */
const LINGER_MS = 4000;
const FADE_MS = 300;

/**
 * How far through the shelf a scan is, in the header.
 *
 * Inline and never a dialog: a scan of a few hundred series takes long
 * enough to need saying, and short enough that being locked out of the
 * library you are already looking at would be the worse trade. The
 * catalogue on screen stays readable the whole time and is replaced when
 * the walk lands.
 */
export function ScanProgress({
  phase,
  onDismiss,
}: {
  phase: ScanPhase;
  onDismiss: () => void;
}) {
  // Only the good news leaves on its own — see `useLinger`.
  const leaving = useLinger(phase.kind === "done", onDismiss);

  if (phase.kind === "idle") return null;

  if (phase.kind === "error") {
    return (
      <Line tone="bad">
        <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden />
        <span className="min-w-0 flex-1 truncate">{phase.message}</span>
        <Dismiss onClick={onDismiss} />
      </Line>
    );
  }

  if (phase.kind === "done") {
    const { summary } = phase;
    return (
      <Line tone="good" leaving={leaving}>
        <Check className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden />
        <span className="min-w-0 flex-1 truncate">
          {count(summary.series, "series", "series")} and{" "}
          {count(summary.chapters, "chapter", "chapters")} on the shelf
          {summary.removed > 0 && `, ${summary.removed} gone`}.
        </span>
        <Dismiss onClick={onDismiss} />
      </Line>
    );
  }

  // The walk lists every series before it can say how many there are,
  // and on a big shelf that first step is most of the wait.
  const listing = phase.total === 0;
  return (
    <Line tone="busy">
      <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" aria-hidden />
      <span className="shrink-0">
        {listing ? "Reading the folder…" : "Looking through the shelf…"}
      </span>
      {!listing && (
        <>
          <Progress
            value={Math.round((phase.done / phase.total) * 100)}
            className="h-1 min-w-0 flex-1"
          />
          <span className="shrink-0 tabular-nums text-muted-foreground">
            {phase.done} / {phase.total}
          </span>
        </>
      )}
    </Line>
  );
}

/**
 * Counts down the summary line's welcome, and reports when it should be
 * on its way out.
 *
 * A scan that worked has nothing left to say once it has been read, and
 * a box you must click an X on to clear is a chore for news you didn't
 * ask to be told twice. A scan that *failed* stays: it is the only place
 * the reason is written, and it goes when the reader is done with it.
 *
 * Two timers rather than a transition-end listener, because the element
 * that would fire it is unmounted by the dismiss it is meant to trigger.
 * Reduced motion collapses them into one: no slide, just gone.
 */
function useLinger(active: boolean, onDismiss: () => void): boolean {
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    if (!active) {
      setLeaving(false);
      return;
    }
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const out = window.setTimeout(() => setLeaving(true), LINGER_MS);
    const gone = window.setTimeout(
      onDismiss,
      LINGER_MS + (still ? 0 : FADE_MS)
    );
    return () => {
      window.clearTimeout(out);
      window.clearTimeout(gone);
    };
  }, [active, onDismiss]);

  return leaving;
}

function Line({
  tone,
  leaving = false,
  children,
}: {
  tone: "busy" | "good" | "bad";
  leaving?: boolean;
  children: React.ReactNode;
}) {
  const skin =
    tone === "bad"
      ? "border-destructive/40 bg-destructive/10 text-destructive"
      : "border-border/70 bg-secondary/40 text-muted-foreground";
  return (
    <div
      role="status"
      className={cn(
        "flex items-center gap-3 rounded-md border px-3 py-2 text-xs",
        skin,
        "transition-all duration-300 motion-reduce:transition-none",
        leaving && "-translate-y-1 opacity-0"
      )}
    >
      {children}
    </div>
  );
}

function Dismiss({ onClick }: { onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label="Dismiss"
      className="shrink-0 rounded p-0.5 transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
    >
      <X className="h-3.5 w-3.5" aria-hidden />
    </button>
  );
}

function count(value: number, one: string, many: string): string {
  return `${value.toLocaleString()} ${value === 1 ? one : many}`;
}
