import { Library } from "lucide-react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";

/**
 * The one bar every library screen keeps: the way home, and the way to
 * the folders. The static logo rather than the home page's living mask —
 * a mascot that follows the pointer belongs on a landing page, not above
 * a shelf someone is trying to read.
 *
 * `onFolders` is absent on the series page, where the panel would open
 * over a screen that can't act on it.
 */
export function TopBar({ onFolders }: { onFolders: (() => void) | null }) {
  return (
    <header className="sticky top-0 z-30 border-b border-border/60 bg-background/85 backdrop-blur-md">
      <div className="mx-auto flex w-full max-w-7xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
        <Link
          to="/"
          className="flex items-center gap-2.5 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          <img src="/logo-64.png" alt="" className="h-7 w-7" />
          <span className="text-sm font-semibold tracking-tight">
            Vanga - eManga Reader
          </span>
        </Link>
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
