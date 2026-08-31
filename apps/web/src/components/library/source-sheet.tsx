import {
  Cloud,
  Folder,
  FolderPlus,
  RefreshCw,
  Trash2,
  Unplug,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  connectDriveFolder,
  connectedSource,
  deleteSource,
  FOLDER_ACQUISITION,
  isDriveConfigured,
  localConfig,
  parseDriveFolderLink,
  pickDirectory,
  pickDriveFolder,
  putSource,
  rebindPickedFiles,
  rootNameOf,
  sourceRecordForFiles,
  supportsDirectoryHandles,
  watchDriveAuth,
  type SourceRecord,
  type SourceStatus,
} from "@/lib/library";

/**
 * Connecting, re-connecting and forgetting folders.
 *
 * Everything that changes which shelves exist is in one panel, off to
 * the side, because none of it is something a reader does often — and
 * the two facts that matter about a connected folder are both awkward
 * to admit in passing: what the browser will remember about it, and
 * whether it can still be read right now. Both are stated here in words
 * rather than left for the reader to discover at the point of failure.
 */
export function SourceSheet({
  records,
  onClose,
  onChanged,
  onScan,
}: {
  records: SourceRecord[];
  onClose: () => void;
  onChanged: () => Promise<void>;
  onScan: (record: SourceRecord) => void;
}) {
  const statuses = useStatuses(records);
  const [problem, setProblem] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLDivElement>(null);

  // A directory `<input>` needs the attribute, and React has no prop for
  // it. The second tier's whole existence is this element.
  useEffect(() => {
    picker.current?.setAttribute("webkitdirectory", "");
  }, []);

  useEffect(() => {
    panel.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [onClose]);

  /**
   * Which folder the picker was opened for. A fresh connection and a
   * re-pick of a folder that lost its files use the same element, and
   * only this says which happened.
   */
  const pickingFor = useRef<SourceRecord | null>(null);

  const openPicker = (record: SourceRecord | null) => {
    setProblem(null);
    pickingFor.current = record;
    picker.current?.click();
  };

  const connectHandle = async () => {
    setProblem(null);
    const record = await pickDirectory();
    if (!record) return;
    await putSource(record);
    await onChanged();
    onScan(record);
  };

  const connectFiles = async (files: File[]) => {
    const target = pickingFor.current;
    pickingFor.current = null;

    if (target) {
      const name = rootNameOf(files);
      if (name !== localConfig(target).rootName) {
        setProblem(
          `That's a different folder. ${target.label} can only be reconnected by picking the folder called ${localConfig(target).rootName}.`
        );
        return;
      }
    }

    // A re-pick of a folder already on the list attaches to it rather
    // than adding a second copy of the same shelf — that is what makes
    // this tier's "reconnect" work at all.
    const rebound = rebindPickedFiles(records, files);
    if (rebound) {
      await onChanged();
      onScan(rebound);
      return;
    }

    const record = sourceRecordForFiles(files);
    if (!record) {
      setProblem("That folder had nothing in it this browser can read.");
      return;
    }
    await putSource(record);
    await onChanged();
    onScan(record);
  };

  const reconnect = async (record: SourceRecord) => {
    setProblem(null);
    // The one source that can't be re-granted: files borrowed for a
    // single visit are only ever attached by a fresh pick.
    if (record.kind === "local" && localConfig(record).tier === "files") {
      openPicker(record);
      return;
    }
    const status = await connectedSource(record).reconnect();
    if (status !== "ready") {
      setProblem(
        record.kind === "gdrive"
          ? `${record.label} still can't be read. Google has to let this page read your Drive, and the sign-in didn't finish.`
          : `${record.label} still can't be read. Your browser has to allow this page to read the folder.`
      );
    }
    await onChanged();
  };

  const remove = async (record: SourceRecord) => {
    setConfirming(null);
    await deleteSource(record.id);
    await onChanged();
  };

  return (
    <div className="fixed inset-0 z-50">
      <button
        type="button"
        aria-label="Close"
        onClick={onClose}
        className="absolute inset-0 h-full w-full cursor-default bg-black/70 backdrop-blur-sm"
      />
      <div
        ref={panel}
        role="dialog"
        aria-modal
        aria-label="Your folders"
        tabIndex={-1}
        className="svr-scroll absolute inset-y-0 right-0 flex w-full max-w-md flex-col overflow-y-auto border-l border-border bg-card shadow-2xl focus:outline-none"
      >
        <div className="flex items-start justify-between gap-4 border-b border-border/70 p-5">
          <div className="space-y-1">
            <h2 className="text-base font-semibold tracking-tight">
              Your folders
            </h2>
            <p className="text-sm text-muted-foreground">
              Nothing here is uploaded to Vanga. Your browser reads these
              folders itself, from this device or straight from your Drive,
              and sends only the pages it hasn't panelled before.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="-m-1 rounded p-1 text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-3 p-5">
          {records.length === 0 && (
            <p className="rounded-lg border border-dashed border-border/70 px-5 py-8 text-center text-sm text-muted-foreground">
              No folders yet. Connect one laid out as a folder per series.
            </p>
          )}

          {records.map((record) => (
            <SourceRow
              key={record.id}
              record={record}
              status={statuses[record.id] ?? null}
              confirming={confirming === record.id}
              onScan={() => onScan(record)}
              onReconnect={() => void reconnect(record)}
              onRemove={() =>
                confirming === record.id
                  ? void remove(record)
                  : setConfirming(record.id)
              }
              onCancelRemove={() => setConfirming(null)}
            />
          ))}

          {problem && (
            <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
              {problem}
            </p>
          )}
        </div>

        <div className="space-y-5 border-t border-border/70 p-5">
          <div className="space-y-3">
            <Button
              type="button"
              className="w-full"
              onClick={() =>
                supportsDirectoryHandles() ? void connectHandle() : openPicker(null)
              }
            >
              <FolderPlus className="h-4 w-4" />
              Connect a folder
            </Button>
            <p className="text-center text-xs text-muted-foreground/80">
              {supportsDirectoryHandles()
                ? "Your browser can remember the folder, so your library will still be here tomorrow."
                : "This browser can't remember a folder between visits, so you'll pick it again each time you come back."}
            </p>
          </div>

          <ConnectDrive
            onConnected={async (record) => {
              await putSource(record);
              await onChanged();
              onScan(record);
            }}
          />
        </div>

        <input
          ref={picker}
          type="file"
          multiple
          className="hidden"
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            // Cleared so picking the same folder twice still fires.
            event.target.value = "";
            if (files.length > 0) void connectFiles(files);
          }}
        />
      </div>
    </div>
  );
}

/**
 * Connecting a folder that lives in Google Drive.
 *
 * The whole exchange is between this browser and Google: the sign-in
 * popup is Google's, the folder chooser is Google's, the token it hands
 * back stays in this tab, and every listing and every page is fetched
 * from googleapis.com by this page. Vanga's servers are not in that path
 * and are not supposed to be (§5.10), so the copy says what is actually
 * true rather than the reassuring version. Under `drive.file` the true
 * thing is a scope claim, not a permission one: Vanga can see the folder
 * you picked and nothing else in the Drive. It deliberately does not
 * claim "read-only", because `drive.file` is a read-write scope that
 * happens to be pointed at one folder, and a promise the scope doesn't
 * make is not ours to make.
 */
function ConnectDrive({
  onConnected,
}: {
  onConnected: (record: SourceRecord) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [link, setLink] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Nothing here works until the owner of this deployment puts their own
  // Google credentials into `gdrive-auth.ts`, and a connect button that
  // ends at Google's `invalid_client` page teaches nobody anything.
  if (!isDriveConfigured()) {
    return (
      <div className="space-y-1.5 rounded-lg border border-dashed border-border/70 p-4 text-center">
        <p className="text-sm font-medium text-muted-foreground">
          Drive support needs configuration
        </p>
        <p className="text-xs text-muted-foreground/80">
          This copy of Vanga hasn't been given its Google credentials yet.
          Whoever runs it sets them in{" "}
          <code className="text-[0.7rem]">lib/library/gdrive-auth.ts</code>.
        </p>
      </div>
    );
  }

  const connect = async () => {
    setProblem(null);
    setBusy(true);
    try {
      // Both ways of naming a folder end in the same id. Which one is
      // offered is the `FOLDER_ACQUISITION` constant and nothing else.
      const folderId =
        FOLDER_ACQUISITION === "picker"
          ? ((await pickDriveFolder())?.id ?? null)
          : parseDriveFolderLink(link);
      if (!folderId) {
        // Closing the chooser is a decision, not a mistake, so it is
        // answered with nothing at all. A link that parsed to nothing is
        // the other case, and that one needs saying.
        if (FOLDER_ACQUISITION === "link") {
          setProblem(
            "That doesn't look like a Drive folder. Open the folder in Drive and copy the address out of your browser's bar."
          );
        }
        return;
      }
      const record = await connectDriveFolder(folderId);
      setLink("");
      setOpen(false);
      await onConnected(record);
    } catch (err) {
      setProblem(
        err instanceof Error
          ? err.message
          : "That folder couldn't be connected."
      );
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <Button
        type="button"
        variant="secondary"
        className="w-full"
        onClick={() => setOpen(true)}
      >
        <Cloud className="h-4 w-4" />
        Connect Google Drive
      </Button>
    );
  }

  return (
    <form
      className="space-y-3 rounded-lg border border-border/70 bg-background/40 p-4"
      onSubmit={(event) => {
        event.preventDefault();
        void connect();
      }}
    >
      <p className="text-sm font-medium">Connect Google Drive</p>

      {FOLDER_ACQUISITION === "link" && (
        <>
          <label
            className="block text-xs text-muted-foreground"
            htmlFor="drive-folder-link"
          >
            Open the folder in Drive and paste its link.
          </label>
          <Input
            id="drive-folder-link"
            value={link}
            autoFocus
            spellCheck={false}
            disabled={busy}
            onChange={(event) => setLink(event.target.value)}
            placeholder="https://drive.google.com/drive/folders/..."
          />
        </>
      )}

      <p className="text-xs text-muted-foreground/80">
        You'll sign in to Google next, and whichever account you choose is
        the one Vanga reads with.{" "}
        {FOLDER_ACQUISITION === "picker"
          ? "Google then shows you your own Drive so you can choose one folder. That folder is all Vanga is given: nothing else in your Drive can be reached from this page."
          : "It asks for read-only access to your Drive."}{" "}
        Vanga reads it from this browser only, and you can take the access
        back whenever you like at{" "}
        <a
          href="https://myaccount.google.com/permissions"
          target="_blank"
          rel="noreferrer"
          className="underline underline-offset-2 hover:text-foreground"
        >
          myaccount.google.com/permissions
        </a>
        .
      </p>

      {problem && (
        <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {problem}
        </p>
      )}

      <div className="flex gap-2">
        {/* The sign-in popup has to come from this click: a browser
            blocks one opened any other way. */}
        <Button type="submit" size="sm" disabled={busy}>
          <Cloud className="h-3.5 w-3.5" />
          {busy
            ? "Connecting…"
            : FOLDER_ACQUISITION === "picker"
              ? "Choose a folder in Google Drive"
              : "Sign in and connect"}
        </Button>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={busy}
          onClick={() => {
            setOpen(false);
            setProblem(null);
          }}
        >
          Cancel
        </Button>
      </div>
    </form>
  );
}

function SourceRow({
  record,
  status,
  confirming,
  onScan,
  onReconnect,
  onRemove,
  onCancelRemove,
}: {
  record: SourceRecord;
  status: SourceStatus | null;
  confirming: boolean;
  onScan: () => void;
  onReconnect: () => void;
  onRemove: () => void;
  onCancelRemove: () => void;
}) {
  const drive = record.kind === "gdrive";
  const Glyph = drive ? Cloud : Folder;
  return (
    <div className="space-y-3 rounded-lg border border-border/70 bg-background/40 p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <p className="flex items-center gap-2 text-sm font-medium">
            <Glyph
              className="h-3.5 w-3.5 shrink-0 text-muted-foreground"
              aria-hidden
            />
            <span className="truncate">{record.label}</span>
          </p>
          <p className="text-xs text-muted-foreground">{where(record)}</p>
        </div>
        <StatusChip status={status} />
      </div>

      <p className="text-xs text-muted-foreground/70">
        {record.lastScan
          ? `Last looked through ${when(record.lastScan)}`
          : "Never looked through"}
      </p>

      <div className="flex flex-wrap items-center gap-2">
        {status !== "ready" && status !== null && (
          <Button type="button" size="sm" onClick={onReconnect}>
            <Unplug className="h-3.5 w-3.5" />
            Reconnect
          </Button>
        )}
        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={status !== "ready"}
          onClick={onScan}
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Rescan
        </Button>
        {confirming ? (
          <>
            <Button type="button" size="sm" variant="destructive" onClick={onRemove}>
              Remove for good
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={onCancelRemove}>
              Keep
            </Button>
          </>
        ) : (
          <Button type="button" size="sm" variant="ghost" onClick={onRemove}>
            <Trash2 className="h-3.5 w-3.5" />
            Remove
          </Button>
        )}
      </div>

      {confirming && (
        <p className="text-xs text-muted-foreground">
          This forgets the catalogue Vanga built for {record.label}: the
          series, the chapters and their covers. Nothing in the folder
          itself is touched.
          {drive &&
            " Google still has the access you granted until you take it back at myaccount.google.com/permissions."}
        </p>
      )}
    </div>
  );
}

/**
 * What this browser will still have of a shelf tomorrow. Three answers,
 * and the Drive one is the only one where what comes back is the shelf
 * without the permission to read it: the folder id is stored, the Google
 * token never is.
 *
 * That used to be worth warning about, because it cost a visible sign-in
 * on arrival. It no longer does: the token is fetched when a page is
 * wanted rather than when the shelf is opened, and it names the account
 * that granted it, so Google answers without showing anything.
 */
function where(record: SourceRecord): string {
  if (record.kind === "gdrive") {
    return "In Google Drive. Vanga remembers the folder, and signs back in quietly when it needs to read from it.";
  }
  return localConfig(record).tier === "fsa"
    ? "Your browser will remember this folder."
    : "You'll re-pick this folder next visit.";
}

export function StatusChip({ status }: { status: SourceStatus | null }) {
  if (status === null) return null;
  const skin =
    status === "ready"
      ? "border-primary/40 bg-primary/10 text-primary"
      : "border-destructive/40 bg-destructive/10 text-destructive";
  const label =
    status === "ready"
      ? "Connected"
      : status === "needs-permission"
        ? "Needs permission"
        : "Not connected";
  return (
    <span
      className={`shrink-0 rounded-full border px-2 py-0.5 text-[0.65rem] font-semibold uppercase tracking-wider ${skin}`}
    >
      {label}
    </span>
  );
}

/**
 * Whether each shelf can be read right now. Asked once per list rather
 * than per row: the answer for a handle is a permission query, and
 * running one per render would be a round trip per row per keystroke
 * elsewhere in the panel.
 *
 * Nothing here asks Google anything — a Drive source answers this out of
 * what it already knows (`gdrive.ts`), so opening this panel to remove a
 * folder does not start a sign-in. It re-asks when a read elsewhere
 * discovers the grant has lapsed.
 */
function useStatuses(records: SourceRecord[]): Record<string, SourceStatus> {
  const [statuses, setStatuses] = useState<Record<string, SourceStatus>>({});

  useEffect(() => {
    let live = true;
    const read = () => {
      void Promise.all(
        records.map(
          async (record) =>
            [record.id, await connectedSource(record).status()] as const
        )
      ).then((pairs) => {
        if (live) setStatuses(Object.fromEntries(pairs));
      });
    };
    read();
    const stop = watchDriveAuth(read);
    return () => {
      live = false;
      stop();
    };
  }, [records]);

  return statuses;
}

const RELATIVE = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
const DATE_TIME = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

/** "2 hours ago" while that still means something, then the date. */
export function when(at: number): string {
  const seconds = Math.round((at - Date.now()) / 1000);
  const minutes = Math.round(seconds / 60);
  if (minutes > -1) return RELATIVE.format(0, "minute");
  if (minutes > -60) return RELATIVE.format(minutes, "minute");
  const hours = Math.round(minutes / 60);
  if (hours > -24) return RELATIVE.format(hours, "hour");
  const days = Math.round(hours / 24);
  if (days > -7) return RELATIVE.format(days, "day");
  return DATE_TIME.format(at);
}
