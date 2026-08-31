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
 * Keeping it in memory costs a re-grant on every reload, and the whole
 * shape of this file is about making that re-grant invisible and rare.
 * Two rules do it. Nothing here runs on page load — browsing a shelf out
 * of the catalogue needs no token, so a Drive source's status is derived
 * rather than probed (`gdrive.ts`), and the first token of a visit is
 * asked for at the moment bytes are actually wanted. And every request
 * carries `login_hint`, the account the grant was made under, so
 * Google's silent path can answer for someone signed into six accounts
 * at once instead of falling back to the chooser.
 *
 * When a silent request does fail, that is remembered for the visit
 * (`driveSignInNeeded`) and every later silent request is refused out of
 * hand. A shelf whose covers are all missing must not ask Google two
 * hundred times, and the answer to the first "no" is a Reconnect button,
 * not a retry.
 */

/**
 * The three Google values this build is compiled with.
 *
 * All three are public. A browser OAuth client id is in the page of
 * every site that uses one; a Picker developer key is an API key with no
 * secret in it — the kind of value protected by restricting where it may
 * be spent (an HTTP-referrer restriction in the Cloud console is worth
 * setting) rather than by being hidden; a project number is not a
 * credential at all. So they sit in the source
 * beside the PostHog key (`lib/analytics.ts`) rather than in env vars,
 * for the same reason — a build-time constant that ships to the browser
 * anyway gains nothing from the indirection, and `apps/web` has no env
 * plumbing to gain it with.
 *
 * A fork replaces all three with its own, from its own Google Cloud
 * project, and `isDriveConfigured` is what makes a build that hasn't say
 * so in a sentence rather than letting Google answer with
 * `invalid_client`. See `docs/deployment.md`.
 *
 * `GDRIVE_APP_ID` is the load-bearing odd one: it is the project number,
 * and it is what makes a Picker grant register against *this* app. A
 * Picker built without it opens and picks and grants nothing, which then
 * looks like a scope problem rather than a missing line.
 */
const GDRIVE_CLIENT_ID = "664397257227-psm6eiim7sep4qh4dqlnajb50hu94odv.apps.googleusercontent.com";

const GDRIVE_API_KEY = "AIzaSyBPp2YdJYhKurJKzUqUz5SMbvzWUtNQyHw";

const GDRIVE_APP_ID = "664397257227";

/**
 * How much of someone's Drive this asks for, and how they point at a
 * folder. The two go together, and as of 2026-08-30 they are answered.
 *
 * What ships: `drive.file` plus Google's Picker. `drive.file` is a
 * non-sensitive scope that grants access only to what the user picked,
 * so a public launch needs no verification review from Google, and a
 * user grants Vanga one folder rather than their whole Drive.
 *
 * That rested on one thing that had to be measured rather than reasoned
 * about: whether picking a *folder* extends the grant to everything
 * underneath it. It does. The experiment signed in under `drive.file`,
 * picked a folder through the Picker, listed the folder's children,
 * listed a *subfolder's* children, and made a ranged `alt=media` read of
 * a file two levels down — the last two are the load-bearing ones, and
 * they returned rows and a 206. A Vanga library is Series/Chapter, two
 * levels deep, so one pick is one library.
 *
 * What it replaced, and what these constants can restore: `drive.readonly`
 * plus a folder link the user pastes. That was right while the recursion
 * question was open — it is the only combination that can list a folder
 * whose id was merely typed at it — but the scope can read every file in
 * the Drive and is restricted, so shipping under it meant Google's
 * review. Both answers stayed constants rather than branches precisely
 * so this flip would be small, and the way back is the same two lines:
 * `parseDriveFolderLink` and the paste-a-link form are still here.
 */
export const GDRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file";

export const FOLDER_ACQUISITION: "link" | "picker" = "picker";

const GIS_SRC = "https://accounts.google.com/gsi/client";

const PICKER_SRC = "https://apis.google.com/js/api.js";

/** Treated as expired this long before it is, so a read never starts
 * with a token that dies mid-flight. */
const EXPIRY_MARGIN_MS = 60_000;

/** What Google's own default is, for a response that omits it. */
const DEFAULT_LIFETIME_S = 3600;

export const DRIVE_NOT_CONFIGURED =
  "This copy of Vanga hasn't been given its Google credentials, so it can't talk to Drive yet.";

/**
 * Whether this build can talk to Google at all. False while any of the
 * three constants above is still a placeholder, and the connect flow
 * checks it first so the failure is a sentence rather than an OAuth
 * error page or a Picker that grants nothing.
 */
export function isDriveConfigured(): boolean {
  return ![GDRIVE_CLIENT_ID, GDRIVE_API_KEY, GDRIVE_APP_ID].some((value) =>
    value.startsWith("REPLACE_ME")
  );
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
        login_hint?: string;
        callback: (response: TokenResponse) => void;
        error_callback?: (error: { type?: string; message?: string }) => void;
      }): TokenClient;
    };
  };
}

function identity(): GoogleIdentity | null {
  return (window as unknown as { google?: GoogleIdentity }).google ?? null;
}

const scripts = new Map<string, Promise<void>>();

/**
 * One of Google's scripts, fetched the first time anyone needs it.
 *
 * On demand rather than in `index.html` because most visits never touch
 * Drive: someone reading a file they dropped on the page should not pay
 * for two third-party scripts, or appear in Google's logs, to do it.
 */
function loadScript(src: string, ready: () => boolean, what: string): Promise<void> {
  const held = scripts.get(src);
  if (held) return held;

  const loading = new Promise<void>((resolve, reject) => {
    if (ready()) {
      resolve();
      return;
    }
    const tag = document.createElement("script");
    tag.src = src;
    tag.async = true;
    tag.defer = true;
    tag.onload = () => resolve();
    tag.onerror = () => {
      // Retried on the next attempt: a blocked or flaky load is not a
      // permanent fact about this page.
      scripts.delete(src);
      tag.remove();
      reject(new Error(`${what} couldn't be loaded.`));
    };
    document.head.append(tag);
  });
  scripts.set(src, loading);
  return loading;
}

function loadIdentityServices(): Promise<void> {
  return loadScript(GIS_SRC, () => identity() !== null, "Google's sign-in script");
}

/* ------------------------------------------------------------------ */
/* The token itself                                                    */
/* ------------------------------------------------------------------ */

let held: { value: string; expiresAt: number } | null = null;
let pending: Promise<string> | null = null;

/**
 * That a sign-in was asked for this visit and didn't happen.
 *
 * Set the moment any request for a token comes back empty — the grant
 * lapsed, the user closed the popup — and cleared by the next one that
 * succeeds. Two things read it: silent requests, which refuse rather
 * than ask again, and the shelf, which turns it into the chip that says
 * a folder needs signing back into.
 */
let signInNeeded = false;
const watchers = new Set<() => void>();

export function driveSignInNeeded(): boolean {
  return signInNeeded;
}

/**
 * Be told when that answer changes, because it changes underneath the
 * screen: a cover the grid asked for quietly is what usually discovers
 * the grant has lapsed, and the header above it has to notice.
 */
export function watchDriveAuth(listener: () => void): () => void {
  watchers.add(listener);
  return () => {
    watchers.delete(listener);
  };
}

function setSignInNeeded(needed: boolean): void {
  if (signInNeeded === needed) return;
  signInNeeded = needed;
  for (const listener of watchers) listener();
}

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
  /**
   * The account this folder was connected under, as its email address.
   *
   * This is what makes the silent path silent for someone signed into
   * more than one Google account. Without it, `prompt: ""` has no way to
   * choose between the sessions in the browser and falls back to showing
   * the chooser — which is a visible sign-in on every visit, and exactly
   * what a background request must never do. It is stored on the source
   * record, so it is only missing for a folder connected before the app
   * started asking who granted it (`gdrive.ts`).
   */
  hint?: string;
}

export async function getAccessToken(request: TokenRequest = {}): Promise<string> {
  if (!isDriveConfigured()) throw new Error(DRIVE_NOT_CONFIGURED);
  if (request.refresh) held = null;

  const current = held;
  if (current && current.expiresAt > Date.now() + EXPIRY_MARGIN_MS) {
    return current.value;
  }

  // A silent request after a sign-in that already failed is answered
  // from that failure. A grid of two hundred covers is two hundred
  // callers, and each one asking Google again would be a burst of
  // requests that can only fail the same way.
  if (!request.interactive && signInNeeded) {
    throw new Error("Google Drive needs you to sign in again.");
  }

  if (pending) {
    // A grid of covers is a screenful of callers wanting Drive in the
    // same moment. They wait on the one request rather than each opening
    // a sign-in of its own.
    try {
      return await pending;
    } catch (err) {
      // A silent attempt that failed is not an answer for a caller that
      // came from a click, so that one falls through and asks properly.
      if (!request.interactive) throw err;
    }
  }

  const attempt = ask(request.interactive === true, request.hint);
  pending = attempt;
  try {
    const value = await attempt;
    setSignInNeeded(false);
    return value;
  } catch (err) {
    // Every way this fails — a lapsed grant, a closed popup, a blocked
    // script — is answered by the same click, so they are one state.
    setSignInNeeded(true);
    throw err;
  } finally {
    if (pending === attempt) pending = null;
  }
}

/**
 * Throw away the token this tab is holding and treat the grant behind it
 * as gone.
 *
 * For the one failure a new token can't fix: Drive refusing a token that
 * was minted seconds ago, which is a grant withdrawn from somewhere else
 * rather than one that expired.
 */
export function forgetDriveGrant(): void {
  held = null;
  setSignInNeeded(true);
}

async function ask(interactive: boolean, hint?: string): Promise<string> {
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
      // Undefined rather than an empty string when there is none: GIS
      // reads the key's presence, and an empty hint is a hint at
      // nobody.
      login_hint: hint || undefined,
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
 * The folder id out of whatever the user pasted, or `null`. The `"link"`
 * acquisition path's parser, and dead while `FOLDER_ACQUISITION` is
 * `"picker"` — kept because that constant is the way back to
 * `drive.readonly` plus a pasted link if Google's Picker behaviour ever
 * changes, and a parser is the tedious half of that path.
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

/* ------------------------------------------------------------------ */
/* Google's Picker, as much of it as is used                           */
/* ------------------------------------------------------------------ */

interface PickerDoc {
  id?: string;
  name?: string;
}

interface PickerResult {
  action?: string;
  docs?: PickerDoc[];
}

interface DocsView {
  setIncludeFolders(include: boolean): DocsView;
  setSelectFolderEnabled(enabled: boolean): DocsView;
}

interface PickerBuilder {
  setOAuthToken(token: string): PickerBuilder;
  setDeveloperKey(key: string): PickerBuilder;
  setAppId(appId: string): PickerBuilder;
  addView(view: DocsView): PickerBuilder;
  setCallback(callback: (result: PickerResult) => void): PickerBuilder;
  build(): { setVisible(visible: boolean): void };
}

interface PickerApi {
  DocsView: new (viewId: string) => DocsView;
  ViewId: { FOLDERS: string };
  PickerBuilder: new () => PickerBuilder;
  Action: { PICKED: string; CANCEL: string };
}

interface Gapi {
  load(name: string, callback: () => void): void;
}

function gapi(): Gapi | null {
  return (window as unknown as { gapi?: Gapi }).gapi ?? null;
}

function pickerApi(): PickerApi | null {
  return (
    (window as unknown as { google?: { picker?: PickerApi } }).google?.picker ??
    null
  );
}

/**
 * The Picker library, in two loads: `api.js` first, then the `picker`
 * module out of it. `gapi.load` is idempotent and cheap once the module
 * is in, so only the script fetch is memoised.
 */
async function loadPicker(): Promise<PickerApi> {
  await loadScript(PICKER_SRC, () => gapi() !== null, "Google's file picker");
  const loader = gapi();
  if (!loader) throw new Error("Google's file picker loaded but didn't start.");
  await new Promise<void>((resolve) => loader.load("picker", resolve));
  const picker = pickerApi();
  if (!picker) throw new Error("Google's file picker loaded but didn't start.");
  return picker;
}

/**
 * Choose a folder through Google's Picker. `null` if the user closed it
 * without choosing, which is an answer and not a failure.
 *
 * This is the whole of what `drive.file` grants: the token gets nothing
 * until a Picker built with this app's id hands it a folder, and then it
 * gets that folder and everything under it (see `GDRIVE_SCOPE`). The
 * grant is registered with Google rather than with the token, so it
 * outlives this tab — a folder picked today is still readable by
 * tomorrow's token, and a reconnect is a sign-in, never a re-pick.
 *
 * Called straight from a click. The token comes first for that reason:
 * asking Google for it is the step that opens a popup, and it stands the
 * best chance while the click is still fresh. The Picker itself is an
 * overlay rather than a window, so the script load in front of it costs
 * nothing but time. This has the same transient-activation caveat every
 * path through this file has — a browser that has forgotten the gesture
 * by the time the sign-in script arrives blocks the popup, and the user
 * sees the failure and clicks again.
 */
export async function pickDriveFolder(): Promise<{ id: string; name: string } | null> {
  const token = await getAccessToken({ interactive: true });
  const picker = await loadPicker();

  return new Promise<{ id: string; name: string } | null>((resolve, reject) => {
    const view = new picker.DocsView(picker.ViewId.FOLDERS)
      .setIncludeFolders(true)
      .setSelectFolderEnabled(true);

    let settled = false;
    new picker.PickerBuilder()
      .setOAuthToken(token)
      .setDeveloperKey(GDRIVE_API_KEY)
      // Without this the Picker opens, picks, and grants nothing.
      .setAppId(GDRIVE_APP_ID)
      .addView(view)
      .setCallback((result) => {
        // The Picker also reports itself loaded and reports a resize.
        // Only the two ends of the exchange are answers.
        if (settled) return;
        if (result.action === picker.Action.CANCEL) {
          settled = true;
          resolve(null);
          return;
        }
        if (result.action !== picker.Action.PICKED) return;
        settled = true;
        const folder = result.docs?.[0];
        if (!folder?.id) {
          reject(new Error("Google's picker didn't say which folder you chose."));
          return;
        }
        resolve({ id: folder.id, name: folder.name ?? "Google Drive" });
      })
      .build()
      .setVisible(true);
  });
}
