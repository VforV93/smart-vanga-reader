import { HelpCircle, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { useMedia } from "@/hooks/use-media";
import {
  backArrow,
  backSide,
  forwardArrow,
  forwardSide,
  readReaderPrefs,
} from "@/lib/reader-prefs";
import { cn } from "@/lib/utils";

/**
 * Top-right "?" chip that reveals a centred info panel explaining how
 * the app works. Hover opens transiently; click pins it (with an X to
 * close, plus ESC / outside-click). The 150 ms grace window between
 * the button and the panel lets the mouse travel to it without the
 * hover collapsing.
 */
export function HelpPanel({ onReplayTour }: { onReplayTour?: () => void }) {
  const [pinned, setPinned] = useState(false);
  const [hovering, setHovering] = useState(false);
  // Teach the input the device actually has — same media query the
  // reader uses to switch on its touch behaviours.
  const touch = useMedia("(pointer: coarse)");
  const open = pinned || hovering;
  // The legend has to describe the reader as the user has configured it —
  // "tap right side" is a lie once forward has been moved to the left.
  // Re-read on each open: the settings live in the reader's cookie and
  // may have changed since this page was first rendered.
  const [prefs, setPrefs] = useState(readReaderPrefs);
  useEffect(() => {
    if (open) setPrefs(readReaderPrefs());
  }, [open]);
  const swipeKeys = prefs.vertical
    ? prefs.invert ? "Swipe ↓ / ↑" : "Swipe ↑ / ↓"
    : prefs.invert ? "Swipe → / ←" : "Swipe ← / →";

  const btnRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | null>(null);

  const startHover = () => {
    if (closeTimer.current) window.clearTimeout(closeTimer.current);
    setHovering(true);
  };
  const endHover = () => {
    if (closeTimer.current) window.clearTimeout(closeTimer.current);
    closeTimer.current = window.setTimeout(() => setHovering(false), 150);
  };
  // An explicit close must clear BOTH states. Dropping only `pinned`
  // leaves `hovering` latched — the cursor is inside the panel when the
  // X is clicked, and on touch devices the synthetic mouseenter never
  // gets a matching mouseleave at all — so the panel would linger.
  const close = () => {
    if (closeTimer.current) window.clearTimeout(closeTimer.current);
    setPinned(false);
    setHovering(false);
  };

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPinned(false);
        setHovering(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  useEffect(() => {
    if (!pinned) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (btnRef.current?.contains(t) || panelRef.current?.contains(t)) return;
      close();
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [pinned]);

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        onClick={() => (pinned ? close() : setPinned(true))}
        onMouseEnter={startHover}
        onMouseLeave={endHover}
        aria-label="How it works"
        aria-expanded={open}
        aria-haspopup="dialog"
        data-tour="help"
        className={cn(
          "fixed right-4 top-4 z-30 inline-flex h-10 w-10 items-center justify-center rounded-full border border-border bg-card text-muted-foreground transition-colors",
          "hover:border-primary/50 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary",
          (pinned || open) && "border-primary/50 text-primary"
        )}
      >
        <HelpCircle className="h-5 w-5" />
      </button>

      {open && (
        <div
          className="pointer-events-none fixed inset-0 z-20 grid place-items-center px-4"
        >
          {/* Backdrop only appears when pinned — hover should feel light. */}
          {pinned && (
            <div className="pointer-events-auto absolute inset-0 bg-black/40 backdrop-blur-sm" />
          )}
          <div
            ref={panelRef}
            role="dialog"
            aria-modal={pinned}
            aria-label="How it works"
            onMouseEnter={startHover}
            onMouseLeave={endHover}
            className={cn(
              "pointer-events-auto relative z-10 w-full max-w-md rounded-lg border border-border bg-card p-6 shadow-xl",
              "duration-150 animate-in fade-in zoom-in-95"
            )}
          >
            {pinned && (
              <button
                type="button"
                onClick={close}
                aria-label="Close"
                className="absolute right-3 top-3 rounded-md p-1 text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
              >
                <X className="h-4 w-4" />
              </button>
            )}

            <h2 className="text-lg font-semibold tracking-tight">
              How it works
            </h2>

            <ol className="mt-4 space-y-3 text-sm">
              <Step n={1} title="Open a chapter">
                Drop in a CBZ or a folder of images. Your comic stays on
                this device, and only the pages Vanga hasn't panelled
                before are sent to be looked at.
              </Step>
              <Step n={2} title="Vanga looks at it">
                Every panel and speech balloon in the chapter is detected
                automatically.
              </Step>
              <Step n={3} title="Read panel by panel">
                The reader zooms into each panel and reveals bubbles
                one at a time, so you never hunt for the next line.
              </Step>
            </ol>

            <div className="mt-5 border-t border-border pt-4">
              <p className="mb-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
                {touch ? "In the reader" : "Keyboard"}
              </p>
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                {touch ? (
                  <>
                    <Key>Tap {forwardSide(prefs)} side</Key>
                    <span className="text-muted-foreground">
                      next bubble / panel
                    </span>
                    <Key>Tap {backSide(prefs)} side</Key>
                    <span className="text-muted-foreground">back</span>
                    <Key>{swipeKeys}</Key>
                    <span className="text-muted-foreground">
                      {prefs.panelScroll
                        ? "next / previous panel"
                        : "next / previous page"}
                    </span>
                    <Key>⛶</Key>
                    <span className="text-muted-foreground">
                      toggle full-page view
                    </span>
                    <Key>⚙</Key>
                    <span className="text-muted-foreground">
                      layers + control settings
                    </span>
                  </>
                ) : (
                  <>
                    <Key>{forwardArrow(prefs)} · Space</Key>
                    <span className="text-muted-foreground">
                      next bubble / panel
                    </span>
                    <Key>{backArrow(prefs)}</Key>
                    <span className="text-muted-foreground">back</span>
                    <Key>Shift + ← / →</Key>
                    {/* Shift+arrow follows the same direction mapping as a
                        bare arrow, so the order flips with the preference. */}
                    <span className="text-muted-foreground">
                      {prefs.invert ? "next / previous page" : "previous / next page"}
                    </span>
                    <Key>F</Key>
                    <span className="text-muted-foreground">
                      toggle full-page view
                    </span>
                    <Key>R</Key>
                    <span className="text-muted-foreground">restart panel</span>
                    <Key>S</Key>
                    <span className="text-muted-foreground">
                      layers + control settings
                    </span>
                  </>
                )}
              </dl>
            </div>

            {onReplayTour && (
              <button
                type="button"
                onClick={() => {
                  close();
                  onReplayTour();
                }}
                className="mt-4 text-xs font-medium text-primary transition-colors hover:text-primary/80"
              >
                Replay the guided tour →
              </button>
            )}
          </div>
        </div>
      )}
    </>
  );
}

function Step({
  n,
  title,
  children,
}: {
  n: number;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <li className="flex gap-3">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-primary text-xs font-semibold text-primary-foreground">
        {n}
      </span>
      <div>
        <p className="font-medium">{title}</p>
        <p className="text-muted-foreground">{children}</p>
      </div>
    </li>
  );
}

function Key({ children }: { children: React.ReactNode }) {
  return (
    <kbd className="rounded border border-border bg-secondary px-1.5 py-0.5 font-mono text-[11px] leading-none text-foreground">
      {children}
    </kbd>
  );
}
