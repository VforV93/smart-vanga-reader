import type { JobStatus } from "@/types/api";

/**
 * Thin typed wrapper around the API. Throws {@link ApiError} on
 * non-2xx responses so callers can distinguish transport from domain
 * errors.
 */

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string | undefined,
    message: string
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function submitChapter(url: string): Promise<JobStatus> {
  const r = await fetch("/chapters", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  });
  if (!r.ok) {
    const body = await r.json().catch(() => null);
    const detail = body?.detail;
    if (detail && typeof detail === "object") {
      throw new ApiError(r.status, detail.code, detail.message ?? r.statusText);
    }
    throw new ApiError(r.status, undefined, `POST /chapters failed: ${r.statusText}`);
  }
  return (await r.json()) as JobStatus;
}

export async function getJob(jobId: string): Promise<JobStatus> {
  const r = await fetch(`/jobs/${jobId}`);
  if (!r.ok) {
    throw new ApiError(r.status, undefined, `GET /jobs/${jobId} failed`);
  }
  return (await r.json()) as JobStatus;
}
