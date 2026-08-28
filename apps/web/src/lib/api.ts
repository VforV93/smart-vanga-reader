import { track } from "@/lib/analytics";
import type {
  ChapterSubmitResponse,
  CreateChapterRequest,
  JobStatus,
} from "@/types/api";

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

/**
 * Open a chapter: declare its pages, and learn which bytes are wanted.
 *
 * Nothing is uploaded here. The API answers with the subset of the
 * page hashes it does not already hold — everything else has been
 * panelled for somebody already — and those are what {@link uploadPage}
 * sends. 202 means a new job, 200 an existing one (a cache hit, a
 * chapter already in flight, or one being picked back up); both carry
 * the same body, so the caller does not need to tell them apart.
 */
export async function submitChapter(
  body: CreateChapterRequest
): Promise<ChapterSubmitResponse> {
  const r = await fetch("/chapters", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    await throwApiError(r, "Couldn't open this chapter.");
  }
  return (await r.json()) as ChapterSubmitResponse;
}

/**
 * Send one page's bytes, named by their own hash.
 *
 * The server re-hashes the body and refuses a mismatch, so the path is
 * a claim being checked rather than a label being trusted. Idempotent:
 * re-sending a page that already landed returns the current status,
 * which is what makes a retry safe after a response goes missing.
 */
export async function uploadPage(
  jobId: string,
  hash: string,
  bytes: Blob
): Promise<JobStatus> {
  const r = await fetch(`/chapters/${jobId}/pages/${hash}`, {
    method: "PUT",
    body: bytes,
  });
  if (!r.ok) {
    await throwApiError(r, "A page failed to send.");
  }
  return (await r.json()) as JobStatus;
}

/**
 * Whether the reader can be opened on this job yet.
 *
 * Detection runs in batches and republishes the manifest after each one,
 * so the chapter becomes readable at the *first* batch rather than the
 * last. Waiting for `ready` here would throw away the entire point of
 * batching: the reader fills in the remaining pages by itself.
 */
export function isOpenable(status: JobStatus): boolean {
  // The state check matters: a failed job keeps the batches it
  // published before dying (abandoned mid-detection is the common
  // case), so counting batches alone would send the reader to a
  // manifest route that answers 409 for failed jobs. A failed chapter
  // is re-opened by resubmitting, never by navigating to it.
  return (
    status.state === "ready" ||
    (status.state === "detecting" && (status.batches?.current ?? 0) > 0)
  );
}

export async function getJob(jobId: string): Promise<JobStatus> {
  const r = await fetch(`/jobs/${jobId}`);
  if (!r.ok) {
    await throwApiError(r, `GET /jobs/${jobId} failed`);
  }
  return (await r.json()) as JobStatus;
}
