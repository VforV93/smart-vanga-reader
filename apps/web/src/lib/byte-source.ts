/**
 * Bytes to read, wherever they happen to live.
 *
 * Unpacking a chapter never wants a whole container at once — it wants
 * the end of a zip's central directory, then one entry's local header,
 * then one page's compressed data. Those are byte ranges, and a range
 * is something a local file answers with `Blob.slice` and a remote file
 * answers with an HTTP Range request. Writing the pipeline against this
 * rather than against `Blob` is what lets the two share it.
 */

/**
 * Bytes we own outright.
 *
 * TypeScript distinguishes a view over a plain `ArrayBuffer` from one
 * that might be over a `SharedArrayBuffer`, and only the former can be
 * put in a Blob or handed to Web Crypto — which is all the bytes read
 * through a source are ever used for.
 */
export type Bytes = Uint8Array<ArrayBuffer>;

export interface ByteSource {
  readonly size: number;
  /** Absolute byte range [start, end), whole file when omitted. */
  bytes(start?: number, end?: number): Promise<Bytes>;
}

/** Anything already in this browser: a picked file, a stored page. */
export function blobSource(blob: Blob): ByteSource {
  return {
    size: blob.size,
    async bytes(start, end) {
      return new Uint8Array(await blob.slice(start, end).arrayBuffer());
    },
  };
}
