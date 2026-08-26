import { AlertTriangle } from "lucide-react";

import { Card, CardContent } from "@/components/ui/card";
import type { JobError } from "@/types/api";

interface ErrorCardProps {
  error: JobError;
  jobId?: string;
}

/**
 * Renders a failed job. Per §4.9 the card offers no retry button —
 * the pipeline preserves failures on disk so the operator can diagnose
 * without wasting GPU time on a blind rerun.
 */
export function ErrorCard({ error, jobId }: ErrorCardProps) {
  return (
    <Card className="border-destructive/40 bg-destructive/5">
      <CardContent className="space-y-2 pt-6">
        <div className="flex items-center gap-2 text-destructive">
          <AlertTriangle className="h-4 w-4" />
          <span className="text-sm font-medium">
            {friendlyTitle(error.code)}
          </span>
        </div>
        <p className="text-sm text-muted-foreground">{error.message}</p>
        {jobId && (
          <p className="text-xs text-muted-foreground/70">
            Full trace: <code>data/jobs/{jobId}/error.log</code>
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function friendlyTitle(code: JobError["code"]): string {
  switch (code) {
    case "invalid_url":
      return "That isn't a chapter link we recognise";
    case "source_unreachable":
      return "Couldn't reach the chapter source";
    case "chapter_not_found":
      return "Chapter not found";
    case "download_failed":
      return "Download failed";
    case "detect_failed":
      return "Detection failed";
    case "interrupted":
      return "Server restarted mid-job";
    // Nearly unreachable by construction: the job is skipped precisely
    // because nobody was still watching it. Reached by a backgrounded
    // tab that reconnects its stream after the fact, so the copy stays
    // calm rather than error-shaped.
    case "abandoned":
      return "This chapter was closed before it was processed";
    case "internal":
      return "Something went wrong";
  }
}
