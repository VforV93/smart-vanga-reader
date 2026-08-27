import { useEffect, useLayoutEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { SpeechBalloon, type BalloonTail } from "@/components/tutorial/balloon";
import { TutorialMask } from "@/components/tutorial/mask";
import { track } from "@/lib/analytics";
import {
  markTutorialSeen,
  resetTutorialReaderProgress,
} from "@/lib/tutorial";

/**
 * Home half of the first-visit tour: the mask introduces itself, points
 * at the (?) legend button (lit by a spotlight cutout in the dim layer),
 * then points at the card you open a chapter with, then hands off to
 * /tutorial where a bundled chapter demonstrates the reader. Modal on
 * purpose — the backdrop swallows clicks so the page can't change under
 * the tour.
 *
 * The third step used to spotlight a search box. It went with the search
 * itself: chapters now arrive as files the reader already has, which is
 * what the step in its place says.
 */

type Step = {
  /** CSS selector of the element to spotlight; none = centered scene. */
  target?: string;
  text: string;
  next: string;
};

const STEPS: Step[] = [
  {
    text:
      "Ah, a new reader. I am the Mask of Vanga. I look at a manga page " +
      "and see what others miss: every panel, every speech balloon. " +
      "Come, let me show you around.",
    next: "Show me",
  },
  {
    target: '[data-tour="help"]',
    text:
      "First, remember this: the (?) in the corner. Every key and trick " +
      "I'm about to teach you is written there, for the day you forget me.",
    next: "Got it",
  },
  {
    target: '[data-tour="open"]',
    text:
      "This is where your comics come in. A CBZ, or a folder of pages. " +
      "They stay on your machine; I only ask for the pages I have never " +
      "laid an eye on before.",
    next: "Understood",
  },
  {
    text:
      "Enough talk. Time for a demonstration! I've brought a Dragon " +
      "Ball Z chapter, already read by my eye. Let me show you how it feels.",
    next: "Open the chapter",
  },
];

export function HomeTour({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [idx, setIdx] = useState(0);
  const step = STEPS[idx];
  const rect = useTargetRect(step.target);

  useEffect(() => {
    track("tutorial_started");
  }, []);

  const skip = () => {
    track("tutorial_skipped", { step: idx });
    markTutorialSeen();
    onClose();
  };
  const advance = () => {
    if (idx < STEPS.length - 1) {
      setIdx(idx + 1);
      return;
    }
    markTutorialSeen();
    resetTutorialReaderProgress();
    navigate("/tutorial");
  };

  // The spotlight trick: one div sitting on the target, whose huge spread
  // shadow dims everything around it — the target itself stays bright.
  const spotlight = rect && step.target && (
    <div
      className="tour-spotlight"
      style={{
        left: rect.left - 8,
        top: rect.top - 8,
        width: rect.width + 16,
        height: rect.height + 16,
      }}
    />
  );

  return (
    <div className="tour-backdrop fixed inset-0 z-40" data-plain={!spotlight}>
      {spotlight}
      <Scene step={step} rect={rect} onNext={advance} onSkip={skip} key={idx} />
    </div>
  );
}

function Scene({
  step,
  rect,
  onNext,
  onSkip,
}: {
  step: Step;
  rect: DOMRect | null;
  onNext: () => void;
  onSkip: () => void;
}) {
  const [speaking, setSpeaking] = useState(false);
  const skipLink = (
    <button type="button" className="tour-btn tour-btn--ghost" onClick={onSkip}>
      Skip the tour
    </button>
  );
  const nextBtn = (
    <button type="button" className="tour-btn" onClick={onNext}>
      {step.next}
    </button>
  );

  // Spotlight steps park the mask+balloon below the lit element (clamped
  // to the viewport); scene steps center them. The tail always points at
  // the mask — it is the one speaking.
  if (step.target && rect) {
    const nearRightEdge = rect.right > window.innerWidth - 240;
    const tail: BalloonTail = nearRightEdge ? "right" : "left";
    // Below the spotlit element, pulled up on short viewports — but never
    // so far up that the group covers the very thing being pointed at.
    const top = Math.max(
      Math.min(rect.bottom + 28, window.innerHeight - 340),
      rect.bottom + 12
    );
    return (
      <div
        className="absolute flex items-start gap-1"
        style={
          nearRightEdge
            ? { right: 16, top, flexDirection: "row-reverse" }
            : { left: Math.max(16, Math.min(rect.left, window.innerWidth - 480)), top }
        }
      >
        <TutorialMask className="tour-mask--sm shrink-0" speaking={speaking} />
        <SpeechBalloon
          text={step.text}
          tail={tail}
          className="mt-4 max-w-xs"
          onSpeakingChange={setSpeaking}
        >
          {nextBtn}
          {skipLink}
        </SpeechBalloon>
      </div>
    );
  }

  return (
    <div className="absolute inset-0 grid place-items-center p-4">
      <div className="flex max-w-md flex-col items-center">
        <TutorialMask className="tour-mask--lg" speaking={speaking} />
        <SpeechBalloon
          text={step.text}
          tail="top"
          className="mt-6"
          onSpeakingChange={setSpeaking}
        >
          {nextBtn}
          {skipLink}
        </SpeechBalloon>
      </div>
    </div>
  );
}

/** Live rect of the spotlighted element, tracking resizes. */
function useTargetRect(selector?: string): DOMRect | null {
  const [rect, setRect] = useState<DOMRect | null>(null);
  useLayoutEffect(() => {
    if (!selector) {
      setRect(null);
      return;
    }
    const measure = () => {
      const el = document.querySelector(selector);
      setRect(el ? el.getBoundingClientRect() : null);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [selector]);
  return rect;
}
