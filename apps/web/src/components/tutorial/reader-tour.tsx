import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { SpeechBalloon } from "@/components/tutorial/balloon";
import { TutorialMask } from "@/components/tutorial/mask";
import { track } from "@/lib/analytics";
import { useMedia } from "@/hooks/use-media";
import {
  backSide,
  forwardArrow,
  forwardSide,
  forwardSwipe,
  readReaderPrefs,
  type ReaderPrefs,
} from "@/lib/reader-prefs";
import { onReaderEvent, sendReaderCommand } from "@/lib/tutorial";
import { cn } from "@/lib/utils";

/**
 * Reader half of the tour. No backdrop — the whole point is that the
 * user drives the real reader while the mask narrates from the corner.
 * Steps that ask for an interaction advance on the matching event from
 * the reader's embedding bridge; every balloon also carries a button
 * that performs the action, so touch users are never stuck on a
 * keyboard-only instruction.
 *
 * Every line is a function of the input the reader actually has: the
 * device (keys vs taps) and the control preferences the user has set. A
 * left-handed reader who has moved "forward" to the left side is told to
 * tap left — and because the prefs arrive live over the bridge, changing
 * them mid-tour re-types the balloon with the new instruction.
 */

type StepCtx = { touch: boolean; prefs: ReaderPrefs };

type Step = {
  text: (ctx: StepCtx) => string;
  /** Reader event that advances this step, when it's interaction-gated. */
  waitFor?: "reveal" | "fullpage" | "settings";
  /** Offer to open the phone-width "Advanced settings" disclosure. */
  opensAdvanced?: boolean;
};

const STEPS: Step[] = [
  {
    text: ({ touch, prefs }) =>
      "A real page, and you're zoomed straight into its first panel. " +
      "The dialogue sleeps under my paper covers. " +
      (touch
        ? `Tap the ${forwardSide(prefs)} side of the screen to wake the ` +
          "first balloon."
        : `Click the panel, or press ${forwardArrow(prefs)}, to wake the ` +
          "first balloon."),
    waitFor: "reveal",
  },
  {
    text: ({ touch, prefs }) =>
      "See? Only the text was hidden, never the art. That is my one " +
      "rule: you set the pace, and the page cannot spoil itself. " +
      (touch
        ? `Tap ${forwardSide(prefs)} to keep going, tap ${backSide(prefs)} ` +
          `to step back, and ${forwardSwipe(prefs)} to ` +
          (prefs.panelScroll ? "skim on by panel." : "flip to the next page.")
        : "Keep clicking to walk panel by panel through the whole chapter." +
          (prefs.vertical
            ? ` Your wheel works too: scroll ${prefs.invert ? "up" : "down"} ` +
              (prefs.panelScroll ? "to skim panels." : "to turn pages.")
            : "")),
  },
  {
    text: ({ touch }) =>
      "Some pages deserve to be seen whole. " +
      (touch
        ? "Tap the ⛶ button below to switch to the full page, or let me " +
          "do it for you."
        : "Press F to switch to the full page, or let me do it for you."),
    waitFor: "fullpage",
  },
  {
    text: ({ touch }) =>
      touch
        ? "The full page: covers off. Swipe, or tap an edge, to turn it; " +
          "⛶ dives back into the panels. One more secret: open my " +
          "Settings with the ⚙ button below."
        : "The full page: covers off, arrows at the sides to turn it, F " +
          "to dive back into the panels. One more secret: open my " +
          "Settings with the ⚙ button below, or S.",
    waitFor: "settings",
  },
  {
    text: () =>
      "Layers first: everything my eye caught. Panels, text, characters, " +
      "faces… Tick a row to show or hide it. The rows marked “reveal” are " +
      "the ones I uncover in reading order.",
  },
  {
    // On a phone the controls hide behind "Advanced settings", so the
    // balloon carries a button that opens them (see the command below).
    opensAdvanced: true,
    text: ({ touch }) =>
      (touch
        ? "Under the layers, tap “Advanced settings”. "
        : "And below them, Controls. ") +
      "That is where you bend me to your hands: which side moves you on, " +
      "which way scrolling runs. Take a look when you have a moment.",
  },
  {
    text: () =>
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
  // The reader's own control preferences. Seeded from the cookie so the
  // very first line is already phrased correctly, then kept current by
  // the reader's "prefs" event — including while the settings sheet is
  // open in front of us.
  const [prefs, setPrefs] = useState(readReaderPrefs);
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
      if (e.event === "prefs") {
        const { invert, vertical, panelScroll } = e;
        setPrefs({ invert, vertical, panelScroll });
      }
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
        text={step.text({ touch, prefs })}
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
            Open settings
          </button>
        )}
        {step.opensAdvanced && touch && (
          <button
            type="button"
            className="tour-btn"
            onClick={() => {
              sendReaderCommand(frame.current, { cmd: "advanced", open: true });
              focusReader();
            }}
          >
            Show me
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
