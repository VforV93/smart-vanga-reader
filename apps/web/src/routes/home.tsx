import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { GreetingMask } from "@/components/greeting-mask";
import { HelpPanel } from "@/components/help-panel";
import { LibraryInvite } from "@/components/library-invite";
import { LibraryView } from "@/components/library/library-view";
import { OpenFlow } from "@/components/open-flow";
import { RecentChapters } from "@/components/recent-chapters";
import { HomeTour } from "@/components/tutorial/home-tour";
import { useSources } from "@/hooks/use-library";
import { hasSeenTutorial } from "@/lib/tutorial";

/**
 * Home is whichever of two pages you have earned.
 *
 * With a folder connected, the shelf is the answer to "what now" and
 * anything else on the way to it is in the way — so the library is the
 * page, and opening a loose file is demoted to a line inside it. With no
 * folder connected there is nothing to show, and the page is what it has
 * always been: the picker, the tour, and the way to the demo chapter.
 *
 * Nothing is rendered until the catalogue answers. It is one IndexedDB
 * read, and guessing wrong for a frame means the whole page changing
 * shape under someone who is already reaching for it.
 */
export function HomePage() {
  const { records } = useSources();
  if (records === null) return null;
  return records.length > 0 ? <LibraryView /> : <FirstRun />;
}

function FirstRun() {
  // First visit auto-starts the tour; the help panel can replay it.
  const [tourActive, setTourActive] = useState(() => !hasSeenTutorial());

  return (
    <div className="flex min-h-full flex-col">
      <HelpPanel onReplayTour={() => setTourActive(true)} />
      {tourActive && <HomeTour onClose={() => setTourActive(false)} />}
      <main className="grid flex-1 place-items-center px-4 py-6 sm:py-8">
        {/* min-w-0: as a grid item this div defaults to min-width:auto,
            so one unwrappable line deep in the recent-chapters list
            (truncated text is nowrap, and nowrap reports its full width
            during intrinsic sizing) would widen the whole page past a
            phone screen instead of truncating. */}
        <div className="w-full min-w-0 max-w-2xl space-y-6 sm:space-y-8">
          <Brand tourActive={tourActive} />
          <Hero />
          {/* The two ways to get a chapter on screen, in the order they
              are usually wanted: one file right now, or the whole
              collection once and for good. Tight together, because they
              are alternatives to each other rather than two sections. */}
          <div className="space-y-3">
            <OpenFlow variant="card" />
            <LibraryInvite />
          </div>
          <RecentChapters />
        </div>
      </main>
      <Footer />
    </div>
  );
}

/**
 * Logo + wordmark. Lives inside the centered column rather than a page
 * header, so it stays grouped with the hero instead of being pinned to
 * the top with a viewport of dead space below it. The logo is the living
 * mask (3D tilt + greetings); while the tour is on stage its own mask
 * does the talking, so this one steps out of the frame instead of
 * showing up doubled behind the dim layer.
 */
function Brand({ tourActive }: { tourActive: boolean }) {
  return (
    <div className="flex flex-col items-center gap-2">
      <div className={tourActive ? "invisible" : undefined}>
        <GreetingMask enabled={!tourActive} />
      </div>
      <span className="text-sm font-semibold tracking-tight text-muted-foreground">
        Vanga - eManga Reader
      </span>
    </div>
  );
}

function Hero() {
  return (
    <div className="space-y-3 text-center">
      <div className="flex flex-wrap items-center justify-center gap-2 text-2xl font-bold tracking-tight sm:gap-3 sm:text-4xl">
        <span>Open</span>
        <MangaArrow />
        <span>Breathe</span>
        <MangaArrow />
        <span className="text-primary">Enjoy!</span>
      </div>
      <p className="text-sm text-muted-foreground">
        Panels and speech balloons, auto-detected.
      </p>
    </div>
  );
}

/**
 * Bold, forward-slanted arrow with a small motion line above — echoes
 * the SFX-style arrows you see between manga panels. Sized to sit
 * inline with heading text.
 */
function MangaArrow() {
  return (
    <svg
      viewBox="0 0 40 18"
      width={36}
      height={16}
      aria-hidden
      className="text-primary shrink-0"
    >
      <g transform="skewX(-10)">
        <line
          x1="4"
          y1="4"
          x2="20"
          y2="4"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
          opacity="0.55"
        />
        <path
          d="M0 11 h22 v-4 l14 6 l-14 6 v-4 h-22 z"
          fill="currentColor"
        />
      </g>
    </svg>
  );
}

/**
 * The demo chapter: the one thing here that needs no file of your own,
 * so the way to it stays reachable after the first-visit tour has been
 * seen and dismissed.
 *
 * The way to the library used to sit beside it. It was a footer line
 * because the shelf was new and the picker was the page; it turned out
 * to be the thing people with a collection wanted first, and nobody
 * read it down here. It is `LibraryInvite` now, in the column above.
 */
function Footer() {
  const navigate = useNavigate();
  return (
    <footer className="flex flex-wrap items-center justify-center gap-x-5 gap-y-1 px-6 py-4 text-center text-xs text-muted-foreground/70">
      <button
        type="button"
        onClick={() => navigate("/tutorial")}
        className="transition-colors hover:text-primary"
      >
        No file to hand? See how the reader works →
      </button>
    </footer>
  );
}
