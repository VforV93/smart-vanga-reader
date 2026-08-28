import { FileArchive, Folder, Lock } from "lucide-react";

import { suffix, type ChapterRow } from "@/lib/library";

/**
 * What is in a series, in reading order.
 *
 * The rows don't open anything yet. Reading straight from a connected
 * folder is the next change, and a row that navigated somewhere half
 * finished would be worse than one that plainly says so — hence the
 * notice above the list rather than a click that goes nowhere.
 */
export function ChapterList({ chapters }: { chapters: ChapterRow[] }) {
  if (chapters.length === 0) {
    return (
      <p className="rounded-lg border border-dashed border-border/70 px-6 py-10 text-center text-sm text-muted-foreground">
        The scan found no chapters in this folder.
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <p className="flex items-center gap-2 rounded-md border border-border/70 bg-secondary/40 px-3 py-2 text-xs text-muted-foreground">
        <Lock className="h-3.5 w-3.5 shrink-0" aria-hidden />
        Reading straight from your library arrives in the next update. For
        now, open a chapter file from the home page.
      </p>
      <ul className="overflow-hidden rounded-lg border border-border/70">
        {chapters.map((chapter, index) => (
          <ChapterRowItem
            key={chapter.path}
            chapter={chapter}
            striped={index % 2 === 1}
          />
        ))}
      </ul>
    </div>
  );
}

function ChapterRowItem({
  chapter,
  striped,
}: {
  chapter: ChapterRow;
  striped: boolean;
}) {
  const Glyph = chapter.kind === "archive" ? FileArchive : Folder;
  return (
    <li
      aria-disabled
      title="Reading from the library arrives in the next update."
      className={`flex items-center gap-3 px-3 py-2.5 text-sm ${
        striped ? "bg-secondary/25" : ""
      }`}
    >
      {/* The number in its own box, so a column of them reads as a run
          of chapters even when the names around them are a mess of
          scanlation tags. */}
      <span className="grid h-8 w-10 shrink-0 place-items-center rounded border border-primary/30 bg-primary/10 text-xs font-bold tabular-nums text-primary">
        {chapter.number || "—"}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium text-foreground/90">
          {chapter.title ?? plainName(chapter)}
        </span>
        <span className="mt-0.5 flex items-center gap-2 text-xs text-muted-foreground">
          <Glyph className="h-3 w-3 shrink-0" aria-hidden />
          <span>{chapter.kind === "archive" ? "Archive" : "Folder"}</span>
          <span aria-hidden>·</span>
          <span className="tabular-nums">{fileSize(chapter.size)}</span>
        </span>
      </span>
      <span className="shrink-0 text-xs tabular-nums text-muted-foreground/70">
        {modified(chapter.mtime)}
      </span>
    </li>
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
