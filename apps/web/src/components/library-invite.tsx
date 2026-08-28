import { ArrowRight } from "lucide-react";
import type { CSSProperties } from "react";
import { Link } from "react-router-dom";

import { cn } from "@/lib/utils";

/**
 * The way to the shelf, offered on the page you land on before you have
 * one.
 *
 * It used to be a grey line in the footer, which is where you put
 * something people already know to look for — and the first person to
 * open the app never found it. So it is a card now, below the picker
 * and no smaller than it: a chapter at a time is the quick errand, a
 * connected folder is what someone with a collection actually wants.
 *
 * The three little books are the argument. The word "library" describes
 * nothing; the shelf motif at thumbnail size says what is on the other
 * side of the click, and they lift on hover exactly the way the real
 * covers do.
 */
export function LibraryInvite() {
  return (
    <Link
      to="/library"
      className="shelf-link shelf-field group block rounded-lg border border-primary/25 bg-card p-4 transition-colors hover:border-primary/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary sm:p-5"
    >
      <div className="flex items-center gap-4 sm:gap-5">
        <MiniShelf />
        <div className="min-w-0 flex-1 space-y-1.5">
          <h2 className="text-base font-semibold tracking-tight">
            Your library
          </h2>
          <p className="text-sm text-muted-foreground">
            Connect a folder of series and browse it like a shelf, with
            covers and where you left off.
          </p>
          <span className="inline-flex items-center gap-1.5 pt-0.5 text-sm font-medium text-primary">
            Set up your library
            <ArrowRight
              className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5"
              aria-hidden
            />
          </span>
        </div>
      </div>
    </Link>
  );
}

/**
 * Three books of unequal height, tinted the way a coverless series is
 * tinted on the real shelf — same tile, same paper edges, same lift.
 */
const BOOKS: { tint: number; height: string }[] = [
  { tint: 32, height: "h-14" },
  { tint: 214, height: "h-16" },
  { tint: 340, height: "h-[3.25rem]" },
];

function MiniShelf() {
  return (
    <div aria-hidden className="shelf-lift flex shrink-0 items-end gap-2.5">
      {BOOKS.map((book) => (
        <div
          key={book.tint}
          className={cn(
            "shelf-tile shelf-tile--mini shelf-blank w-[1.35rem]",
            book.height
          )}
          style={{ "--tint": String(book.tint) } as CSSProperties}
        />
      ))}
    </div>
  );
}
