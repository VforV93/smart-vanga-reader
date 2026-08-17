import { useEffect, useState } from "react";

import { searchTitles } from "@/lib/api";
import type { TitleSummary } from "@/types/api";

/** Wait this long after the last keystroke before asking the API. */
const DEBOUNCE_MS = 250;

/** Below this, results are too broad to be useful. */
const MIN_QUERY_LENGTH = 2;

export interface TitleSearchState {
  titles: TitleSummary[];
  loading: boolean;
  error: string | null;
  /** True before the user has typed enough to search. */
  idle: boolean;
}

/**
 * Debounced series search.
 *
 * Each run owns an `AbortController` that the cleanup aborts, which does
 * double duty: it cancels the in-flight request when the query changes,
 * and it guarantees a stale response can never overwrite a newer one —
 * the classic out-of-order search bug.
 */
export function useTitleSearch(query: string): TitleSearchState {
  const [state, setState] = useState<TitleSearchState>({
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
      searchTitles(trimmed, controller.signal)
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
            error: e instanceof Error ? e.message : "Search failed",
            idle: false,
          });
        });
    }, DEBOUNCE_MS);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query]);

  return state;
}
