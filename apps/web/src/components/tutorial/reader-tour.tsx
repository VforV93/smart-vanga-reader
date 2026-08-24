import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { SpeechBalloon } from "@/components/tutorial/balloon";
import { TutorialMask } from "@/components/tutorial/mask";
import { track } from "@/lib/analytics";
import { onReaderEvent, sendReaderCommand } from "@/lib/tutorial";
import { cn } from "@/lib/utils";

/**
 * Reader half of the tour. No backdrop — the whole point is that the
 * user drives the real reader while the mask narrates from the corner.
 * Steps that ask for an interaction advance on the matching event from
 * the reader's embedding bridge; every balloon also carries a button
 * that performs the action, so touch users are never stuck on a
 * keyboard-only instruction.
 */

type Step = {
  text: string;
  /** Touch-device phrasing; falls back to `text` when absent. */
  touchText?: string;
  /** Reader event that advances this step, when it's interaction-gated. */
  waitFor?: "reveal" | "fullpage" | "settings";
};

const STEPS: Step[] = [
  {
    text:
      "A real page, and you're zoomed straight into its first panel. " +
      "The dialogue sleeps under my paper covers. Click the panel, or " +
      "press →, to wake the first balloon.",
    touchText:
      "A real page, and you're zoomed straight into its first panel. " +
      "The dialogue sleeps under my paper covers. Tap the middle of " +
      "the panel to wake the first balloon.",
    waitFor: "reveal",
  },
  {
    text:
      "See? Only the text was hidden, never the art. That is my one " +
      "rule: you set the pace, and the page cannot spoil itself. Keep " +
      "clicking to walk panel by panel through the whole chapter.",
    touchText:
      "See? Only the text was hidden, never the art. That is my one " +
      "rule: you set the pace, and the page cannot spoil itself. Keep " +
      "tapping to walk the whole chapter; a tap on the left edge " +
      "steps you back.",
  },
  {
    text:
      "Some pages deserve to be seen whole. Press F to switch to the " +
      "full page, or let me do it for you.",
    touchText:
      "Some pages deserve to be seen whole. Tap the ⛶ button below to " +
      "switch to the full page, or let me do it for you.",
    waitFor: "fullpage",
  },
  {
    text:
      "The full page: covers off, arrows at the sides to turn it, F to " +
      "dive back into the panels. One more secret: open my Layers " +
      "panel with the ⚙ button below, or S.",
    touchText:
      "The full page: covers off. Swipe, or tap an edge, to turn it; " +
      "⛶ dives back into the panels. One more secret: open my Layers " +
      "panel with the ⚙ button below.",
    waitFor: "settings",
  },
  {
    text:
      "Everything my eye caught, in rows: panels, text, characters, " +
      "faces… Tick a row to show or hide it. Drop the covers to scroll " +
      "clean pages, or keep them for the reveal. Rows marked “reveal” " +
      "are the ones I uncover in reading order.",
  },
  {
    text:
      "That's the whole trick. This chapter is yours now. Finish it, " +
      "then go summon your own. I'll be waiting on the home page.",
  },
];

export function ReaderTour({
  frame,
}: {
  frame: React.RefObject<HTMLIFrameElement>;
}) {
  const navigate = useNavigate();
  const [idx, setIdx] = useState(0);
  const [closed, setClosed] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  // Mirrors whether the reader's layers sheet is open. On phones the
  // sheet spans the full width right where the narrator stands, so the
  // mask and balloon step up to the top of the screen while it's out.
  const [sheetOpen, setSheetOpen] = useState(false);
  const narrow = useMedia("(max-width: 640px)");
  // The narration speaks the input the user actually has: keys on
  // desktop, taps/swipes and the HUD buttons on touch devices. Same
  // media query the reader uses to pick its touch behaviours — tracked
  // live, not sampled at load, so toggling DevTools device emulation
  // (or docking a tablet) flips the wording on the next step.
  const touch = useMedia("(pointer: coarse)");
  const step = STEPS[idx];
  const last = idx === STEPS.length - 1;

  useEffect(() => {
    if (closed) return;
    return onReaderEvent((e) => {
      if (e.event === "settings") setSheetOpen(e.open);
      if (step.waitFor && e.event === step.waitFor) {
        // "fullpage" also fires on the way out and "settings" on close;
        // either way the user has found the control, which is the lesson.
        setIdx((i) => i + 1);
      }
    });
  }, [step, closed]);

  const focusReader = () => frame.current?.contentWindow?.focus();
  const dismiss = (reason: "done" | "skipped") => {
    track(reason === "done" ? "tutorial_completed" : "tutorial_skipped", {
      step: idx,
    });
    setClosed(true);
    focusReader();
  };

  if (closed) return null;

  const lifted = sheetOpen && narrow;

  return (
    <div
      className={cn(
        "pointer-events-none fixed inset-x-0 z-10 flex gap-1 px-3",
        lifted ? "top-14 items-start" : "bottom-20 items-end sm:bottom-12"
      )}
    >
      <TutorialMask className="tour-mask--sm shrink-0" speaking={speaking} />
      <SpeechBalloon
        text={touch && step.touchText ? step.touchText : step.text}
        tail={lifted ? "left" : "bottom-left"}
        className={cn("pointer-events-auto max-w-sm", !lifted && "mb-16")}
        key={idx}
        onSpeakingChange={setSpeaking}
      >
        {step.waitFor === "fullpage" && (
          <button
            type="button"
            className="tour-btn"
            onClick={() => {
              sendReaderCommand(frame.current, { cmd: "fullpage" });
              focusReader();
            }}
          >
            Do it for me
          </button>
        )}
        {step.waitFor === "settings" && (
          <button
            type="button"
            className="tour-btn"
            onClick={() => {
              sendReaderCommand(frame.current, { cmd: "settings", open: true });
              focusReader();
            }}
          >
            Open layers
          </button>
        )}
        {!step.waitFor && !last && (
          <button
            type="button"
            className="tour-btn"
            onClick={() => {
              setIdx(idx + 1);
              focusReader();
            }}
          >
            Next
          </button>
        )}
        {last && (
          <>
            <button
              type="button"
              className="tour-btn"
              onClick={() => dismiss("done")}
            >
              Keep reading
            </button>
            <button
              type="button"
              className="tour-btn tour-btn--ghost"
              onClick={() => {
                track("tutorial_completed", { step: idx });
                navigate("/");
              }}
            >
              Back home
            </button>
          </>
        )}
        {step.waitFor && (
          <span className="tour-waiting" aria-hidden>
            …
          </span>
        )}
        {!last && (
          <button
            type="button"
            aria-label="Dismiss the guide"
            className="tour-balloon-close"
            onClick={() => dismiss("skipped")}
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
      </SpeechBalloon>
    </div>
  );
}

/** Live media-query match — re-renders when it flips. */
function useMedia(query: string) {
  const [matches, setMatches] = useState(
    () => window.matchMedia(query).matches
  );
  useEffect(() => {
    const mq = window.matchMedia(query);
    setMatches(mq.matches);
    const onChange = () => setMatches(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [query]);
  return matches;
}
