/**
 * The reader's personal control preferences, as the React app sees them.
 *
 * They belong to the reader (public/reader/reader.js owns the writing and
 * every default), but two things outside the iframe have to speak the
 * same language the user has chosen: the help panel's key/gesture legend,
 * and the mask's narration during the tutorial. The cookie is same-origin
 * and path-scoped to "/", so reading it here needs no round trip — the
 * tour then keeps up live via the "prefs" event on the embedding bridge.
 */

export type ReaderPrefs = {
  /** Forward is on the left: clicks, taps and scrolls all mirror. */
  invert: boolean;
  /** Swipes and scrolls run up-down instead of left-right. */
  vertical: boolean;
  /** In panel view a scroll steps panels rather than turning the page. */
  panelScroll: boolean;
};

const DEFAULT_READER_PREFS: ReaderPrefs = {
  invert: false,
  vertical: false,
  panelScroll: false,
};

const PREFS_COOKIE = "svr_reader_prefs";

/** Last-saved preferences, or the defaults for a reader who never opened
 *  the settings sheet (and for anyone whose cookie is unreadable). */
export function readReaderPrefs(): ReaderPrefs {
  const prefs = { ...DEFAULT_READER_PREFS };
  const hit = document.cookie
    .split("; ")
    .find((c) => c.startsWith(`${PREFS_COOKIE}=`));
  if (!hit) return prefs;
  try {
    const raw: unknown = JSON.parse(
      decodeURIComponent(hit.slice(PREFS_COOKIE.length + 1))
    );
    if (!raw || typeof raw !== "object") return prefs;
    for (const key of Object.keys(prefs) as (keyof ReaderPrefs)[]) {
      const value = (raw as Record<string, unknown>)[key];
      if (typeof value === "boolean") prefs[key] = value;
    }
  } catch {
    /* corrupt cookie — the defaults are what the reader will use too */
  }
  return prefs;
}

/** "left"/"right" for the side that moves the reader forward. */
export function forwardSide(prefs: ReaderPrefs): "left" | "right" {
  return prefs.invert ? "left" : "right";
}

export function backSide(prefs: ReaderPrefs): "left" | "right" {
  return prefs.invert ? "right" : "left";
}

/** The arrow key that moves forward. Inverting the controls swaps the
 *  arrows along with the sides, so the legend has to follow. */
export function forwardArrow(prefs: ReaderPrefs): "←" | "→" {
  return prefs.invert ? "←" : "→";
}

export function backArrow(prefs: ReaderPrefs): "←" | "→" {
  return prefs.invert ? "→" : "←";
}

/** How to describe the gesture that moves forward, e.g. "swipe up". */
export function forwardSwipe(prefs: ReaderPrefs): string {
  if (prefs.vertical) return prefs.invert ? "swipe down" : "swipe up";
  return prefs.invert ? "swipe right" : "swipe left";
}
