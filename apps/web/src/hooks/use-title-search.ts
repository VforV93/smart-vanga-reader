import {
  useDebouncedSearch,
  type SearchState,
} from "@/hooks/use-debounced-search";
import { searchTitles } from "@/lib/api";
import type { TitleSummary } from "@/types/api";

export type TitleSearchState = SearchState<TitleSummary>;

/** Debounced MangaPlus search — the local catalogue first, then upstream. */
export function useTitleSearch(query: string): TitleSearchState {
  return useDebouncedSearch(query, searchTitles, "Search failed", "mangaplus");
}
