import { track } from "@/lib/analytics";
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

/** Route shapes, in match order, for paths carrying a job id. */
const ROUTE_TEMPLATES: [RegExp, string][] = [
  [/^\/jobs\/[^/]+/, "/jobs/:id"],
  [/^\/chapters\/[^/]+/, "/chapters/:id"],
];

/**
 * Collapse a request URL to the route it hit — no query, no ids.
 *
 * A job id names one user's chapter, so which endpoint failed is the
 * part worth reporting, and it is all that is left after this.
 */
function routeTemplate(url: string): string {
  const path = new URL(url, window.location.origin).pathname;
  for (const [pattern, template] of ROUTE_TEMPLATES) {
    if (pattern.test(path)) return path.replace(pattern, template);
  }
  return path;
}

/**
 * Turn a failed response into an {@link ApiError}, preferring the API's
 * structured `{detail: {code, message}}` body over the bare status line.
 *
 * Every non-2xx response funnels through here, which makes it the one
 * place worth reporting API failures from. The response body itself
 * never leaves the browser — only the route, the status, and the API's
 * own error code.
 */
async function throwApiError(r: Response, fallback: string): Promise<never> {
  const body = await r.json().catch(() => null);
  const detail = body?.detail;
  const structured = detail && typeof detail === "object";
  track("api_error", {
    path: routeTemplate(r.url),
    status: r.status,
    code: structured ? detail.code : null,
  });
  if (structured) {
    throw new ApiError(r.status, detail.code, detail.message ?? r.statusText);
  }
  throw new ApiError(r.status, undefined, fallback);
}

/*
 * There is no submit call here any more. `POST /chapters` survives only
 * to answer 503 `ingestion_disabled`, and the upload flow that replaces
 * it will send a file rather than a URL, so the old `submitChapter(url)`
 * wrapper is gone rather than parked — git history has it if the shape
 * of the request is ever worth revisiting.
 */

export async function getJob(jobId: string): Promise<JobStatus> {
  const r = await fetch(`/jobs/${jobId}`);
  if (!r.ok) {
    await throwApiError(r, `GET /jobs/${jobId} failed`);
  }
  return (await r.json()) as JobStatus;
}
