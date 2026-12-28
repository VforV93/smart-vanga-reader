/**
 * Telling a webtoon from a comic with pages.
 *
 * A webtoon is one long drawing that the site cut into images, usually at a
 * fixed height and straight through the art. Sizes don't give it away, because
 * every site picks its own and some match an ordinary page. What does is that
 * the drawing carries on: the last row of one image looks like the first row of
 * the next. Between two real pages that is close to never true.
 */

import { whiteCanvas } from "@/lib/webtoon-cut";

/** Each row is averaged down to this many colours, which evens out JPEG noise. */
const SAMPLES = 256;
/** Pixel rows averaged at each edge, for the same reason. */
const EDGE_ROWS = 2;

/** A row that varies less than this is a margin, and margins always match. */
const MIN_CONTRAST = 8;
/** How far apart two matching rows may be on average, out of 255. */
const MAX_DIFFERENCE = 25;
const MIN_CORRELATION = 0.85;

/**
 * The share of drawn cuts that must match. One match is enough in a short upload,
 * which may have only one cut; in a long one a single match is a coincidence, such
 * as two black pages in a row.
 */
const MIN_SHARE = 0.2;

/** Height over width past which an image is a strip, not a page. */
const STRIP_RATIO = 2.2;

/** The first and last row of one image, as red, green, blue for each sample. */
export interface Edges {
  width: number;
  height: number;
  top: Float32Array;
  bottom: Float32Array;
}

export function readEdges(bitmap: ImageBitmap): Edges {
  const { width, height } = bitmap;
  const rows = Math.min(EDGE_ROWS, height);
  const { context } = whiteCanvas(width, rows * 2);
  context.drawImage(bitmap, 0, 0, width, rows, 0, 0, width, rows);
  context.drawImage(bitmap, 0, height - rows, width, rows, 0, rows, width, rows);
  return {
    width,
    height,
    top: averageRow(context.getImageData(0, 0, width, rows).data, width),
    bottom: averageRow(context.getImageData(0, rows, width, rows).data, width),
  };
}

/** `edges` in reading order. */
export function isWebtoon(edges: Edges[]): boolean {
  // Some sites and rips keep the whole drawing in one or a few very long images.
  const strips = edges.filter((e) => e.height > e.width * STRIP_RATIO).length;
  if (strips * 2 >= edges.length) return true;

  let drawn = 0;
  let matching = 0;
  for (let i = 1; i < edges.length; i++) {
    const above = edges[i - 1];
    const below = edges[i];
    if (above.width !== below.width) continue;
    if (Math.max(contrast(above.bottom), contrast(below.top)) < MIN_CONTRAST) {
      continue;
    }
    drawn++;
    if (continues(above.bottom, below.top)) matching++;
  }
  return matching > 0 && matching >= drawn * MIN_SHARE;
}

/** Average RGBA pixel rows into `SAMPLES` colours. */
export function averageRow(rgba: ArrayLike<number>, width: number): Float32Array {
  const row = new Float32Array(SAMPLES * 3);
  const rows = rgba.length / 4 / width;
  for (let s = 0; s < SAMPLES; s++) {
    const from = Math.floor((s * width) / SAMPLES);
    const to = Math.max(from + 1, Math.floor(((s + 1) * width) / SAMPLES));
    for (let c = 0; c < 3; c++) {
      let sum = 0;
      for (let y = 0; y < rows; y++) {
        for (let x = from; x < to; x++) sum += rgba[(y * width + x) * 4 + c];
      }
      row[s * 3 + c] = sum / (rows * (to - from));
    }
  }
  return row;
}

function continues(a: Float32Array, b: Float32Array): boolean {
  let difference = 0;
  for (let i = 0; i < a.length; i++) difference += Math.abs(a[i] - b[i]);
  if (difference / a.length >= MAX_DIFFERENCE) return false;
  return correlation(brightness(a), brightness(b)) > MIN_CORRELATION;
}

/** The largest standard deviation among the three colour channels. */
function contrast(row: Float32Array): number {
  const channel = (c: number) =>
    Array.from({ length: SAMPLES }, (_, s) => row[s * 3 + c]);
  return Math.max(...[0, 1, 2].map((c) => Math.sqrt(covariance(channel(c), channel(c)))));
}

function brightness(row: Float32Array): number[] {
  return Array.from(
    { length: SAMPLES },
    (_, s) => (row[s * 3] + row[s * 3 + 1] + row[s * 3 + 2]) / 3
  );
}

function correlation(a: number[], b: number[]): number {
  const spread = Math.sqrt(covariance(a, a) * covariance(b, b));
  return spread > 0 ? covariance(a, b) / spread : 0;
}

function covariance(a: number[], b: number[]): number {
  const mean = (v: number[]) => v.reduce((sum, x) => sum + x, 0) / v.length;
  const [ma, mb] = [mean(a), mean(b)];
  return a.reduce((sum, x, i) => sum + (x - ma) * (b[i] - mb), 0) / a.length;
}
