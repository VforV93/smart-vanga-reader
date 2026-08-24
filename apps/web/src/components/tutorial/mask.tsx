import { useEffect, useRef } from "react";

import { cn } from "@/lib/utils";

// Radiating emphasis strokes drawn around the mask while it speaks —
// classic manga "this one is talking" lines. Alternating lengths, laid
// out once at module load.
const BURST_LINES = Array.from({ length: 10 }, (_, i) => {
  const angle = ((i * 36 + 10) * Math.PI) / 180;
  const inner = 42;
  const outer = i % 2 === 0 ? 50 : 46.5;
  return {
    x1: 50 + inner * Math.cos(angle),
    y1: 50 + inner * Math.sin(angle),
    x2: 50 + outer * Math.cos(angle),
    y2: 50 + outer * Math.sin(angle),
  };
});

/**
 * The logo mask as the tour's narrator. It floats, tilts in 3D toward
 * the pointer so it appears to watch the user, and while `speaking` is
 * true a jittering burst of emphasis lines flares around it. All motion
 * stops under prefers-reduced-motion (guarded here and in index.css).
 */
export function TutorialMask({
  className,
  speaking = false,
}: {
  className?: string;
  speaking?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const onMove = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      const dx = e.clientX - (r.left + r.width / 2);
      const dy = e.clientY - (r.top + r.height / 2);
      // Normalised by viewport size so the tilt saturates gently at the
      // screen edges instead of by distance from the mask.
      el.style.setProperty("--mask-ry", `${(dx / window.innerWidth) * 38}deg`);
      el.style.setProperty("--mask-rx", `${(-dy / window.innerHeight) * 30}deg`);
    };
    window.addEventListener("pointermove", onMove);
    return () => window.removeEventListener("pointermove", onMove);
  }, []);

  return (
    <div ref={ref} className={cn("tour-mask", className)} aria-hidden>
      <svg
        className="tour-mask-burst"
        data-on={speaking || undefined}
        viewBox="0 0 100 100"
      >
        {BURST_LINES.map((l, i) => (
          <line key={i} x1={l.x1} y1={l.y1} x2={l.x2} y2={l.y2} />
        ))}
      </svg>
      <img src="/logo.png" alt="" draggable={false} />
    </div>
  );
}
