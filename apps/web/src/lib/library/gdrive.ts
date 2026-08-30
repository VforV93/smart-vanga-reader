/**
 * A folder in someone's Google Drive, read from their browser.
 *
 * Every request in this file goes from the user's tab to
 * googleapis.com, signed with the user's own token (`gdrive-auth.ts`).
 * Vanga's API is not in the path and must never be put in it: §5.10 has
 * the whole argument, and the short version is that a route which
 * fetched a file id on the user's instruction would make Vanga the party
 * doing the copying. If a source cannot be reached from the browser, the
 * answer is that Vanga does not support it.
 *
 * Drive addresses files by id and the catalogue keys them by path, so
 * the work here that the local provider does not have is holding those
 * two together. A path is built from names on the way down — NFC and
 * "/"-joined like every other provider's — and turned back into an id by
 * listing each folder along it. That resolution is memoised per source
 * for the life of the tab, which is what keeps it cheap: a shelf is two
 * levels deep, so a cold lookup is at most two listings and a warm one
 * is none.
 *
 * Nothing about that mapping is persisted, and the reason is worth
 * writing down because storing it looks like the obvious optimisation.
 * The map would save exactly one listing of the root per session — every
 * deeper lookup needs its parent listed anyway, to know the file is
 * still there and how big it is — while costing a copy of the shelf in
 * the source record, a second thing to keep in step with the catalogue,
 * and a class of bug where a file moved in Drive resolves to a stale id.
 * A walk that is always right beats a cache that is usually right and
 * saves one request.
 */

import type { Bytes, ByteSource } from "@/lib/byte-source";
import {
  driveSignInNeeded,
  forgetDriveGrant,
  getAccessToken,
  isDriveConfigured,
} from "@/lib/library/gdrive-auth";
import { getSource, putSource, type SourceRecord } from "@/lib/library/db";
import {
  findSeriesCover,
  isArchiveName,
  isImageName,
  isJunk,
  naturalCompare,
} from "@/lib/library/komga";
import { joinPath, normaliseName, splitPath } from "@/lib/library/paths";
import {
  SourceUnavailableError,
  type ChapterEntry,
  type ConnectedSource,
  type SeriesEntry,
  type SourceCapabilities,
} from "@/lib/library/types";

const FILES = "https://www.googleapis.com/drive/v3/files";

const ABOUT = "https://www.googleapis.com/drive/v3/about";

const FOLDER_MIME = "application/vnd.google-apps.folder";

/** Docs, Sheets, shortcuts: things with no bytes to read. */
const NATIVE_PREFIX = "application/vnd.google-apps.";

/** The most Drive will return in one page, so a shelf of a few hundred
 * series is one request rather than four. */
const PAGE_SIZE = 1000;

/** One retry, after this long, for the failures that are about the
 * moment rather than the file: a rate limit, a 500, a dropped socket. */
const BACKOFF_MS = 700;

const CAPABILITIES: SourceCapabilities = {
  // The folder id is in the source record, so the shelf comes back after
  // a reload. The token does not, which is the same shape as the local
  // provider's handle: persistent, and still a click away from readable.
  persistent: true,
  needsGesture: true,
  ranged: true,
};

export interface GDriveConfig {
  /** The folder the user connected, as its Drive id. */
  folderId: string;
  /**
   * The Google account the grant was made under, as its email address,
   * or `null` for a folder connected before this was recorded.
   *
   * Stored for one reason: it is the `login_hint` every token request
   * for this folder carries, and without it Google's silent path has to
   * guess which of the browser's sessions to answer for and shows the
   * account chooser instead. That turned "quietly renew the token" into
   * "sign in again, visibly, every visit" for anyone signed into more
   * than one account.
   *
   * It is an email address the user has already told Google is theirs,
   * kept beside the folder id in the same local database, and it goes
   * nowhere near Vanga's API — the same boundary the token itself sits
   * behind, minus the part that could be spent.
   */
  account: string | null;
}

export function gdriveConfig(record: SourceRecord): GDriveConfig {
  const { folderId, account } = record.config;
  return {
    folderId: typeof folderId === "string" ? folderId : "",
    account: typeof account === "string" && account ? account : null,
  };
}

/* ------------------------------------------------------------------ */
/* Talking to Drive                                                    */
/* ------------------------------------------------------------------ */

/** One thing in a Drive folder, in the terms the catalogue thinks in. */
export interface DriveEntry {
  id: string;
  /** NFC, because it becomes part of a catalogue key. */
  name: string;
  folder: boolean;
  /** Bytes, or 0 for a folder — Drive gives folders no size. */
  size: number;
  mtime: number;
}

/**
 * A token, on demand. `refresh` throws away the one being held first,
 * which is what a 401 on a token that should still have been good means:
 * a grant revoked from another tab, or a clock that drifted.
 */
export type TokenGetter = (refresh?: boolean) => Promise<string>;

export interface DriveApi {
  children(folderId: string): Promise<DriveEntry[]>;
  entry(fileId: string): Promise<DriveEntry>;
  /** Absolute byte range [start, end), whole file when omitted. */
  read(fileId: string, start?: number, end?: number): Promise<Bytes>;
}

/**
 * The three requests this provider makes, with the retries that make
 * them survive a flaky minute.
 *
 * Exported with its token getter as an argument rather than reaching for
 * `gdrive-auth` itself, because the retry rules — one silent re-grant on
 * a 401, one backoff on a rate limit, then give up — are the part worth
 * being able to exercise without a browser or a Google account.
 */
export function driveApi(token: TokenGetter): DriveApi {
  return {
    async children(folderId) {
      const entries: DriveEntry[] = [];
      let page: string | undefined;
      do {
        const url = new URL(FILES);
        // A Drive id is `[A-Za-z0-9_-]` and nothing else — every id here
        // came from Google, either from the Picker or from a listing —
        // so it can go into the query unescaped without the quoting
        // question arising.
        url.searchParams.set("q", `'${folderId}' in parents and trashed=false`);
        url.searchParams.set(
          "fields",
          "nextPageToken,files(id,name,mimeType,size,modifiedTime)"
        );
        url.searchParams.set("pageSize", String(PAGE_SIZE));
        url.searchParams.set("supportsAllDrives", "true");
        url.searchParams.set("includeItemsFromAllDrives", "true");
        if (page) url.searchParams.set("pageToken", page);

        const body = await json(await send(token, url.toString()), "That folder");
        for (const file of asArray(body.files)) {
          const entry = toEntry(file);
          if (entry) entries.push(entry);
        }
        page = typeof body.nextPageToken === "string" ? body.nextPageToken : undefined;
      } while (page);
      return entries;
    },

    async entry(fileId) {
      const url = new URL(`${FILES}/${encodeURIComponent(fileId)}`);
      url.searchParams.set("fields", "id,name,mimeType,size,modifiedTime");
      url.searchParams.set("supportsAllDrives", "true");
      const entry = toEntry(await json(await send(token, url.toString()), "That folder"));
      if (!entry) throw new Error("Google Drive answered with something unreadable.");
      return entry;
    },

    async read(fileId, start, end) {
      const url = new URL(`${FILES}/${encodeURIComponent(fileId)}`);
      url.searchParams.set("alt", "media");
      url.searchParams.set("supportsAllDrives", "true");

      const ranged = start !== undefined || end !== undefined;
      const from = start ?? 0;
      const headers: Record<string, string> = {};
      // HTTP ranges are inclusive at both ends; ours are half-open.
      if (ranged) {
        headers.Range =
          end === undefined ? `bytes=${from}-` : `bytes=${from}-${end - 1}`;
      }

      const response = await send(token, url.toString(), headers);
      if (!response.ok) throw driveError(response.status, "That file");
      const bytes = new Uint8Array(await response.arrayBuffer());
      // A cache or a proxy that ignored the Range header answers 200
      // with the whole file, and handing that back as if it were the
      // slice asked for would corrupt every zip read on top of it.
      if (ranged && response.status !== 206) {
        return bytes.slice(from, end) as Bytes;
      }
      return bytes;
    },
  };
}

async function send(
  token: TokenGetter,
  url: string,
  headers: Record<string, string> = {}
): Promise<Response> {
  let refreshed = false;
  let waited = false;

  for (;;) {
    let bearer: string;
    try {
      bearer = await token(refreshed);
    } catch {
      throw new SourceUnavailableError(
        "needs-permission",
        "Google Drive needs you to sign in again before Vanga can read this folder."
      );
    }

    let response: Response;
    try {
      response = await fetch(url, {
        headers: { ...headers, Authorization: `Bearer ${bearer}` },
      });
    } catch {
      if (waited) {
        throw new SourceUnavailableError(
          "disconnected",
          "Google Drive couldn't be reached. Check your connection and try again."
        );
      }
      waited = true;
      await sleep(BACKOFF_MS);
      continue;
    }

    // The token expired, or the grant was withdrawn from another tab.
    // One silent re-grant, then the caller is told to sign in.
    if (response.status === 401 && !refreshed) {
      refreshed = true;
      continue;
    }
    // Drive answers 403 for its own rate limits as well as for a file
    // the grant doesn't cover, and the two are only told apart by
    // trying: a rate limit passes on the second attempt and a refusal
    // doesn't.
    if (retryable(response.status) && !waited) {
      waited = true;
      await sleep(BACKOFF_MS);
      continue;
    }
    // A 401 on a token minted seconds ago is a grant that was withdrawn
    // rather than one that expired, and no amount of re-minting fixes
    // it. Said out loud so the shelf offers the sign-in that does.
    if (response.status === 401) forgetDriveGrant();
    return response;
  }
}

function retryable(status: number): boolean {
  return status === 403 || status === 429 || status >= 500;
}

async function json(
  response: Response,
  what: string
): Promise<Record<string, unknown>> {
  if (!response.ok) throw driveError(response.status, what);
  const body: unknown = await response.json();
  return typeof body === "object" && body !== null
    ? (body as Record<string, unknown>)
    : {};
}

/**
 * What a status means to a shelf.
 *
 * A refusal that survives the retry is about the grant, so it offers to
 * sign in again; a 404 is about this one file and is left as an ordinary
 * error, the way a local file that moved is; anything else is Drive not
 * answering, which no button here fixes but a minute usually does.
 */
function driveError(status: number, what: string): Error {
  if (status === 401 || status === 403) {
    return new SourceUnavailableError(
      "needs-permission",
      "Google wouldn't allow that read. Sign in again, or check the folder is still shared with the account you connected."
    );
  }
  if (status === 404) {
    return new Error(`${what} isn't in this Drive folder any more.`);
  }
  return new SourceUnavailableError(
    "disconnected",
    `Google Drive answered ${status}. It's usually worth trying again in a moment.`
  );
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function asArray(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? (value as Record<string, unknown>[]) : [];
}

/**
 * A `files.list` row as an entry, or `null` for the rows a shelf has no
 * use for: anything without an id or a name, and Google's own document
 * types — a Doc, a Sheet, a shortcut — which have no bytes to read.
 */
function toEntry(file: Record<string, unknown>): DriveEntry | null {
  const id = file.id;
  const name = file.name;
  const mimeType = typeof file.mimeType === "string" ? file.mimeType : "";
  if (typeof id !== "string" || typeof name !== "string") return null;
  const folder = mimeType === FOLDER_MIME;
  if (!folder && mimeType.startsWith(NATIVE_PREFIX)) return null;
  return {
    id,
    name: normaliseName(name),
    folder,
    // `size` arrives as a string, and folders have none at all.
    size: folder ? 0 : Number(file.size ?? 0) || 0,
    mtime:
      typeof file.modifiedTime === "string"
        ? (Date.parse(file.modifiedTime) || 0)
        : 0,
  };
}

/* ------------------------------------------------------------------ */
/* Who granted this                                                    */
/* ------------------------------------------------------------------ */

/**
 * Which Google account a token belongs to, as its email address.
 *
 * `about.get` answers this under `drive.file` — it is the one thing
 * Google will tell a non-sensitive scope about the person behind it, and
 * it costs one request at the moment a folder is connected rather than a
 * second OAuth scope for a profile this app has no other use for.
 *
 * Best-effort, and `null` on anything unexpected: what it feeds is a
 * hint, and the cost of not having one is a chooser the user sees once.
 */
async function driveAccount(token: string): Promise<string | null> {
  try {
    const url = new URL(ABOUT);
    url.searchParams.set("fields", "user(emailAddress)");
    const response = await fetch(url.toString(), {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) return null;
    const body = (await response.json()) as { user?: { emailAddress?: unknown } };
    const email = body.user?.emailAddress;
    return typeof email === "string" && email ? email : null;
  } catch {
    return null;
  }
}

/**
 * Hints learned during this visit, so a folder connected before the app
 * recorded them starts using its own from the first successful token
 * rather than from the next reload.
 *
 * Module-level for the same reason the listings below are: the provider
 * is rebuilt on every render that needs one, so anything held on the
 * instance would be learned and thrown away in the same breath.
 */
const hints = new Map<string, string>();

function hintFor(record: SourceRecord): string | undefined {
  return hints.get(record.id) ?? gdriveConfig(record).account ?? undefined;
}

/** Source ids with a lookup in flight, so a grid of covers asks once. */
const naming = new Set<string>();

/**
 * Record who granted this folder, if it isn't recorded already.
 *
 * Fired off beside a successful token rather than awaited on the read
 * path: nothing waits on the answer, and what it buys is the *next*
 * silent request being silent.
 */
async function rememberAccount(record: SourceRecord, token: string): Promise<void> {
  if (hintFor(record) || naming.has(record.id)) return;
  naming.add(record.id);
  try {
    const account = await driveAccount(token);
    if (!account) return;
    hints.set(record.id, account);
    // Re-read rather than writing the record in hand: this one is a copy
    // held by whichever screen built the provider, and a scan may have
    // moved `lastScan` on the stored row since.
    const stored = await getSource(record.id);
    if (!stored) return;
    await putSource({ ...stored, config: { ...stored.config, account } });
  } catch {
    // The catalogue is a cache and a hint is an optimisation. Losing it
    // costs an account chooser, once.
  } finally {
    naming.delete(record.id);
  }
}

/* ------------------------------------------------------------------ */
/* The session's listings                                              */
/* ------------------------------------------------------------------ */

/**
 * How many folder listings one source keeps. Generous enough that a
 * whole scan stays warm — every series folder is listed once for its
 * chapters and read again for its cover — and bounded so a shelf of tens
 * of thousands of folders can't fill the tab with listings nobody will
 * look at again.
 */
const MAX_LISTINGS = 1024;

interface Session {
  listings: Map<string, DriveEntry[]>;
  /** Folder path from the root down, to the Drive id it resolves to. */
  folders: Map<string, string>;
}

/**
 * Module-level and keyed by source id, not held on the source object,
 * because a source is rebuilt on every render that needs one: the read
 * path, the cover grid and the series page each construct their own, and
 * a cache on the instance would be a cache with one entry.
 */
const sessions = new Map<string, Session>();

function sessionFor(sourceId: string): Session {
  let session = sessions.get(sourceId);
  if (!session) {
    session = { listings: new Map(), folders: new Map() };
    sessions.set(sourceId, session);
  }
  return session;
}

/* ------------------------------------------------------------------ */
/* The provider                                                        */
/* ------------------------------------------------------------------ */

export function gdriveSource(record: SourceRecord): ConnectedSource {
  /**
   * Silent, hinted, and the place the hint is learned. Every read this
   * provider does goes through it, so a folder whose account was never
   * recorded records it on the first token it gets — and a read never
   * opens a popup, because a read is not a click.
   */
  const token: TokenGetter = async (refresh) => {
    const value = await getAccessToken({
      interactive: false,
      refresh,
      hint: hintFor(record),
    });
    void rememberAccount(record, value);
    return value;
  };

  const api = driveApi(token);
  const session = sessionFor(record.id);
  const root = gdriveConfig(record).folderId;

  const listing = async (folderId: string): Promise<DriveEntry[]> => {
    const cached = session.listings.get(folderId);
    if (cached) return cached;
    // Junk is dropped once, here, so nothing above has to remember to:
    // a dotfile, a `@eaDir` thumbnail cache, an empty file. The size is
    // passed for files only, since a folder's zero is Drive not
    // measuring it rather than a folder with nothing in it.
    const entries = (await api.children(folderId)).filter(
      (entry) => !isJunk(entry.name, entry.folder ? undefined : entry.size)
    );
    if (session.listings.size >= MAX_LISTINGS) {
      // Oldest out first: a Map iterates in insertion order, and what
      // was listed longest ago is what a scan has already finished with.
      const oldest = session.listings.keys().next();
      if (!oldest.done) session.listings.delete(oldest.value);
    }
    session.listings.set(folderId, entries);
    return entries;
  };

  /** A folder path to its Drive id, listing each level to find the next. */
  const folderId = async (path: string): Promise<string> => {
    if (!root) {
      throw new SourceUnavailableError(
        "disconnected",
        `${record.label} isn't pointing at a Drive folder any more. Connect it again.`
      );
    }
    const known = session.folders.get(path);
    if (known) return known;

    let id = root;
    let walked = "";
    for (const segment of splitPath(path)) {
      const next = (await listing(id)).find(
        (entry) => entry.folder && entry.name === segment
      );
      if (!next) throw new Error(`${path} isn't in ${record.label} any more.`);
      id = next.id;
      walked = joinPath(walked, segment);
      session.folders.set(walked, id);
    }
    return id;
  };

  const fileAt = async (path: string): Promise<DriveEntry> => {
    const segments = splitPath(path);
    const name = segments.pop();
    if (!name) throw new Error("A file path can't be empty.");
    const parent = await folderId(segments.join("/"));
    const entry = (await listing(parent)).find(
      (candidate) => !candidate.folder && candidate.name === name
    );
    if (!entry) throw new Error(`${path} isn't in ${record.label} any more.`);
    return entry;
  };

  return {
    id: record.id,
    kind: "gdrive",
    label: record.label,
    capabilities: CAPABILITIES,

    /**
     * Derived, never asked.
     *
     * This used to request a token silently, on the theory that the only
     * honest answer to "can this be read" is to try. It is asked on
     * mount by the shelf header and by the folder panel, which made
     * every visit to the library a request to Google — and for someone
     * signed into several accounts, a silent request without a hint is
     * an account chooser, so every visit began by asking them to sign in
     * to something they had not asked to do anything with.
     *
     * The contract is now the one §5.10 implies: browsing the catalogue
     * is not a read, so it needs no token and asks for none. A folder
     * this app still knows the id of is "connected" until a request for
     * bytes says otherwise, and that request is the only thing that ever
     * moves this to `needs-permission`.
     */
    async status() {
      if (!isDriveConfigured() || !root) return "disconnected";
      return driveSignInNeeded() ? "needs-permission" : "ready";
    },

    async reconnect() {
      if (!isDriveConfigured()) return "disconnected";
      try {
        const value = await getAccessToken({
          interactive: true,
          refresh: true,
          hint: hintFor(record),
        });
        // Awaited here, unlike on the read path: this is the click that
        // fixes a folder whose hint was missing, and the next silent
        // request wants the answer already stored.
        await rememberAccount(record, value);
        return "ready";
      } catch {
        return "needs-permission";
      }
    },

    async listSeries() {
      // A scan starts here, and a scan is the one moment the shelf is
      // meant to be re-read rather than remembered. Everything listed
      // for the last scan goes, so a folder added in Drive since then
      // shows up.
      session.listings.clear();
      session.folders.clear();

      const root = await folderId("");
      const series: SeriesEntry[] = [];
      for (const entry of await listing(root)) {
        if (!entry.folder) continue;
        session.folders.set(entry.name, entry.id);
        const inside = await listing(entry.id);
        const coverName = findSeriesCover(
          inside.filter((child) => !child.folder).map((child) => child.name)
        );
        const cover = coverName
          ? inside.find((child) => child.name === coverName)
          : undefined;
        series.push({
          path: joinPath(entry.name),
          name: entry.name,
          coverPath: coverName ? joinPath(entry.name, coverName) : null,
          // A Drive folder does have a `modifiedTime`, but it moves when
          // anything inside it is touched, which would re-thumbnail the
          // whole shelf after any edit. The cover file's own time is the
          // one that means the picture changed — the same rule the local
          // provider follows, for a different reason.
          mtime: cover?.mtime ?? 0,
        });
      }
      return series.sort((a, b) => naturalCompare(a.name, b.name));
    },

    async listChapters(series) {
      const inside = await listing(await folderId(series.path));
      const chapters: ChapterEntry[] = [];
      for (const entry of inside) {
        if (!entry.folder) {
          if (!isArchiveName(entry.name)) continue;
          chapters.push({
            path: joinPath(series.path, entry.name),
            name: entry.name,
            kind: "archive",
            size: entry.size,
            // Drive's `modifiedTime` moves when a file's metadata is
            // touched as well as its bytes, so this can clear a job id
            // that was still good. That degrades to hashing the pages
            // again and arriving at the same id (§5.11), which is the
            // right way round for it to be wrong.
            mtime: entry.mtime,
          });
          continue;
        }
        const stats = folderChapterStats(await listing(entry.id));
        if (!stats) continue;
        chapters.push({
          path: joinPath(series.path, entry.name),
          name: entry.name,
          kind: "folder",
          ...stats,
        });
      }
      return chapters.sort((a, b) => naturalCompare(a.name, b.name));
    },

    async openFile(path) {
      const entry = await fileAt(path);
      return {
        size: entry.size,
        bytes: (start, end) => api.read(entry.id, start, end),
      } satisfies ByteSource;
    },

    async listPages(chapter) {
      if (chapter.kind !== "folder") {
        throw new Error(
          `${chapter.name} is an archive: open its bytes with openFile instead.`
        );
      }
      const inside = await listing(await folderId(chapter.path));
      return inside
        .filter((entry) => !entry.folder && isImageName(entry.name))
        .map((entry) => ({
          path: joinPath(chapter.path, entry.name),
          source: {
            size: entry.size,
            bytes: (start?: number, end?: number) => api.read(entry.id, start, end),
          },
        }))
        .sort((a, b) => naturalCompare(a.path, b.path));
    },
  };
}

const driveToken: TokenGetter = (refresh) =>
  getAccessToken({ interactive: false, refresh });

/**
 * A folder is a chapter when it has images directly in it, summed the
 * way the local provider sums one: a Drive folder's own size is nothing
 * and its own time moves for reasons that aren't about the pages, so
 * both come from the pages themselves. That is what makes the rule in
 * §5.11 hold here — a page added, replaced or removed changes the
 * chapter row, and the job id on it goes.
 */
function folderChapterStats(
  entries: DriveEntry[]
): { size: number; mtime: number } | null {
  let size = 0;
  let mtime = 0;
  let pages = 0;
  for (const entry of entries) {
    if (entry.folder || !isImageName(entry.name)) continue;
    pages += 1;
    size += entry.size;
    mtime = Math.max(mtime, entry.mtime);
  }
  return pages > 0 ? { size, mtime } : null;
}

/* ------------------------------------------------------------------ */
/* Connecting one                                                      */
/* ------------------------------------------------------------------ */

/**
 * Turn a folder id the user chose into a shelf.
 *
 * Called straight from the click that starts the connect, because the
 * token this asks for is the interactive one and a browser only opens
 * that popup from a gesture. On the Picker path the token is already in
 * hand by the time this runs, so the request is answered from memory.
 *
 * Drive is then asked what the folder is called, which does two things
 * at once: it gives the shelf a real name instead of an id, and it fails
 * here — before a source record exists — if the folder isn't one this
 * grant can see. That second half is worth the request even on the
 * Picker path, where the name is already known: it is the check that the
 * pick actually registered as a `drive.file` grant, rather than leaving
 * a shelf that only fails on its first scan.
 *
 * And Drive is asked who just granted it, because this is the one moment
 * the answer is certain — the user has this second chosen an account out
 * of however many they are signed into, and every silent token this
 * folder ever asks for has to name that same one to be answered without
 * a chooser (see `GDriveConfig.account`).
 */
export async function connectDriveFolder(folderId: string): Promise<SourceRecord> {
  const token = await getAccessToken({ interactive: true });
  const [entry, account] = await Promise.all([
    driveApi(driveToken).entry(folderId),
    driveAccount(token),
  ]);
  if (!entry.folder) {
    throw new Error(
      "That's a file, not a folder. Vanga needs the folder your series sit in."
    );
  }
  return {
    id: crypto.randomUUID(),
    kind: "gdrive",
    label: entry.name,
    config: { folderId, account } satisfies GDriveConfig,
    addedAt: Date.now(),
    lastScan: null,
  };
}
