import { useEffect, useState } from "react";

import { cn } from "@/lib/utils";

export type BalloonTail = "top" | "left" | "right" | "bottom-left";

/**
 * Manga speech balloon: paper fill, heavy ink border, a wedge tail
 * pointing at whoever is speaking (the mask), and a typewriter reveal.
 * Children (the step's buttons) fade in once the line is fully typed;
 * clicking the balloon skips straight to the end of the line.
 */
export function SpeechBalloon({
  text,
  tail = "bottom-left",
  children,
  className,
}: {
  text: string;
  tail?: BalloonTail;
  children?: React.ReactNode;
  className?: string;
}) {
  const [shown, setShown] = useState(0);
  const done = shown >= text.length;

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
      className={cn("tour-balloon", `tour-balloon--tail-${tail}`, className)}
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
      <BalloonTailWedge tail={tail} />
    </div>
  );
}

/**
 * The tail is two paths: a fill wedge that overlaps the balloon body
 * (hiding the border segment beneath it) and a stroke drawn only on the
 * wedge's long sides, so its base merges seamlessly into the balloon.
 */
function BalloonTailWedge({ tail }: { tail: BalloonTail }) {
  if (tail === "top") {
    return (
      <svg className="tour-balloon-tail tour-balloon-tail--top" viewBox="0 0 44 40" aria-hidden>
        <path d="M8 36 L20 4 L36 36 Z" className="tail-fill" />
        <path d="M8 34 L20 4 L36 34" className="tail-stroke" />
      </svg>
    );
  }
  if (tail === "left") {
    return (
      <svg className="tour-balloon-tail tour-balloon-tail--left" viewBox="0 0 40 44" aria-hidden>
        <path d="M36 8 L4 20 L36 36 Z" className="tail-fill" />
        <path d="M34 8 L4 20 L34 36" className="tail-stroke" />
      </svg>
    );
  }
  if (tail === "right") {
    return (
      <svg className="tour-balloon-tail tour-balloon-tail--right" viewBox="0 0 40 44" aria-hidden>
        <path d="M4 8 L36 20 L4 36 Z" className="tail-fill" />
        <path d="M6 8 L36 20 L6 36" className="tail-stroke" />
      </svg>
    );
  }
  return (
    <svg className="tour-balloon-tail tour-balloon-tail--bottom-left" viewBox="0 0 44 42" aria-hidden>
      <path d="M8 4 L14 38 L36 4 Z" className="tail-fill" />
      <path d="M8 6 L14 38 L36 6" className="tail-stroke" />
    </svg>
  );
}
