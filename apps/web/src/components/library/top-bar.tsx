import { Library } from "lucide-react";
import { Link } from "react-router-dom";

import { GreetingMask } from "@/components/greeting-mask";
import { Button } from "@/components/ui/button";

/**
 * The one bar every library screen keeps: the mask, the way home, and
 * the way to the folders.
 *
 * The logo here used to be a flat image, on the reasoning that a mascot
 * following your pointer belongs on a landing page and not above a
 * shelf you are trying to read. Half of that still holds, which is why
 * this one is logo-sized and doesn't float: the shelf stays the thing
 * on the page that moves. The other half was wrong. The character is
 * the app's face, and a library with no face on it reads like a
 * different, duller product than the page you arrived through.
 *
 * The mask answers clicks with a greeting, so the wordmark beside it
 * carries the link home — the two can't be one target, and a balloon
 * that fires as you navigate away would be a nuisance either way.
 *
 * `onFolders` is absent on the series page, where the panel would open
 * over a screen that can't act on it.
 */
export function TopBar({ onFolders }: { onFolders: (() => void) | null }) {
  return (
    <header className="sticky top-0 z-30 border-b border-border/60 bg-background/85 backdrop-blur-md">
      <div className="mx-auto flex w-full max-w-7xl items-center justify-between gap-4 px-4 py-2.5 sm:px-6">
        <div className="flex items-center gap-2.5">
          <GreetingMask
            enabled
            size="tour-mask--nav"
            placement="below"
            autoGreet="once-per-visit"
          />
          <Link
            to="/"
            className="rounded text-sm font-semibold tracking-tight transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            Vanga - eManga Reader
          </Link>
        </div>
        {onFolders && (
          <Button type="button" size="sm" variant="secondary" onClick={onFolders}>
            <Library className="h-3.5 w-3.5" />
            Folders
          </Button>
        )}
      </div>
    </header>
  );
}
