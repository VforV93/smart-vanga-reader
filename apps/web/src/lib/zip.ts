/**
 * Just enough ZIP to open a CBZ in the browser.
 *
 * A CBZ is a ZIP of images, so opening one means reading the central
 * directory at the end of the file and pulling out the entries we want.
 * Two compression methods cover every archive a comic reader meets:
 * STORED (already raw bytes) and DEFLATE, which `DecompressionStream`
 * inflates for us. Anything else is refused by name rather than
 * silently producing garbage.
 *
 * Entries are read one at a time through `Blob.slice`, so a 400 MB
 * archive never lands in memory whole.
 */

const EOCD_SIG = 0x06054b50;
const CD_SIG = 0x02014b50;
const LFH_SIG = 0x04034b50;

/** A 32-bit field of all ones means "the real value is in a ZIP64 record". */
const ZIP64_MARKER = 0xffffffff;

/** The 22-byte end-of-archive record plus the largest comment it may carry. */
const MAX_EOCD_SCAN = 22 + 0xffff;

const METHOD_STORED = 0;
const METHOD_DEFLATE = 8;

/** Bit 0 of the general-purpose flags: the entry's data is encrypted. */
const FLAG_ENCRYPTED = 0x1;

/**
 * Bytes we own outright.
 *
 * TypeScript distinguishes a view over a plain `ArrayBuffer` from one
 * that might be over a `SharedArrayBuffer`, and only the former can be
 * put in a Blob or handed to Web Crypto — which is all this module's
 * output is ever used for.
 */
export type Bytes = Uint8Array<ArrayBuffer>;

/** An archive we can't read, with a message worth showing the user. */
export class ZipError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ZipError";
  }
}

export interface ZipEntry {
  /** Path as stored in the archive, always `/`-separated. */
  name: string;
  method: number;
  compressedSize: number;
  uncompressedSize: number;
  /** Where this entry's *local* header starts in the file. */
  headerOffset: number;
  encrypted: boolean;
}

/**
 * Every entry in the archive, in central-directory order.
 *
 * Names are decoded as UTF-8 regardless of the language-encoding flag.
 * The pre-UTF-8 alternative is CP437, and the only thing this reader
 * does with a name is sort by it and look for `ComicInfo.xml` — a
 * mojibaked accent changes neither.
 */
export async function readZipDirectory(file: Blob): Promise<ZipEntry[]> {
  const tailLength = Math.min(file.size, MAX_EOCD_SCAN);
  const tail = new DataView(await file.slice(file.size - tailLength).arrayBuffer());

  let eocd = -1;
  for (let i = tail.byteLength - 22; i >= 0; i--) {
    if (tail.getUint32(i, true) === EOCD_SIG) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) {
    throw new ZipError("This doesn't look like a ZIP archive.");
  }

  const count = tail.getUint16(eocd + 10, true);
  const directorySize = tail.getUint32(eocd + 12, true);
  const directoryOffset = tail.getUint32(eocd + 16, true);
  if (
    count === 0xffff ||
    directorySize === ZIP64_MARKER ||
    directoryOffset === ZIP64_MARKER
  ) {
    throw new ZipError(
      "This archive is in ZIP64 format, which this reader can't open."
    );
  }

  const directory = new DataView(
    await file
      .slice(directoryOffset, directoryOffset + directorySize)
      .arrayBuffer()
  );
  const names = new TextDecoder("utf-8");
  const entries: ZipEntry[] = [];
  let at = 0;
  for (let i = 0; i < count; i++) {
    if (at + 46 > directory.byteLength || directory.getUint32(at, true) !== CD_SIG) {
      throw new ZipError("This archive's index is damaged.");
    }
    const flags = directory.getUint16(at + 8, true);
    const nameLength = directory.getUint16(at + 28, true);
    const extraLength = directory.getUint16(at + 30, true);
    const commentLength = directory.getUint16(at + 32, true);
    entries.push({
      name: names.decode(
        new Uint8Array(directory.buffer, directory.byteOffset + at + 46, nameLength)
      ),
      method: directory.getUint16(at + 10, true),
      compressedSize: directory.getUint32(at + 20, true),
      uncompressedSize: directory.getUint32(at + 24, true),
      headerOffset: directory.getUint32(at + 42, true),
      encrypted: (flags & FLAG_ENCRYPTED) !== 0,
    });
    at += 46 + nameLength + extraLength + commentLength;
  }
  return entries;
}

/**
 * One entry's bytes.
 *
 * The local header has to be read even though the central directory
 * already described the entry: only the local copy says how long its
 * own extra field is, and that is what the data starts after.
 */
export async function readZipEntry(file: Blob, entry: ZipEntry): Promise<Bytes> {
  if (entry.encrypted) {
    throw new ZipError(`"${entry.name}" is password-protected.`);
  }
  if (entry.method !== METHOD_STORED && entry.method !== METHOD_DEFLATE) {
    throw new ZipError(
      `"${entry.name}" uses a compression method this reader can't open.`
    );
  }

  const header = new DataView(
    await file.slice(entry.headerOffset, entry.headerOffset + 30).arrayBuffer()
  );
  if (header.byteLength < 30 || header.getUint32(0, true) !== LFH_SIG) {
    throw new ZipError(`"${entry.name}" is missing from the archive.`);
  }
  const start =
    entry.headerOffset +
    30 +
    header.getUint16(26, true) +
    header.getUint16(28, true);
  const raw = file.slice(start, start + entry.compressedSize);

  if (entry.method === METHOD_STORED) {
    return new Uint8Array(await raw.arrayBuffer());
  }
  const inflated = raw
    .stream()
    .pipeThrough(new DecompressionStream("deflate-raw"));
  return new Uint8Array(await new Response(inflated).arrayBuffer());
}
