import { useEffect, useState } from "react";

import { track } from "@/lib/analytics";

/**
 * Wait this long after the last keystroke before asking the API.
 *
 * Set by MangaKatana, the slowest thing behind this box. That source
 * answers a request it considers too soon after the last one with an
 * empty body — measured at roughly 4s spacing, see the module docstring
 * in `svr/download/mangakatana/browse.py` — and each *distinct* query is
 * a cache miss, so a short debounce turns one word typed at ordinary
 * speed into several upstream scrapes in under a second. Observed in
 * production at 250ms: two searches 0.71s apart, the second answered
 * with a 503. Longer would throttle better still; this is the most that
 * stays invisible while typing.
 *
 * MangaPlus search reads an in-memory catalogue and pays none of that
 * cost, but shares the constant rather than parameterising a hook for
 * one number.
 */
const DEBOUNCE_MS = 600;

/** Below this, results are too broad to be useful. */
const MIN_QUERY_LENGTH = 2;

export interface SearchState<T> {
  titles: T[];
  loading: boolean;
  error: string | null;
  /** True before the user has typed enough to search. */
  idle: boolean;
}

/** A search endpoint's fetcher, as `lib/api` exposes them. */
type SearchFetcher<T> = (
  query: string,
  signal?: AbortSignal
) => Promise<{ titles: T[] }>;

/**
 * Debounced series search against one source.
 *
 * Each run owns an `AbortController` that the cleanup aborts, which does
 * double duty: it cancels the in-flight request when the query changes,
 * and it guarantees a stale response can never overwrite a newer one —
 * the classic out-of-order search bug.
 *
 * One call per source, each with its own state, so a source that is slow
 * or down neither blocks nor blanks the other's results.
 *
 * `source` names the backend for the `search_performed` event, which is
 * reported once per debounced query — the keystrokes that never became a
 * request are not searches.
 */
export function useDebouncedSearch<T>(
  query: string,
  fetcher: SearchFetcher<T>,
  errorFallback: string,
  source: string
): SearchState<T> {
  const [state, setState] = useState<SearchState<T>>({
    titles: [],
    loading: false,
    error: null,
    idle: true,
  });

  useEffect(() => {
    const trimmed = query.trim();
    if (trimmed.length < MIN_QUERY_LENGTH) {
      setState({ titles: [], loading: false, error: null, idle: true });
      return;
    }

    const controller = new AbortController();
    setState((s) => ({ ...s, loading: true, error: null, idle: false }));

    const timer = window.setTimeout(() => {
      // Length only — the query itself is what the user is reading, and
      // it is not ours to ship off.
      track("search_performed", { query_length: trimmed.length, source });
      fetcher(trimmed, controller.signal)
        .then((res) =>
          setState({
            titles: res.titles,
            loading: false,
            error: null,
            idle: false,
          })
        )
        .catch((e: unknown) => {
          // An abort is this hook working as intended, not a failure.
          if (e instanceof DOMException && e.name === "AbortError") return;
          setState({
            titles: [],
            loading: false,
            error: e instanceof Error ? e.message : errorFallback,
            idle: false,
          });
        });
    }, DEBOUNCE_MS);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, fetcher, errorFallback, source]);

  return state;
}
