import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { SpeechBalloon } from "@/components/tutorial/balloon";
import { TutorialMask } from "@/components/tutorial/mask";
import { cn } from "@/lib/utils";

/**
 * The logo as a living mascot: the same 3D pointer-tracking mask as the
 * tour, and it talks. Clicking it answers with a random greeting in a
 * thought-cloud; on landing (when the tour isn't running, i.e. returning
 * visitors) it greets on its own after a 1-5 s beat. Greetings fade out
 * on their own so the page never stays covered.
 *
 * Two mountings. On home it is the hero logo and the balloon opens
 * diagonally above it, into the empty space up there. In the library's
 * top bar it is small, pinned at the left edge, and the balloon opens
 * below-right — the only free direction from a sticky bar at the top of
 * the screen — at a size to match the mask it comes out of, which is
 * what `placement` also selects. There it greets only once per visit
 * rather than on every mount: the bar is on every library screen, and a
 * mascot that says hello each time you walk back to your shelf stops
 * being a greeting and becomes a notification.
 */

const GREETINGS = [
  "Yo. Ready for today's chapter?",
  "I foresee... you reading manga. Bold prediction, I know.",
  "Welcome back. The panels missed you.",
  "Ah, my favorite reader returns.",
  "Plot twist: it was you all along.",
  "I've been floating here all day. Worth it.",
  "The mask sees all. Mostly speech balloons.",
  "Senpai noticed you first this time.",
  "New chapter energy. I can feel it.",
  "You again? Excellent taste.",
  "I read 10,000 panels before breakfast.",
  "Beware of cliffhangers today. I sense one.",
  "Tsundere mode: it's not like I waited for you.",
  "Another day, another dramatic page turn.",
  "My fortune: big reveal in three panels.",
  "You bring honor to this humble page.",
  "I polished the panels just for you.",
  "Sound effect: DOOM. Just kidding. Hi.",
  "The prophecy said you'd click me.",
  "Nani?! Oh, it's just you. Welcome.",
  "Filler arc? Not on my watch.",
  "I only spoil covers, never stories.",
  "Today's lucky item: a good chapter.",
  "Keep clicking. I'm full of wisdom. Sort of.",
  "A wild reader appeared!",
  "My third eye is for reading ahead.",
  "Shhh. The balloons are sleeping.",
  "Power level: over 9000 panels read.",
  "You may pet the mask. Once.",
  "Destiny called. It wants you to read.",
  "I would cry, but I'm made of paper.",
  "Protagonist aura detected. It's you.",
  "Panel by panel, we ride at dawn.",
  "This is my final form. Probably.",
  "I sense a binge session coming.",
  "Don't worry, I already checked for spoilers.",
  "The gutter between panels? I live there.",
  "Believe it. Or don't. I'm a mask.",
  "Your reading order is safe with me.",
  "Chapter 508 was a good one, wasn't it?",
  "I blinked. You missed it. Masks don't blink.",
  "Fortune favors the well-read.",
  "Some see faces. I see reading order.",
  "Onomatopoeia is my love language.",
  "KA-BOOM! Sorry, practicing my sound effects.",
  "I guard this page like a final boss.",
  "Speedlines follow you everywhere. Impressive.",
  "One more chapter. You know you want to.",
  "I'd wink, but the kanji gets in the way.",
  "Great masks think alike. Hello.",
];

let lastPick = -1;
function pickGreeting(): string {
  let i = Math.floor(Math.random() * GREETINGS.length);
  if (i === lastPick) i = (i + 1) % GREETINGS.length;
  lastPick = i;
  return GREETINGS[i];
}

const GREETING_VISIBLE_MS = 7000;

/** Set by the first mask to speak in this page's lifetime. */
let greetedThisVisit = false;

export function GreetingMask({
  enabled,
  size = "tour-mask--brand",
  placement = "above",
  autoGreet = "every-mount",
}: {
  enabled: boolean;
  /** Size class for the mask itself — see `.tour-mask--*` in index.css. */
  size?: string;
  /** Which way the balloon opens out of the mask. */
  placement?: "above" | "below";
  autoGreet?: "every-mount" | "once-per-visit";
}) {
  // `id` changes on every roll so an identical line still re-types.
  // `side` is which way a hero-sized balloon leans, rolled per greeting;
  // the small one under a top bar has only one way to go and ignores it.
  const [greeting, setGreeting] = useState<{
    text: string;
    id: number;
    side: "left" | "right";
  } | null>(null);
  const [speaking, setSpeaking] = useState(false);
  const greeted = useRef(false);
  const bubbleRef = useRef<HTMLDivElement>(null);

  // The balloon floats above the mask, but on views where the mask sits
  // near the top of the page (e.g. a drilled-down chapter list) that
  // space may not exist and the balloon would be clipped by the document
  // edge. Measure after render and push it down just enough to fit —
  // worst case it briefly rests on the mask's brow instead of vanishing.
  useLayoutEffect(() => {
    const el = bubbleRef.current;
    if (!el) return;
    el.style.transform = "";
    const top = el.getBoundingClientRect().top + window.scrollY;
    if (top < 8) el.style.transform = `translateY(${8 - top}px)`;
  }, [greeting]);

  const greet = useCallback(() => {
    greeted.current = true;
    greetedThisVisit = true;
    setGreeting({
      text: pickGreeting(),
      id: Date.now(),
      side: Math.random() < 0.5 ? "left" : "right",
    });
  }, []);

  // Landing greeting after a short beat; skipped while the tour runs
  // (the tour's own mask is talking) and once the user beat us to it.
  useEffect(() => {
    if (!enabled) {
      setGreeting(null);
      return;
    }
    if (autoGreet === "once-per-visit" && greetedThisVisit) return;
    const t = window.setTimeout(() => {
      if (!greeted.current) greet();
    }, 1000 + Math.random() * 4000);
    return () => window.clearTimeout(t);
  }, [enabled, greet, autoGreet]);

  useEffect(() => {
    if (!greeting) return;
    const t = window.setTimeout(
      () => setGreeting(null),
      GREETING_VISIBLE_MS
    );
    return () => window.clearTimeout(t);
  }, [greeting]);

  const below = placement === "below";

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => enabled && greet()}
        aria-label="Say hello to the mask"
        className="block cursor-pointer focus-visible:outline-none"
      >
        <TutorialMask className={size} speaking={speaking} />
      </button>
      {greeting && (
        // Above: floats diagonally out of the mask, thought-bubble style
        // — the space up there is empty, so it never covers the wordmark
        // or the hero line below. Below: down and to the right, because
        // the mask that opens this way is pinned to the top-left corner
        // and every other direction is off-screen.
        //
        // z-10 on purpose: below the help panel's z-20 overlay, above
        // the unpositioned content next to it. The min() cap keeps the
        // off-center balloon on-screen on phones. Click-through: it's
        // decoration, and it drifts over things that must stay tappable
        // (the help "?" button, the shelf underneath it).
        <div
          ref={bubbleRef}
          className={
            below
              ? "pointer-events-none absolute left-[35%] top-[150%] z-10 w-max max-w-[min(8.5rem,46vw)]"
              : greeting.side === "right"
                ? "pointer-events-none absolute bottom-[78%] left-[65%] z-10 w-max max-w-[min(13rem,40vw)] sm:left-[90%]"
                : "pointer-events-none absolute bottom-[78%] right-[65%] z-10 w-max max-w-[min(13rem,40vw)] sm:right-[90%]"
          }
        >
          <SpeechBalloon
            key={greeting.id}
            text={greeting.text}
            tail={
              below
                ? "top-left"
                : greeting.side === "right"
                  ? "bottom-left"
                  : "bottom-right"
            }
            className={cn("greeting-balloon", below && "greeting-balloon--nav")}
            onSpeakingChange={setSpeaking}
          />
        </div>
      )}
    </div>
  );
}
