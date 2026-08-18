import { track } from "@/lib/analytics";
import type {
  JobStatus,
  KatanaSearchResponse,
  KatanaTitleChaptersResponse,
  SearchResponse,
  TitleChaptersResponse,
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

/**
 * Route shapes, in match order, for paths carrying an id or a slug.
 *
 * The katana entry has to come first — otherwise `/titles/:id` claims
 * the literal "katana" segment and the slug survives into the event.
 */
const ROUTE_TEMPLATES: [RegExp, string][] = [
  [/^\/titles\/katana\/[^/]+/, "/titles/katana/:slug"],
  [/^\/titles\/[^/]+/, "/titles/:id"],
  [/^\/jobs\/[^/]+/, "/jobs/:id"],
  [/^\/chapters\/[^/]+/, "/chapters/:id"],
];

/**
 * Collapse a request URL to the route it hit — no query, no ids.
 *
 * Both halves of the URL name what the user was looking for: the search
 * term lives in the query string and a series slug in the path. Which
 * endpoint failed is the part worth reporting, and it is all that is
 * left after this.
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

export async function submitChapter(url: string): Promise<JobStatus> {
  const r = await fetch("/chapters", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  });
  if (!r.ok) {
    await throwApiError(r, `POST /chapters failed: ${r.statusText}`);
  }
  return (await r.json()) as JobStatus;
}

/**
 * Search MangaPlus series by title or author.
 *
 * `signal` lets a caller abort a request the user has already typed
 * past — without it, a slow early response can land after a later one
 * and overwrite fresher results.
 */
export async function searchTitles(
  query: string,
  signal?: AbortSignal
): Promise<SearchResponse> {
  const r = await fetch(`/search?q=${encodeURIComponent(query)}`, { signal });
  if (!r.ok) {
    await throwApiError(r, `Search failed: ${r.statusText}`);
  }
  return (await r.json()) as SearchResponse;
}

/** Every chapter of a series, each carrying the URL to submit. */
export async function getTitleChapters(
  titleId: number,
  signal?: AbortSignal
): Promise<TitleChaptersResponse> {
  const r = await fetch(`/titles/${titleId}/chapters`, { signal });
  if (!r.ok) {
    await throwApiError(r, `Could not load chapters: ${r.statusText}`);
  }
  return (await r.json()) as TitleChaptersResponse;
}

/**
 * Search MangaKatana series by name.
 *
 * Every call is a live scrape upstream — there is no local catalogue
 * behind this one — so a source outage surfaces as a 503 that the
 * caller is expected to show without taking the rest of the page down.
 */
export async function searchKatanaTitles(
  query: string,
  signal?: AbortSignal
): Promise<KatanaSearchResponse> {
  const r = await fetch(`/search/katana?q=${encodeURIComponent(query)}`, {
    signal,
  });
  if (!r.ok) {
    await throwApiError(r, `MangaKatana search failed: ${r.statusText}`);
  }
  return (await r.json()) as KatanaSearchResponse;
}

/**
 * Every chapter of a MangaKatana series, oldest first.
 *
 * The slug comes from a search result, but the site resolves series by
 * numeric id, so the response may carry a different one — use the slug
 * it returns rather than the one that was asked for.
 */
export async function getKatanaTitleChapters(
  slug: string,
  signal?: AbortSignal
): Promise<KatanaTitleChaptersResponse> {
  const r = await fetch(
    `/titles/katana/${encodeURIComponent(slug)}/chapters`,
    { signal }
  );
  if (!r.ok) {
    await throwApiError(r, `Could not load chapters: ${r.statusText}`);
  }
  return (await r.json()) as KatanaTitleChaptersResponse;
}

export async function getJob(jobId: string): Promise<JobStatus> {
  const r = await fetch(`/jobs/${jobId}`);
  if (!r.ok) {
    await throwApiError(r, `GET /jobs/${jobId} failed`);
  }
  return (await r.json()) as JobStatus;
}
