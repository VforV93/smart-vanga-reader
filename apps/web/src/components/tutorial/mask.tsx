import { useEffect, useRef } from "react";

import { cn } from "@/lib/utils";

/**
 * The logo mask as the tour's narrator. It floats, and tilts in 3D
 * toward the pointer so it appears to watch the user move. All motion
 * stops under prefers-reduced-motion (guarded here and in index.css).
 */
export function TutorialMask({ className }: { className?: string }) {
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
      <img src="/logo.png" alt="" draggable={false} />
    </div>
  );
}
