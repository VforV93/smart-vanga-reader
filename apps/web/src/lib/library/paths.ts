/**
 * The path arithmetic every provider does, in one place.
 *
 * A library key is the path from the source root down, "/"-joined and
 * NFC-normalised. The normalisation is the part that matters: macOS
 * stores "Bokurano" with a combining ring and Drive stores the same
 * folder pre-composed, so without it the same shelf read through two
 * providers would produce two catalogues that never line up.
 */

/** A single name (no separators) as it will appear in a key. */
export function normaliseName(name: string): string {
  return name.normalize("NFC");
}

/** Root-relative key from the segments walked to reach something. */
export function joinPath(...segments: string[]): string {
  return segments
    .filter((segment) => segment.length > 0)
    .join("/")
    .normalize("NFC");
}

/**
 * The segments of a key, for walking back down a directory tree.
 * Normalised on the way out, so a path that reached us decomposed still
 * matches the composed names a listing produced.
 */
export function splitPath(path: string): string[] {
  return path
    .split("/")
    .filter((segment) => segment.length > 0)
    .map(normaliseName);
}

export function basename(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

/** Lowercase, with the dot: `.cbz`. Empty for a name without one. */
export function suffix(path: string): string {
  const name = basename(path);
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot).toLowerCase() : "";
}
