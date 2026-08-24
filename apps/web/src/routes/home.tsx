import { useCallback, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ErrorCard } from "@/components/error-card";
import { GreetingMask } from "@/components/greeting-mask";
import { HelpPanel } from "@/components/help-panel";
import { JobStatusCard } from "@/components/job-status-card";
import { MangaSearch, type ChapterSelection } from "@/components/manga-search";
import { RecentChapters } from "@/components/recent-chapters";
import { HomeTour } from "@/components/tutorial/home-tour";
import { track } from "@/lib/analytics";
import { ApiError, submitChapter } from "@/lib/api";
import { hasSeenTutorial } from "@/lib/tutorial";
import type { JobError } from "@/types/api";

type Phase =
  | { kind: "idle" }
  | { kind: "submitting" }
  | { kind: "running"; jobId: string }
  | { kind: "error"; err: JobError; jobId?: string };

export function HomePage() {
  const navigate = useNavigate();
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  // First visit auto-starts the tour; the help panel can replay it.
  const [tourActive, setTourActive] = useState(() => !hasSeenTutorial());
  const [inlineError, setInlineError] = useState<string | null>(null);
  // What the user picked, kept so the collapsed view can name it.
  const [selection, setSelection] = useState<ChapterSelection | null>(null);
  // When the chapter in flight was submitted, so the completion events
  // can say how long the user actually waited.
  const submittedAt = useRef(0);

  const submit = useCallback(
    async (chapter: ChapterSelection) => {
      // `viewerUrl` comes straight off the chapter row, so it is already
      // in the shape POST /chapters validates — whichever source the row
      // came from.
      setInlineError(null);
      setSelection(chapter);
      setPhase({ kind: "submitting" });
      submittedAt.current = Date.now();
      track("chapter_submitted", { source: chapter.source });
      try {
        const status = await submitChapter(chapter.viewerUrl);
        if (status.state === "ready") {
          // Cache-hit fast path — skip the status card entirely. Flagged
          // as cached so these near-zero waits don't pull the timing of
          // real pipeline runs down with them.
          track("job_completed", {
            duration_ms: Date.now() - submittedAt.current,
            cached: true,
          });
          navigate(`/read/${status.job_id}`);
          return;
        }
        if (status.state === "failed" && status.error) {
          track("job_failed", {
            duration_ms: Date.now() - submittedAt.current,
            code: status.error.code,
          });
          setPhase({ kind: "error", err: status.error, jobId: status.job_id });
          return;
        }
        setPhase({ kind: "running", jobId: status.job_id });
      } catch (e) {
        if (e instanceof ApiError && e.code === "invalid_url") {
          setInlineError(e.message);
        } else {
          setInlineError(
            e instanceof Error ? e.message : "Failed to submit chapter"
          );
        }
        setPhase({ kind: "idle" });
      }
    },
    [navigate]
  );

  // Fires on the first completed detection batch, not on `ready` — the
  // reader opens on what is panelled so far and fills in the rest. That
  // moment is what `job_completed` times, because it is the end of the
  // wait as the user experiences it.
  const onOpenable = useCallback(
    (jobId: string) => {
      track("job_completed", {
        duration_ms: Date.now() - submittedAt.current,
        cached: false,
      });
      navigate(`/read/${jobId}`);
    },
    [navigate]
  );
  const onFailed = useCallback((err: JobError, jobId: string) => {
    track("job_failed", {
      duration_ms: Date.now() - submittedAt.current,
      code: err.code,
    });
    setPhase({ kind: "error", err, jobId });
  }, []);

  return (
    <div className="flex min-h-full flex-col">
      <HelpPanel onReplayTour={() => setTourActive(true)} />
      {tourActive && <HomeTour onClose={() => setTourActive(false)} />}
      <main className="grid flex-1 place-items-center px-4 py-8">
        {/* min-w-0: as a grid item this div defaults to min-width:auto,
            so one unwrappable line deep in the chapter list (truncated
            text is nowrap, and nowrap reports its full width during
            intrinsic sizing) would widen the whole page past a phone
            screen instead of truncating. */}
        <div className="w-full min-w-0 max-w-2xl space-y-8">
          <Brand tourActive={tourActive} />
          <Hero />
          {/* Once a chapter is in flight the search has served its
              purpose, and a 1000-row list above a progress bar buries
              the thing the user is actually waiting on. Collapse to a
              one-line summary of what is being processed. */}
          {phase.kind === "idle" ? (
            <MangaSearch onSelectChapter={submit} />
          ) : (
            selection && (
              <ActiveChapter
                selection={selection}
                onChange={() => {
                  setPhase({ kind: "idle" });
                  setSelection(null);
                }}
              />
            )
          )}
          {inlineError && (
            <p className="text-sm text-destructive">{inlineError}</p>
          )}
          {phase.kind === "running" && (
            <JobStatusCard
              jobId={phase.jobId}
              onOpenable={onOpenable}
              onFailed={onFailed}
            />
          )}
          {phase.kind === "error" && (
            <ErrorCard error={phase.err} jobId={phase.jobId} />
          )}
          <RecentChapters />
        </div>
      </main>
      <Footer />
    </div>
  );
}

/**
 * The collapsed stand-in for the search, shown while a chapter is being
 * prepared. Names what is in flight and offers the one action that still
 * makes sense — going back to pick something else.
 */
function ActiveChapter({
  selection,
  onChange,
}: {
  selection: ChapterSelection;
  onChange: () => void;
}) {
  return (
    <div className="flex items-center gap-3 rounded-lg border bg-card p-3">
      {selection.coverUrl ? (
        <img
          src={selection.coverUrl}
          alt=""
          className="h-14 w-10 shrink-0 rounded object-cover"
        />
      ) : (
        <div className="h-14 w-10 shrink-0 rounded bg-muted" />
      )}
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">{selection.seriesName}</p>
        <p className="truncate text-xs text-muted-foreground">
          {selection.chapterName}
          {selection.chapterNote ? ` · ${selection.chapterNote}` : ""}
        </p>
      </div>
      <button
        type="button"
        onClick={onChange}
        className="shrink-0 rounded-md border px-2 py-1 text-xs text-muted-foreground transition-colors hover:border-primary/60 hover:text-foreground"
      >
        Change
      </button>
    </div>
  );
}

/**
 * Logo + wordmark. Lives inside the centered column rather than a page
 * header, so it stays grouped with the hero and search instead of being
 * pinned to the top with a viewport of dead space below it. The logo is
 * the living mask (3D tilt + greetings); while the tour is on stage its
 * own mask does the talking, so this one steps out of the frame instead
 * of showing up doubled behind the dim layer.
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
        <span>Search</span>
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

function Footer() {
  return (
    <footer className="px-6 py-4 text-center text-xs text-muted-foreground/70">
      Panels and balloons detected automatically.
    </footer>
  );
}
