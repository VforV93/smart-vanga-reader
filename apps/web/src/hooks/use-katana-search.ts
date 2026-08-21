import { useEffect, useState } from "react";

import {
  useDebouncedSearch,
  type SearchState,
} from "@/hooks/use-debounced-search";
import { ApiError, searchKatanaTitles } from "@/lib/api";
import type { KatanaSearchResponse, KatanaTitleSummary } from "@/types/api";

export type KatanaSearchState = SearchState<KatanaTitleSummary>;

/**
 * How long to leave the source alone after it turned a search away.
 *
 * Typing fast puts several searches through the source's throttle, and
 * the ones it refuses are usually the intermediate queries — but the
 * refusal lands on whichever query was unlucky, including the one the
 * user actually meant. The response carries `Retry-After: 10`; this is
 * shorter on purpose, because the throttle is per-burst rather than a
 * cooldown, and a user waiting on results is watching a spinner.
 */
const THROTTLE_RETRY_DELAY_MS = 5000;

/** Retries per search, after which the failure is the answer. */
const MAX_THROTTLE_RETRIES = 2;

/**
 * How long to wait before asking again for a result set that came back
 * without authors.
 *
 * MangaKatana's search page names no author, so the API answers from it
 * immediately and then queries the source's search-suggestion endpoint
 * once behind its throttle — after a 4.5s lull in requests — filling the
 * top results' authors into its cache. Comfortably past the ~5s that
 * takes in the quiet case: being early costs another whole wait, being
 * late costs nothing.
 */
const ENRICH_DELAY_MS = 7000;

/**
 * And how long to wait before the second and last attempt.
 *
 * The API fills authors after a lull in traffic rather than after a fixed
 * delay, so a user still typing keeps pushing the lookup back and the
 * first attempt can arrive before there was anything to collect. This
 * covers that; two attempts is where it stops, because a third would be
 * polling a list the reader has long since finished reading.
 */
const RETRY_DELAY_MS = 8000;

/** Attempts per result set, after which the cards keep what they have. */
const MAX_ATTEMPTS = 2;

/**
 * Debounced MangaKatana search, asked again — up to twice — while the
 * answer is still missing authors.
 *
 * Separate state from {@link useTitleSearch} on purpose: MangaKatana is
 * a live scrape with no catalogue behind it, so it fails on its own
 * schedule and must not take the MangaPlus results down with it.
 *
 * The second request is silent — no spinner, no error, no reordering.
 * It improves a list the user is already reading, so its failure mode is
 * simply that the cards keep the line they have.
 *
 * The first request is patient in the other direction: a search the
 * source throttled is retried by {@link searchThroughThrottle} before it
 * is ever called a failure. The author refetches below do not go through
 * that — being throttled out of one of them is what the *second* attempt
 * is for, and stacking the two waits would only make a late list later.
 */
export function useKatanaSearch(query: string): KatanaSearchState {
  const base = useDebouncedSearch(
    query,
    searchThroughThrottle,
    "MangaKatana search failed",
    "mangakatana"
  );

  // Tied to the exact array it enriches, so one search's results can
  // never be painted over the next's: a new response is a new array, and
  // this falls back to it until its own refetch lands.
  const [enriched, setEnriched] = useState<{
    of: KatanaTitleSummary[];
    titles: KatanaTitleSummary[];
    attempts: number;
  } | null>(null);

  const { titles, loading } = base;

  // What the grid is showing, and how many attempts it took — both fall
  // back to the raw response the moment a newer search replaces it.
  const applies = enriched !== null && enriched.of === titles;
  const shown = applies ? enriched.titles : titles;
  const attempts = applies ? enriched.attempts : 0;

  useEffect(() => {
    // While loading, `titles` still holds the *previous* query's results
    // — refetching then would ask for one query and merge into another.
    if (loading) return;
    if (attempts >= MAX_ATTEMPTS) return;
    if (!shown.some((t) => !t.author)) return;

    const controller = new AbortController();
    const timer = window.setTimeout(
      () => {
        searchKatanaTitles(query.trim(), controller.signal)
          .then((res) =>
            setEnriched({
              of: titles,
              // Merge into what is on screen, not the original response,
              // so a second attempt can only add to the first.
              titles: merge(shown, res),
              attempts: attempts + 1,
            })
          )
          // Deliberately silent, abort included: nothing here is worth
          // interrupting a list the user is already looking at.
          .catch(() => {});
      },
      attempts === 0 ? ENRICH_DELAY_MS : RETRY_DELAY_MS
    );

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
    // An attempt changes `shown` and `attempts`, which schedules the next
    // one — and the cap ends it. Bounded retry, never a poll.
  }, [query, titles, shown, attempts, loading]);

  return applies ? { ...base, titles: shown } : base;
}

/**
 * Search, waiting the throttle out rather than reporting it.
 *
 * Wrapping the fetcher rather than the hook is what keeps this quiet:
 * the retries happen inside the promise {@link useDebouncedSearch} is
 * already waiting on, so a throttled search is still a *pending* search
 * — it spins, it does not flash an error, and when it finally lands it
 * lands through the ordinary path, with the ordinary author refetch
 * following it. Cancellation is likewise the one already in place: this
 * is handed the hook's `AbortSignal`, so a changed query or an unmount
 * cuts the wait short as surely as it cuts a request.
 *
 * Module scope on purpose — the hook re-runs its search whenever the
 * fetcher's identity changes, which a function rebuilt per render would
 * do forever.
 */
async function searchThroughThrottle(
  query: string,
  signal?: AbortSignal
): Promise<KatanaSearchResponse> {
  for (let retries = 0; ; retries++) {
    try {
      return await searchKatanaTitles(query, signal);
    } catch (e: unknown) {
      if (retries >= MAX_THROTTLE_RETRIES || !isThrottled(e)) throw e;
      await sleep(THROTTLE_RETRY_DELAY_MS, signal);
    }
  }
}

/**
 * The source turned us away — as opposed to the API being down, the
 * query being bad, or the user having typed past this search.
 */
function isThrottled(e: unknown): boolean {
  return e instanceof ApiError && e.code === "source_unreachable";
}

/** `setTimeout` that an abort cuts short, the way a request would be. */
function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(signal!.reason);
    };
    const timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Take the refetch's richer entries, in the order the grid already has.
 *
 * Nothing here changes that order: cards are keyed by slug and the user
 * may already be reaching for one, so a title the refetch dropped stays
 * put and one it added is ignored.
 */
function merge(
  current: KatanaTitleSummary[],
  refetched: { titles: KatanaTitleSummary[] }
): KatanaTitleSummary[] {
  const bySlug = new Map(refetched.titles.map((t) => [t.slug, t]));
  return current.map((title) => bySlug.get(title.slug) ?? title);
}
