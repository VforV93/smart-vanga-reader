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
 * Turn a failed response into an {@link ApiError}, preferring the API's
 * structured `{detail: {code, message}}` body over the bare status line.
 */
async function throwApiError(r: Response, fallback: string): Promise<never> {
  const body = await r.json().catch(() => null);
  const detail = body?.detail;
  if (detail && typeof detail === "object") {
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
    throw new ApiError(r.status, undefined, `GET /jobs/${jobId} failed`);
  }
  return (await r.json()) as JobStatus;
}
