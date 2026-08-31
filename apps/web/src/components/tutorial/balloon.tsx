import { useEffect, useState } from "react";

import { cn } from "@/lib/utils";

export type BalloonTail =
  | "top"
  | "top-left"
  | "left"
  | "right"
  | "bottom-left"
  | "bottom-right";

// Written out literally — the tail rules live in @layer components, and
// Tailwind only emits a layered class whose full name appears somewhere
// in the scanned source. A `tour-balloon-tail--${tail}` template would
// get every variant purged.
const TAIL_CLASS: Record<BalloonTail, string> = {
  top: "tour-balloon-tail--top",
  "top-left": "tour-balloon-tail--top-left",
  left: "tour-balloon-tail--left",
  right: "tour-balloon-tail--right",
  "bottom-left": "tour-balloon-tail--bottom-left",
  "bottom-right": "tour-balloon-tail--bottom-right",
};

/**
 * Manga thought-cloud balloon: paper fill, heavy ink border, a blobby
 * cloud outline, and a trail of floating circles pointing at whoever is
 * speaking (the mask), plus a typewriter reveal. Children (the step's
 * buttons) fade in once the line is fully typed; clicking the balloon
 * skips straight to the end of the line. `onSpeakingChange` reports
 * whether the line is still being typed, so the mask can visibly speak.
 */
export function SpeechBalloon({
  text,
  tail = "bottom-left",
  children,
  className,
  onSpeakingChange,
}: {
  text: string;
  tail?: BalloonTail;
  children?: React.ReactNode;
  className?: string;
  onSpeakingChange?: (speaking: boolean) => void;
}) {
  const [shown, setShown] = useState(0);
  const done = shown >= text.length;

  // The cleanup is what stops a balloon that goes away mid-line from
  // leaving the mask flaring its speech lines for ever after: a greeting
  // that expires on its timer, or a tour step that closes, unmounts the
  // balloon without `done` ever flipping.
  useEffect(() => {
    onSpeakingChange?.(!done);
    return () => onSpeakingChange?.(false);
  }, [done, onSpeakingChange]);

  useEffect(() => {
    setShown(0);
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setShown(text.length);
      return;
    }
    const timer = window.setInterval(() => {
      setShown((n) => {
        if (n >= text.length) {
          window.clearInterval(timer);
          return n;
        }
        return n + 1;
      });
    }, 14);
    return () => window.clearInterval(timer);
  }, [text]);

  return (
    <div
      className={cn("tour-balloon", className)}
      onClick={() => setShown(text.length)}
      role="dialog"
      aria-label="Tutorial"
    >
      <p className="tour-balloon-text">
        {/* The full line reserves the space; the invisible remainder keeps
            the balloon from growing as letters land. */}
        <span aria-hidden={!done}>{text.slice(0, shown)}</span>
        {!done && <span className="invisible">{text.slice(shown)}</span>}
      </p>
      {children && (
        <div
          className={cn(
            "mt-3 flex flex-wrap items-center gap-2 transition-opacity duration-200",
            done ? "opacity-100" : "pointer-events-none opacity-0"
          )}
        >
          {children}
        </div>
      )}
      <div className={cn("tour-balloon-tail", TAIL_CLASS[tail])} aria-hidden>
        <span className="tail-dot tail-dot--lg" />
        <span className="tail-dot tail-dot--md" />
        <span className="tail-dot tail-dot--sm" />
      </div>
    </div>
  );
}
