import type {
  JobStatus,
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
    const body = await r.json().catch(() => null);
    const detail = body?.detail;
    if (detail && typeof detail === "object") {
      throw new ApiError(r.status, detail.code, detail.message ?? r.statusText);
    }
    throw new ApiError(r.status, undefined, `Search failed: ${r.statusText}`);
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
    const body = await r.json().catch(() => null);
    const detail = body?.detail;
    if (detail && typeof detail === "object") {
      throw new ApiError(r.status, detail.code, detail.message ?? r.statusText);
    }
    throw new ApiError(
      r.status,
      undefined,
      `Could not load chapters: ${r.statusText}`
    );
  }
  return (await r.json()) as TitleChaptersResponse;
}

export async function getJob(jobId: string): Promise<JobStatus> {
  const r = await fetch(`/jobs/${jobId}`);
  if (!r.ok) {
    throw new ApiError(r.status, undefined, `GET /jobs/${jobId} failed`);
  }
  return (await r.json()) as JobStatus;
}
