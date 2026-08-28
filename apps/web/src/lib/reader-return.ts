/**
 * Where the reader's corner chip goes.
 *
 * The chip used to be "Home" everywhere, which is right for a chapter
 * opened off a file picker and wrong for one opened off a shelf: three
 * clicks into a series, the way out landed on the front page and the
 * series had to be found again. So whoever navigates to the reader says
 * where they navigated from, and the chip goes back there.
 *
 * Router state and not a query param, because it is a hint and not part
 * of the chapter's address: a `/read/:jobId` link shared or bookmarked
 * carries no state, and the reader works out its own way back from the
 * catalogue instead (`findChapterByJob`).
 */
export interface ReaderReturn {
  /** The path the reader was opened from. */
  from: string;
}

/** The chip's target and its word, for a path someone came from. */
export function backTo(from: string | null): { to: string; label: string } {
  return from && from.startsWith("/library")
    ? { to: from, label: "Back" }
    : { to: "/", label: "Home" };
}
