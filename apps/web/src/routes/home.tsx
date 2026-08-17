import { useCallback, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ErrorCard } from "@/components/error-card";
import { HelpPanel } from "@/components/help-panel";
import { JobStatusCard } from "@/components/job-status-card";
import { MangaSearch } from "@/components/manga-search";
import { RecentChapters } from "@/components/recent-chapters";
import { ApiError, submitChapter } from "@/lib/api";
import type { JobError } from "@/types/api";

type Phase =
  | { kind: "idle" }
  | { kind: "submitting" }
  | { kind: "running"; jobId: string }
  | { kind: "error"; err: JobError; jobId?: string };

export function HomePage() {
  const navigate = useNavigate();
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [inlineError, setInlineError] = useState<string | null>(null);

  const submit = useCallback(
    async (url: string) => {
      // `url` comes from a chapter row's `viewer_url`, so it is already
      // in the shape POST /chapters validates.
      setInlineError(null);
      setPhase({ kind: "submitting" });
      try {
        const status = await submitChapter(url);
        if (status.state === "ready") {
          // Cache-hit fast path — skip the status card entirely.
          navigate(`/read/${status.job_id}`);
          return;
        }
        if (status.state === "failed" && status.error) {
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
  // reader opens on what is panelled so far and fills in the rest.
  const onOpenable = useCallback(
    (jobId: string) => navigate(`/read/${jobId}`),
    [navigate]
  );
  const onFailed = useCallback(
    (err: JobError, jobId: string) =>
      setPhase({ kind: "error", err, jobId }),
    []
  );

  return (
    <div className="flex min-h-full flex-col">
      <HelpPanel />
      <Header />
      <main className="grid flex-1 place-items-center px-4">
        <div className="w-full max-w-2xl space-y-8">
          <Hero />
          <MangaSearch
            disabled={phase.kind === "submitting" || phase.kind === "running"}
            onSelectChapter={submit}
          />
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

function Header() {
  return (
    <header className="flex flex-col items-center gap-2 pt-8 pb-4">
      <img
        src="/logo.png"
        alt=""
        className="h-24 w-24 drop-shadow-sm"
        width={96}
        height={96}
      />
      <span className="text-sm font-semibold tracking-tight text-muted-foreground">
        Vanga - eManga Reader
      </span>
    </header>
  );
}

function Hero() {
  return (
    <div className="space-y-3 text-center">
      <div className="flex items-center justify-center gap-3 text-3xl font-bold tracking-tight sm:text-4xl">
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
      Series and chapters from MANGA Plus by SHUEISHA.
    </footer>
  );
}
