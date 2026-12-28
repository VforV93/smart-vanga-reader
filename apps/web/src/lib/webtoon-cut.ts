/**
 * Cutting a webtoon again, this time where nothing is drawn.
 *
 * Sites cut the drawing at a fixed height, through panels and balloons, and the
 * detector then sees halves of both. The images are joined here and cut only at
 * blank gaps. A scene without a gap stays one tall piece: the worker slides a
 * window down it (`svr.detect.tall_page`), and the reader scrolls, so neither
 * needs it to be short.
 *
 * The joined drawing never exists as one image. An episode can be 300,000 pixels
 * high, far past what a canvas can hold.
 */

/** A row whose brightness varies less than this has nothing drawn on it. */
const BLANK_CONTRAST = 4;
/** Fewer blank rows than this are not a gap. */
const MIN_GAP = 10;

/** Piece heights, as a share of the width. The gap is looked for in between. */
const MIN_HEIGHT = 0.6;
const GOOD_HEIGHT = 2;
/** Without any gap a piece is cut here after all: canvases have a size limit,
 *  in height everywhere and in pixels on an iPhone (16.7 million). */
const MAX_HEIGHT_PX = 16000;
const MAX_PIXELS = 16_000_000;

/** Rows read at once, so one very long image doesn't need one very long canvas. */
const READ_ROWS = 2048;

const JPEG_QUALITY = 0.92;

/** Pieces drawn at once: each holds a canvas and a decoded image. */
const DRAW_CONCURRENCY = 4;

export interface Piece {
  blob: Blob;
  width: number;
  height: number;
}

/** One image of the upload and where it sits in the joined drawing. */
interface Part {
  blob: Blob;
  top: number;
  height: number;
}

export async function cutAtGaps(
  images: Piece[],
  onProgress: (p: { done: number; total: number }) => void
): Promise<Piece[]> {
  const width = commonWidth(images);
  const parts: Part[] = [];
  const blank: boolean[] = [];
  for (const image of images) {
    const height = Math.round((image.height * width) / image.width);
    parts.push({ blob: image.blob, top: blank.length, height });
    const bitmap = await createImageBitmap(image.blob);
    for (const row of blankRows(bitmap, width, height)) blank.push(row);
    bitmap.close();
  }

  const cuts = findPieces(blank, width);
  const pieces = new Array<Piece>(cuts.length);
  let next = 0;
  let done = 0;
  const worker = async () => {
    for (let i = next++; i < cuts.length; i = next++) {
      pieces[i] = await draw(parts, width, ...cuts[i]);
      onProgress({ done: ++done, total: cuts.length });
    }
  };
  await Promise.all(Array.from({ length: DRAW_CONCURRENCY }, worker));
  return pieces;
}

/** Where each piece starts and ends, given which rows of the drawing are blank. */
export function findPieces(blank: boolean[], width: number): [number, number][] {
  const gaps = findGaps(blank);
  const tallest = Math.min(MAX_HEIGHT_PX, Math.floor(MAX_PIXELS / width));
  const pieces: [number, number][] = [];
  let top = 0;
  while (blank.length - top > GOOD_HEIGHT * width) {
    const ahead = gaps.filter((g) => g.middle >= top + MIN_HEIGHT * width);
    const near = ahead.filter((g) => g.middle <= top + GOOD_HEIGHT * width);
    const gap = near.length
      ? near.reduce((best, g) => (g.rows > best.rows ? g : best))
      : ahead[0];
    const bottom = Math.min(gap?.middle ?? blank.length, top + tallest);
    pieces.push([top, bottom]);
    top = bottom;
  }
  if (top < blank.length) pieces.push([top, blank.length]);
  return pieces;
}

function findGaps(blank: boolean[]): { rows: number; middle: number }[] {
  const gaps = [];
  let start = 0;
  for (let y = 0; y <= blank.length; y++) {
    if (blank[y]) continue;
    const rows = y - start;
    if (rows >= MIN_GAP) gaps.push({ rows, middle: start + Math.floor(rows / 2) });
    start = y + 1;
  }
  return gaps;
}

/** A cover or a credits page may differ; the drawing itself has one width. */
function commonWidth(images: Piece[]): number {
  const counts = new Map<number, number>();
  for (const { width } of images) counts.set(width, (counts.get(width) ?? 0) + 1);
  return [...counts].reduce((best, entry) => (entry[1] > best[1] ? entry : best))[0];
}

function* blankRows(bitmap: ImageBitmap, width: number, height: number) {
  const scale = bitmap.height / height;
  for (let top = 0; top < height; top += READ_ROWS) {
    const rows = Math.min(READ_ROWS, height - top);
    const { context } = whiteCanvas(width, rows);
    context.drawImage(
      bitmap, 0, top * scale, bitmap.width, rows * scale, 0, 0, width, rows
    );
    const { data } = context.getImageData(0, 0, width, rows);
    for (let y = 0; y < rows; y++) {
      let sum = 0;
      let squares = 0;
      for (let i = y * width * 4; i < (y + 1) * width * 4; i += 4) {
        const light = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
        sum += light;
        squares += light * light;
      }
      const mean = sum / width;
      yield squares / width - mean * mean < BLANK_CONTRAST * BLANK_CONTRAST;
    }
  }
}

async function draw(
  parts: Part[], width: number, top: number, bottom: number
): Promise<Piece> {
  const { canvas, context } = whiteCanvas(width, bottom - top);
  for (const part of parts) {
    if (part.top >= bottom || part.top + part.height <= top) continue;
    const bitmap = await createImageBitmap(part.blob);
    context.drawImage(bitmap, 0, part.top - top, width, part.height);
    bitmap.close();
  }
  const blob = await new Promise<Blob>((resolve, reject) =>
    canvas.toBlob(
      (b) => (b ? resolve(b) : reject(new Error("The browser couldn't save an image."))),
      "image/jpeg",
      JPEG_QUALITY
    )
  );
  return { blob, width, height: bottom - top };
}

/** White, because that is what a transparent PNG is shown on. */
export function whiteCanvas(width: number, height: number) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d", { willReadFrequently: true })!;
  context.fillStyle = "white";
  context.fillRect(0, 0, width, height);
  return { canvas, context };
}
