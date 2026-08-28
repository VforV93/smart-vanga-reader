import { Check, FileArchive, Folder } from "lucide-react";

import { suffix, type ChapterProgress, type ChapterRow, type ProgressMap } from "@/lib/library";
import { cn } from "@/lib/utils";

/**
 * What is in a series, in reading order, and which of it you have read.
 *
 * A row is a button that opens the chapter — from here the file is read
 * off the connected folder, hashed, and only the pages Vanga has never
 * panelled are sent. What that costs is entirely a matter of what it has
 * seen before, so the row promises nothing about how long it will take;
 * the card above the list narrates it once it starts.
 *
 * Progress comes from the reader's own record, not the catalogue: the
 * reader writes where it got to on every state change, and this reads
 * it. Nothing here writes it back.
 */
export function ChapterList({
  chapters,
  progress,
  busy,
  onOpen,
}: {
  chapters: ChapterRow[];
  progress: ProgressMap;
  /** An open is already running, so a second click would abandon it. */
  busy: boolean;
  onOpen: (chapter: ChapterRow) => void;
}) {
  if (chapters.length === 0) {
    return (
      <p className="rounded-lg border border-dashed border-border/70 px-6 py-10 text-center text-sm text-muted-foreground">
        The scan found no chapters in this folder.
      </p>
    );
  }

  return (
    <ul className="overflow-hidden rounded-lg border border-border/70">
      {chapters.map((chapter, index) => (
        <ChapterRowItem
          key={chapter.path}
          chapter={chapter}
          read={progress.get(chapter.path) ?? null}
          striped={index % 2 === 1}
          busy={busy}
          onOpen={() => onOpen(chapter)}
        />
      ))}
    </ul>
  );
}

function ChapterRowItem({
  chapter,
  read,
  striped,
  busy,
  onOpen,
}: {
  chapter: ChapterRow;
  read: ChapterProgress | null;
  striped: boolean;
  busy: boolean;
  onOpen: () => void;
}) {
  const Glyph = chapter.kind === "archive" ? FileArchive : Folder;
  const done = read?.finished ?? false;
  return (
    <li>
      <button
        type="button"
        onClick={onOpen}
        disabled={busy}
        className={cn(
          "relative flex w-full items-center gap-3 overflow-hidden px-3 py-2.5 text-left text-sm transition-colors",
          striped && "bg-secondary/25",
          busy
            ? "cursor-default opacity-60"
            : "hover:bg-primary/10 focus-visible:bg-primary/10 focus-visible:outline-none"
        )}
      >
        {/* The number in its own box, so a column of them reads as a run
            of chapters even when the names around them are a mess of
            scanlation tags. A chapter read through goes grey rather than
            brighter: this column is scanned for what is left. */}
        <span
          className={cn(
            "grid h-8 w-10 shrink-0 place-items-center rounded border text-xs font-bold tabular-nums",
            done
              ? "border-border/70 bg-secondary text-muted-foreground"
              : "border-primary/30 bg-primary/10 text-primary"
          )}
        >
          {chapter.number || "—"}
        </span>
        <span className="min-w-0 flex-1">
          <span
            className={cn(
              "block truncate font-medium",
              done ? "text-muted-foreground" : "text-foreground/90"
            )}
          >
            {chapter.title ?? plainName(chapter)}
          </span>
          <span className="mt-0.5 flex items-center gap-2 text-xs text-muted-foreground">
            <Glyph className="h-3 w-3 shrink-0" aria-hidden />
            <span>{chapter.kind === "archive" ? "Archive" : "Folder"}</span>
            <span aria-hidden>·</span>
            <span className="tabular-nums">{fileSize(chapter.size)}</span>
            {read && (
              <>
                <span aria-hidden>·</span>
                <ReadState read={read} />
              </>
            )}
          </span>
        </span>
        <span className="shrink-0 text-xs tabular-nums text-muted-foreground/70">
          {modified(chapter.mtime)}
        </span>
        {read && !read.finished && (
          <span
            aria-hidden
            className="absolute bottom-0 left-0 h-0.5 bg-primary/70"
            style={{ width: `${read.percent}%` }}
          />
        )}
      </button>
    </li>
  );
}

/** Where the reader left off, or that there is nothing left to read. */
function ReadState({ read }: { read: ChapterProgress }) {
  if (read.finished) {
    return (
      <span className="inline-flex items-center gap-1 text-primary/80">
        <Check className="h-3 w-3 shrink-0" aria-hidden />
        Read
      </span>
    );
  }
  return (
    <span className="tabular-nums text-primary/80">
      p. {read.page} / {read.total}
    </span>
  );
}

/**
 * What to call a chapter with no title parsed out of its name: the file
 * without its extension. The row already says it is an archive, so the
 * `.cbz` is three characters of noise on every line.
 */
function plainName(chapter: ChapterRow): string {
  const ext = suffix(chapter.name);
  return ext ? chapter.name.slice(0, chapter.name.length - ext.length) : chapter.name;
}

/** Decimal megabytes, the way a file manager reports them. */
function fileSize(bytes: number): string {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
  if (bytes >= 1_000) return `${Math.round(bytes / 1_000)} KB`;
  return `${bytes} B`;
}

const DATE = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

/** A folder chapter with no readable pages has no time to show. */
function modified(mtime: number): string {
  return mtime > 0 ? DATE.format(mtime) : "";
}
