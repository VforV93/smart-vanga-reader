/**
 * First-visit tutorial state + the wire types of the reader's embedding
 * bridge (see "Embedding bridge" in public/reader/reader.js).
 *
 * The demo chapter is fully static: manifest + pages live under
 * public/demo/ — NOT public/tutorial/, which would collide with the
 * /tutorial route (nginx's `try_files $uri/` would match the directory
 * and 403 instead of falling back to the SPA). Works with no API and
 * no job either way.
 */

import type { ReaderPrefs } from "@/lib/reader-prefs";

export const TUTORIAL_MANIFEST_URL = "/demo/manifest.json";

const SEEN_KEY = "svr:tutorial-seen";
// The reader keys saved position on its manifest URL, so the demo
// chapter's progress is isolated under this exact key.
const PROGRESS_KEY = `svr:reader-progress:${TUTORIAL_MANIFEST_URL}`;

export function hasSeenTutorial(): boolean {
  try {
    return localStorage.getItem(SEEN_KEY) === "1";
  } catch {
    // Storage unavailable (private mode) — never loop the tour.
    return true;
  }
}

export function markTutorialSeen(): void {
  try {
    localStorage.setItem(SEEN_KEY, "1");
  } catch {
    /* quota / private mode — skip */
  }
}

/** The tour always starts the demo chapter from its first page. */
export function resetTutorialReaderProgress(): void {
  try {
    localStorage.removeItem(PROGRESS_KEY);
  } catch {
    /* quota / private mode — skip */
  }
}

/** Events the reader posts to its parent window. */
export type ReaderEvent =
  | { event: "ready"; pages: number }
  | { event: "reveal"; page: number; panel: number; text: number }
  | { event: "fullpage"; on: boolean }
  | { event: "settings"; open: boolean }
  | { event: "layer"; cls: string; on: boolean }
  // A page image that would not load. The reader is the only half that
  // finds out, and the embedding app is the only half that can offer a
  // way out of it, so it crosses the bridge.
  | { event: "missing"; page: string }
  // Sent once the reader boots and again on every change, so narration
  // that names a side or a gesture can follow the reader's own settings.
  | ({ event: "prefs" } & ReaderPrefs);

/** Commands the parent can post into the reader iframe. */
export type ReaderCommand =
  | { cmd: "fullpage" }
  | { cmd: "settings"; open?: boolean }
  // Phone-width disclosure holding the control preferences: the tour has
  // to be able to open what it is talking about.
  | { cmd: "advanced"; open: boolean };

export function sendReaderCommand(
  frame: HTMLIFrameElement | null,
  command: ReaderCommand
): void {
  frame?.contentWindow?.postMessage(
    { type: "svr-reader-cmd", ...command },
    window.location.origin
  );
}

/** Subscribe to reader events; returns the teardown for useEffect. */
export function onReaderEvent(handler: (e: ReaderEvent) => void): () => void {
  const listener = (e: MessageEvent) => {
    if (e.origin !== window.location.origin) return;
    const d = e.data as { type?: string } & ReaderEvent;
    if (!d || d.type !== "svr-reader") return;
    handler(d);
  };
  window.addEventListener("message", listener);
  return () => window.removeEventListener("message", listener);
}
