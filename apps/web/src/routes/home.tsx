import { BookOpen } from "lucide-react";
import { useCallback, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ErrorCard } from "@/components/error-card";
import { JobStatusCard } from "@/components/job-status-card";
import { UrlForm } from "@/components/url-form";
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

  const onReady = useCallback(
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
      <Header />
      <main className="grid flex-1 place-items-center px-4">
        <div className="w-full max-w-2xl space-y-8">
          <Hero />
          <UrlForm
            disabled={phase.kind === "submitting" || phase.kind === "running"}
            error={inlineError}
            onSubmit={submit}
          />
          {phase.kind === "running" && (
            <JobStatusCard
              jobId={phase.jobId}
              onReady={onReady}
              onFailed={onFailed}
            />
          )}
          {phase.kind === "error" && (
            <ErrorCard error={phase.err} jobId={phase.jobId} />
          )}
        </div>
      </main>
      <Footer />
    </div>
  );
}

function Header() {
  return (
    <header className="flex items-center gap-2 px-6 py-4">
      <BookOpen className="h-5 w-5 text-primary" />
      <span className="text-sm font-semibold tracking-tight">
        Smart Vanga Reader
      </span>
    </header>
  );
}

function Hero() {
  return (
    <div className="space-y-2 text-center">
      <h1 className="text-3xl font-semibold tracking-tight">
        Paste a MangaKatana chapter
      </h1>
      <p className="text-sm text-muted-foreground">
        The reader downloads the pages, detects panels, and opens a
        panel-by-panel view — no manual setup.
      </p>
    </div>
  );
}

function Footer() {
  return (
    <footer className="px-6 py-4 text-center text-xs text-muted-foreground/70">
      Reader supports mangakatana.com chapter URLs only.
    </footer>
  );
}
