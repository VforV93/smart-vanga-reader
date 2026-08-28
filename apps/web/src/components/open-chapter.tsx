import { FolderOpen, Upload } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Card, CardContent } from "@/components/ui/card";
import { blobSource } from "@/lib/byte-source";
import { isArchive, type FolderFile } from "@/lib/chapter-source";
import { cn } from "@/lib/utils";
import type { ChapterSource } from "@/hooks/use-open-chapter";

/**
 * The way in. A chapter arrives as a CBZ or as a folder of images, by
 * button or by drop, and this turns any of those into the one shape the
 * open flow takes.
 *
 * Nothing is read here. The file stays in the browser either way — this
 * component's whole job is to say which file, and the rest of the flow
 * decides what to do with it.
 */
export function OpenChapter({
  onOpen,
}: {
  onOpen: (source: ChapterSource) => void;
}) {
  const [dragging, setDragging] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);

  // React has no prop for it and the attribute is what makes a file
  // input pick directories, so it goes on after mount.
  useEffect(() => {
    folderInput.current?.setAttribute("webkitdirectory", "");
  }, []);

  // Nested elements fire dragleave as the pointer crosses them, so the
  // highlight is refcounted rather than toggled.
  const depth = useRef(0);

  const start = (source: ChapterSource | null) => {
    if (!source) {
      setProblem("That's not a CBZ or a folder of images.");
      return;
    }
    setProblem(null);
    onOpen(source);
  };

  return (
    <Card
      data-tour="open"
      onDragEnter={(e) => {
        e.preventDefault();
        depth.current += 1;
        setDragging(true);
      }}
      onDragOver={(e) => e.preventDefault()}
      onDragLeave={() => {
        depth.current -= 1;
        if (depth.current <= 0) setDragging(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        depth.current = 0;
        setDragging(false);
        void sourceFromDrop(e.dataTransfer).then(start);
      }}
      className={cn(
        "transition-colors",
        dragging && "border-primary bg-primary/5"
      )}
    >
      <CardContent className="space-y-4 pt-6">
        <div className="space-y-1.5 text-center">
          <h2 className="text-sm font-medium">Open a chapter</h2>
          <p className="text-sm text-muted-foreground">
            Drop a CBZ or a folder of images here. Your comic stays on this
            device. Only the pages Vanga hasn't seen before are sent to be
            panelled.
          </p>
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:justify-center">
          <PickButton
            icon={<Upload className="h-4 w-4" />}
            label="Choose a CBZ"
            onClick={() => fileInput.current?.click()}
          />
          <PickButton
            icon={<FolderOpen className="h-4 w-4" />}
            label="Choose a folder"
            onClick={() => folderInput.current?.click()}
          />
        </div>

        <p className="text-center text-xs text-muted-foreground/70">
          CBZ or a folder of images (JPEG, PNG, WebP). CBR, PDF and EPUB
          aren't supported yet.
        </p>
        {problem && (
          <p className="text-center text-xs text-destructive">{problem}</p>
        )}

        <input
          ref={fileInput}
          type="file"
          accept=".cbz,.zip,application/zip,application/vnd.comicbook+zip"
          className="hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            // Cleared so picking the same file twice still fires.
            e.target.value = "";
            if (file) start({ kind: "archive", file });
          }}
        />
        <input
          ref={folderInput}
          type="file"
          multiple
          className="hidden"
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = "";
            if (files.length === 0) return;
            start({
              kind: "folder",
              label: topFolder(files),
              files: files.map((file) => ({
                source: blobSource(file),
                path: file.webkitRelativePath || file.name,
              })),
            });
          }}
        />
      </CardContent>
    </Card>
  );
}

function PickButton({
  icon,
  label,
  onClick,
}: {
  icon: React.ReactNode;
  label: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="inline-flex items-center justify-center gap-2 rounded-md border border-border bg-secondary px-4 py-2 text-sm font-medium transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
    >
      {icon}
      {label}
    </button>
  );
}

/** The folder the picker was pointed at, from the paths it produced. */
function topFolder(files: File[]): string | null {
  const path = files[0]?.webkitRelativePath;
  return path ? path.split("/")[0] || null : null;
}

/**
 * What was dropped, or `null` if it was nothing we can open.
 *
 * A dropped folder has to be walked entry by entry: `DataTransfer.files`
 * flattens to the directory itself, which reads as a zero-byte file.
 * The walk is also where each file's path inside the folder comes from,
 * since `webkitRelativePath` is only filled in by the directory picker.
 */
async function sourceFromDrop(data: DataTransfer): Promise<ChapterSource | null> {
  const entries = Array.from(data.items)
    .map((item) => item.webkitGetAsEntry())
    .filter((entry): entry is FileSystemEntry => entry !== null);

  if (entries.length === 0) {
    // No entry API (some browsers, some drag sources): fall back to the
    // plain file list, which can still carry a CBZ or loose images.
    const files = Array.from(data.files);
    const archive = files.find(isArchive);
    if (archive) return { kind: "archive", file: archive };
    if (files.length === 0) return null;
    return {
      kind: "folder",
      label: null,
      files: files.map((file) => ({ source: blobSource(file), path: file.name })),
    };
  }

  const directory = entries.find((entry) => entry.isDirectory);
  if (directory) {
    const files: FolderFile[] = [];
    await walk(directory, "", files);
    return files.length > 0
      ? { kind: "folder", label: directory.name, files }
      : null;
  }

  const files = await Promise.all(
    entries.map((entry) => fileOf(entry as FileSystemFileEntry))
  );
  const archive = files.find(isArchive);
  if (archive) return { kind: "archive", file: archive };
  return {
    kind: "folder",
    label: null,
    files: files.map((file) => ({ source: blobSource(file), path: file.name })),
  };
}

async function walk(
  entry: FileSystemEntry,
  prefix: string,
  out: FolderFile[]
): Promise<void> {
  if (entry.isFile) {
    const file = await fileOf(entry as FileSystemFileEntry);
    out.push({ source: blobSource(file), path: prefix + entry.name });
    return;
  }
  const reader = (entry as FileSystemDirectoryEntry).createReader();
  const here = `${prefix}${entry.name}/`;
  // readEntries hands back at most a hundred at a time and signals the
  // end with an empty batch, so a large chapter needs several passes.
  for (;;) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) =>
      reader.readEntries(resolve, reject)
    );
    if (batch.length === 0) return;
    for (const child of batch) await walk(child, here, out);
  }
}

function fileOf(entry: FileSystemFileEntry): Promise<File> {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}
