import { AlertTriangle, Loader2 } from "lucide-react";
import { useCallback, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ErrorCard } from "@/components/error-card";
import { GreetingMask } from "@/components/greeting-mask";
import { HelpPanel } from "@/components/help-panel";
import { JobStatusCard } from "@/components/job-status-card";
import { OpenChapter } from "@/components/open-chapter";
import { RecentChapters } from "@/components/recent-chapters";
import { HomeTour } from "@/components/tutorial/home-tour";
import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import {
  useOpenChapter,
  type ChapterSource,
  type OpenPhase,
} from "@/hooks/use-open-chapter";
import { hasSeenTutorial } from "@/lib/tutorial";
import type { JobError } from "@/types/api";

export function HomePage() {
  // First visit auto-starts the tour; the help panel can replay it.
  const [tourActive, setTourActive] = useState(() => !hasSeenTutorial());

  return (
    <div className="flex min-h-full flex-col">
      <HelpPanel onReplayTour={() => setTourActive(true)} />
      {tourActive && <HomeTour onClose={() => setTourActive(false)} />}
      <main className="grid flex-1 place-items-center px-4 py-8">
        {/* min-w-0: as a grid item this div defaults to min-width:auto,
            so one unwrappable line deep in the recent-chapters list
            (truncated text is nowrap, and nowrap reports its full width
            during intrinsic sizing) would widen the whole page past a
            phone screen instead of truncating. */}
        <div className="w-full min-w-0 max-w-2xl space-y-8">
          <Brand tourActive={tourActive} />
          <Hero />
          <OpenFlow />
          <RecentChapters />
        </div>
      </main>
      <Footer />
    </div>
  );
}

/**
 * From "here is my file" to "the chapter is open".
 *
 * One card is on stage at a time, chosen by the phase the open is in.
 * The last two phases hand over to `JobStatusCard`, which renders the
 * job's own SSE stream exactly as it did when chapters arrived by URL —
 * the only thing the pivot changed about that half is who supplies the
 * pages. Its stream also keeps the job from being judged abandoned
 * while a long upload is still running (§4.16).
 */
function OpenFlow() {
  const navigate = useNavigate();
  const { phase, open, reset } = useOpenChapter();
  const [failure, setFailure] = useState<
    { error: JobError; jobId: string } | null
  >(null);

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

  return (
    <div className="space-y-4">
      {failure && <ErrorCard error={failure.error} jobId={failure.jobId} />}
      {phase.kind === "error" && <OpenFailure message={phase.message} />}
      {(phase.kind === "idle" || phase.kind === "error") && (
        <OpenChapter onOpen={start} />
      )}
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

/**
 * Logo + wordmark. Lives inside the centered column rather than a page
 * header, so it stays grouped with the hero instead of being pinned to
 * the top with a viewport of dead space below it. The logo is the living
 * mask (3D tilt + greetings); while the tour is on stage its own mask
 * does the talking, so this one steps out of the frame instead of
 * showing up doubled behind the dim layer.
 */
function Brand({ tourActive }: { tourActive: boolean }) {
  return (
    <div className="flex flex-col items-center gap-2">
      <div className={tourActive ? "invisible" : undefined}>
        <GreetingMask enabled={!tourActive} />
      </div>
      <span className="text-sm font-semibold tracking-tight text-muted-foreground">
        Vanga - eManga Reader
      </span>
    </div>
  );
}

function Hero() {
  return (
    <div className="space-y-3 text-center">
      <div className="flex flex-wrap items-center justify-center gap-2 text-2xl font-bold tracking-tight sm:gap-3 sm:text-4xl">
        <span>Open</span>
        <MangaArrow />
        <span>Breathe</span>
        <MangaArrow />
        <span className="text-primary">Enjoy!</span>
      </div>
      <p className="text-sm text-muted-foreground">
        Panels and speech balloons, auto-detected.
      </p>
    </div>
  );
}

/**
 * Bold, forward-slanted arrow with a small motion line above — echoes
 * the SFX-style arrows you see between manga panels. Sized to sit
 * inline with heading text.
 */
function MangaArrow() {
  return (
    <svg
      viewBox="0 0 40 18"
      width={36}
      height={16}
      aria-hidden
      className="text-primary shrink-0"
    >
      <g transform="skewX(-10)">
        <line
          x1="4"
          y1="4"
          x2="20"
          y2="4"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
          opacity="0.55"
        />
        <path
          d="M0 11 h22 v-4 l14 6 l-14 6 v-4 h-22 z"
          fill="currentColor"
        />
      </g>
    </svg>
  );
}

/**
 * The demo chapter is the one thing here that needs no file of your
 * own, so the way to it stays reachable after the first-visit tour has
 * been seen and dismissed.
 */
function Footer() {
  const navigate = useNavigate();
  return (
    <footer className="px-6 py-4 text-center text-xs text-muted-foreground/70">
      <button
        type="button"
        onClick={() => navigate("/tutorial")}
        className="transition-colors hover:text-primary"
      >
        No file to hand? See how the reader works →
      </button>
    </footer>
  );
}
