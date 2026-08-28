/**
 * A Google token, got in the browser, spent in the browser.
 *
 * This is the file where §5.10's rule is most likely to be undone by
 * accident, so it is worth saying twice: the token below never leaves
 * this tab. It is not sent to Vanga's API, not written to localStorage,
 * not put in IndexedDB, and not held anywhere it could outlive the page.
 * Every request it authorises goes from the user's browser straight to
 * googleapis.com. A server-side proxy that fetched a file id on the
 * user's behalf would make Vanga the party doing the copying, which is
 * the fact pattern §4.10 records — so the token is deliberately kept
 * somewhere a server could never reach even if someone later wanted it
 * to.
 *
 * Keeping it in memory only costs a silent re-grant on every reload,
 * which is what `status()` on a Drive source is: an attempt to get a
 * token without showing anything, reported as "needs permission" when it
 * fails.
 */

/**
 * The OAuth client this build asks Google for tokens with.
 *
 * ==================================================================
 *  THIS IS A PLACEHOLDER. Vanga's owner has to paste their own client
 *  id here before Drive works at all — see `isDriveConfigured`, which
 *  makes the connect flow say so rather than letting Google answer a
 *  paste-a-link form with `invalid_client`.
 * ==================================================================
 *
 * A browser OAuth client id is a public value: it is in the page of
 * every site that uses one, and Google's own docs treat it as such. So
 * it sits in the source beside the PostHog key (`lib/analytics.ts`)
 * rather than in an env var, for the same reason — a build-time constant
 * that ships to the browser anyway gains nothing from the indirection.
 */
const GDRIVE_CLIENT_ID = "REPLACE_ME.apps.googleusercontent.com";

/**
 * How much of someone's Drive this asks for, and how they point at a
 * folder. The two go together and both are still open questions.
 *
 * What ships today: `drive.readonly` plus a folder link the user pastes.
 * The scope is broad — it can read every file in the Drive — but it is
 * the only scope under which a folder id typed into a box can be listed
 * at all, and listing a folder recursively is the whole feature.
 *
 * What may replace it: `drive.file` plus Google's Picker. `drive.file`
 * grants access only to files the user chose through the Picker, which
 * is far less to ask for and skips Google's verification review. The
 * unknown is whether picking a *folder* extends that grant to everything
 * underneath it, including subfolders — the answer decides whether a
 * library is one pick or one pick per series, and it has to be measured
 * before launch rather than reasoned about.
 *
 * Both are constants rather than branches so the experiment's outcome is
 * a two-line change: flip `FOLDER_ACQUISITION` and the connect flow
 * swaps the paste-a-link form for the Picker, flip `GDRIVE_SCOPE` and
 * the consent screen narrows. The Picker path is a stub today, on
 * purpose — building it before knowing whether its grant recurses would
 * be building the thing the experiment might rule out.
 */
export const GDRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly";

export const FOLDER_ACQUISITION: "link" | "picker" = "link";

const GIS_SRC = "https://accounts.google.com/gsi/client";

/** Treated as expired this long before it is, so a read never starts
 * with a token that dies mid-flight. */
const EXPIRY_MARGIN_MS = 60_000;

/** What Google's own default is, for a response that omits it. */
const DEFAULT_LIFETIME_S = 3600;

export const DRIVE_NOT_CONFIGURED =
  "This copy of Vanga hasn't been given a Google client id, so it can't talk to Drive yet.";

/**
 * Whether this build can talk to Google at all. False until the owner
 * replaces the placeholder above, and the connect flow checks it first
 * so the failure is a sentence rather than an OAuth error page.
 */
export function isDriveConfigured(): boolean {
  return !GDRIVE_CLIENT_ID.startsWith("REPLACE_ME");
}

/* ------------------------------------------------------------------ */
/* Google Identity Services, as much of it as is used                  */
/* ------------------------------------------------------------------ */

interface TokenResponse {
  access_token?: string;
  expires_in?: number | string;
  error?: string;
  error_description?: string;
}

interface TokenClient {
  requestAccessToken(overrides?: { prompt?: string }): void;
}

interface GoogleIdentity {
  accounts: {
    oauth2: {
      initTokenClient(config: {
        client_id: string;
        scope: string;
        callback: (response: TokenResponse) => void;
        error_callback?: (error: { type?: string; message?: string }) => void;
      }): TokenClient;
    };
  };
}

function identity(): GoogleIdentity | null {
  return (window as unknown as { google?: GoogleIdentity }).google ?? null;
}

let script: Promise<void> | null = null;

/**
 * Google's sign-in script, fetched the first time anyone needs a token.
 *
 * On demand rather than in `index.html` because most visits never touch
 * Drive: someone reading a file they dropped on the page should not pay
 * for a third-party script, or appear in Google's logs, to do it.
 */
function loadIdentityServices(): Promise<void> {
  script ??= new Promise<void>((resolve, reject) => {
    if (identity()) {
      resolve();
      return;
    }
    const tag = document.createElement("script");
    tag.src = GIS_SRC;
    tag.async = true;
    tag.defer = true;
    tag.onload = () => resolve();
    tag.onerror = () => {
      // Retried on the next attempt: a blocked or flaky load is not a
      // permanent fact about this page.
      script = null;
      tag.remove();
      reject(new Error("Google's sign-in script couldn't be loaded."));
    };
    document.head.append(tag);
  });
  return script;
}

/* ------------------------------------------------------------------ */
/* The token itself                                                    */
/* ------------------------------------------------------------------ */

let held: { value: string; expiresAt: number } | null = null;
let pending: Promise<string> | null = null;

export interface TokenRequest {
  /**
   * Show Google's account and consent screens if they are needed. Only
   * ever true on a path that started with a click: a browser blocks a
   * popup opened from anywhere else, and the user gets nothing but a
   * failure they did not ask for.
   */
  interactive?: boolean;
  /** Drop the token being held first. For a 401 on a token that should
   * still have been good — a revoked grant, a clock that drifted. */
  refresh?: boolean;
}

export async function getAccessToken(request: TokenRequest = {}): Promise<string> {
  if (!isDriveConfigured()) throw new Error(DRIVE_NOT_CONFIGURED);
  if (request.refresh) held = null;

  const current = held;
  if (current && current.expiresAt > Date.now() + EXPIRY_MARGIN_MS) {
    return current.value;
  }

  if (pending) {
    // Two screens can want Drive at the same moment — a cover grid and
    // the status chip above it. They wait on the one request rather than
    // opening two consent popups side by side.
    try {
      return await pending;
    } catch (err) {
      // A silent attempt that failed is not an answer for a caller that
      // came from a click, so that one falls through and asks properly.
      if (!request.interactive) throw err;
    }
  }

  const attempt = ask(request.interactive === true);
  pending = attempt;
  try {
    return await attempt;
  } finally {
    if (pending === attempt) pending = null;
  }
}

/** Forget the token this tab is holding. */
export function forgetAccessToken(): void {
  held = null;
}

async function ask(interactive: boolean): Promise<string> {
  await loadIdentityServices();
  const google = identity();
  if (!google) {
    throw new Error("Google's sign-in script loaded but didn't start.");
  }

  return new Promise<string>((resolve, reject) => {
    let settled = false;
    const client = google.accounts.oauth2.initTokenClient({
      client_id: GDRIVE_CLIENT_ID,
      scope: GDRIVE_SCOPE,
      callback: (response) => {
        if (settled) return;
        settled = true;
        if (!response.access_token) {
          reject(
            new Error(
              response.error_description ??
                response.error ??
                "Google didn't return a token."
            )
          );
          return;
        }
        const lifetime = Number(response.expires_in) || DEFAULT_LIFETIME_S;
        held = {
          value: response.access_token,
          expiresAt: Date.now() + lifetime * 1000,
        };
        resolve(response.access_token);
      },
      error_callback: (error) => {
        if (settled) return;
        settled = true;
        reject(
          new Error(
            error.message ??
              `Google's sign-in didn't finish (${error.type ?? "unknown"}).`
          )
        );
      },
    });

    // `prompt: ""` is the silent path: it answers out of the grant the
    // user already gave and fails rather than showing anything, which is
    // exactly what a status check wants. The interactive path passes no
    // prompt at all, so Google decides — an account chooser when there
    // are several, consent when it has not been given, nothing when the
    // grant is simply being renewed.
    client.requestAccessToken(interactive ? {} : { prompt: "" });
  });
}

/* ------------------------------------------------------------------ */
/* Pointing at a folder                                                */
/* ------------------------------------------------------------------ */

/**
 * A Drive id is 0-9 A-Z a-z `_` `-` and nothing else, which is what lets
 * one be dropped into a query string unescaped.
 */
const ID = /^[A-Za-z0-9_-]{10,}$/;

const FOLDER_PATH = /^\/drive(?:\/u\/\d+)?\/folders\/([A-Za-z0-9_-]{10,})$/;

/**
 * The folder id out of whatever the user pasted, or `null`.
 *
 * People paste four things: the address bar of an open folder, the same
 * with a `?usp=sharing` tail, the older `open?id=` share link, and
 * occasionally the bare id out of one of those. Everything else is
 * refused by returning `null` — including a link to a *file*, which is a
 * real paste and a wrong one, and which would otherwise be accepted here
 * and fail much later with an empty shelf.
 */
export function parseDriveFolderLink(url: string): string | null {
  const text = url.trim();
  if (!text) return null;
  if (ID.test(text)) return text;

  let parsed: URL;
  try {
    parsed = new URL(text);
  } catch {
    return null;
  }
  if (parsed.hostname !== "drive.google.com") return null;

  const path = FOLDER_PATH.exec(parsed.pathname);
  if (path) return path[1];

  if (parsed.pathname === "/open") {
    const id = parsed.searchParams.get("id") ?? "";
    return ID.test(id) ? id : null;
  }
  return null;
}

/**
 * Choose a folder through Google's Picker.
 *
 * Deliberately unbuilt: see `FOLDER_ACQUISITION` above. Flipping that
 * constant to `"picker"` is what brings this path into the connect flow,
 * and the work then is to load `https://apis.google.com/js/api.js`, open
 * a `DocsView` in folder-select mode, and return the chosen folder's id
 * and name here — plus, if `GDRIVE_SCOPE` narrows to `drive.file` at the
 * same time, whatever the recursion experiment says about listing
 * subfolders of a picked folder.
 */
export async function pickDriveFolder(): Promise<{ id: string; name: string }> {
  throw new Error(
    "Choosing a folder through Google's Picker isn't built yet. Paste the folder's link instead."
  );
}
