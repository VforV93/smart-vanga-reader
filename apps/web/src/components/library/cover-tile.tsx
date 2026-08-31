import type { CSSProperties, ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * A cover, or the stand-in for one.
 *
 * The stand-in is the interesting half. A shelf assembled from folders
 * has plenty of series with no picture anywhere, and a grid of identical
 * grey placeholders is the thing that makes a library look unfinished —
 * so each one is tinted from its own name instead. Deterministic, so a
 * series is the same colour on every visit and starts to be recognisable
 * by it.
 */
export function CoverTile({
  cover,
  name,
  glyph,
  scrim,
  children,
}: {
  cover: string | null;
  name: string;
  /** Size class for the placeholder letter — the tile has no fixed size. */
  glyph: string;
  /** Darkens the foot of the cover, for tiles that print a title on it. */
  scrim: boolean;
  children?: ReactNode;
}) {
  return (
    <div className="shelf-tile aspect-[2/3] w-full" data-scrim={scrim}>
      {cover ? (
        <img
          src={cover}
          alt=""
          className="absolute inset-0 h-full w-full object-cover"
        />
      ) : (
        <div
          className="shelf-blank absolute inset-0 grid place-items-center"
          style={tint(name)}
        >
          <span
            className={cn("select-none font-black text-white/[0.13]", glyph)}
          >
            {initial(name)}
          </span>
        </div>
      )}
      {children}
    </div>
  );
}

/**
 * A hue from the name. Spread over the whole wheel so that series next
 * to each other on the shelf rarely land on the same colour.
 */
function tint(name: string): CSSProperties {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = (hash * 31 + name.charCodeAt(i)) % 360;
  }
  return { "--tint": String(hash) } as CSSProperties;
}

/** `Array.from` so an emoji or a CJK name yields one whole character. */
function initial(name: string): string {
  return (Array.from(name)[0] ?? "?").toUpperCase();
}
