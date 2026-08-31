/**
 * The parts of the File System Access API TypeScript's DOM lib omits.
 *
 * `FileSystemDirectoryHandle` itself is in `lib.dom.d.ts`, but three
 * things a library source needs are not: the picker that mints a handle,
 * the permission methods that say whether a handle stored from a
 * previous visit still reads, and the async iteration that lists a
 * directory. The iterators live in `lib.dom.asynciterable.d.ts`, which
 * this project doesn't load — declaring them here keeps the `lib` list
 * in tsconfig.json as it is.
 *
 * Chromium-only surface. Everything here is reached through a
 * `"showDirectoryPicker" in window` check, never assumed.
 */

interface FileSystemPermissionDescriptor {
  mode?: "read" | "readwrite";
}

interface ShowDirectoryPickerOptions {
  id?: string;
  mode?: "read" | "readwrite";
  startIn?: FileSystemHandle | string;
}

interface FileSystemHandle {
  queryPermission(
    descriptor?: FileSystemPermissionDescriptor
  ): Promise<PermissionState>;
  requestPermission(
    descriptor?: FileSystemPermissionDescriptor
  ): Promise<PermissionState>;
}

interface FileSystemDirectoryHandle {
  entries(): AsyncIterableIterator<[string, FileSystemHandle]>;
  keys(): AsyncIterableIterator<string>;
  values(): AsyncIterableIterator<FileSystemHandle>;
  [Symbol.asyncIterator](): AsyncIterableIterator<[string, FileSystemHandle]>;
}

interface Window {
  showDirectoryPicker(
    options?: ShowDirectoryPickerOptions
  ): Promise<FileSystemDirectoryHandle>;
}
