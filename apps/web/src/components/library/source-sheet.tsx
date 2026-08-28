import { FolderPlus, RefreshCw, Trash2, Unplug, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  deleteSource,
  localConfig,
  localSource,
  pickDirectory,
  putSource,
  rebindPickedFiles,
  rootNameOf,
  sourceRecordForFiles,
  supportsDirectoryHandles,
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
    if (localConfig(record).tier === "files") {
      openPicker(record);
      return;
    }
    const status = await localSource(record).reconnect();
    if (status !== "ready") {
      setProblem(
        `${record.label} still can't be read. Your browser has to allow this page to read the folder.`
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
              Nothing here is uploaded. Vanga reads these folders from this
              device, and sends only the pages it hasn't panelled before.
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

        <div className="space-y-3 border-t border-border/70 p-5">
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
  const persistent = localConfig(record).tier === "fsa";
  return (
    <div className="space-y-3 rounded-lg border border-border/70 bg-background/40 p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <p className="truncate text-sm font-medium">{record.label}</p>
          <p className="text-xs text-muted-foreground">
            {persistent
              ? "Your browser will remember this folder."
              : "You'll re-pick this folder next visit."}
          </p>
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
        </p>
      )}
    </div>
  );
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
 * Whether each folder can be read right now. Asked once per list rather
 * than per row: the answer for a handle is a permission query, and
 * running one per render would prompt nothing but would still be a
 * round trip per row per keystroke elsewhere in the panel.
 */
function useStatuses(records: SourceRecord[]): Record<string, SourceStatus> {
  const [statuses, setStatuses] = useState<Record<string, SourceStatus>>({});

  useEffect(() => {
    let live = true;
    void Promise.all(
      records.map(
        async (record) => [record.id, await localSource(record).status()] as const
      )
    ).then((pairs) => {
      if (live) setStatuses(Object.fromEntries(pairs));
    });
    return () => {
      live = false;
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
