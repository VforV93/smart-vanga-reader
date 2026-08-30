import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { GreetingMask } from "@/components/greeting-mask";
import { HelpPanel } from "@/components/help-panel";
import { LibraryInvite } from "@/components/library-invite";
import { OpenFlow } from "@/components/open-flow";
import { RecentChapters } from "@/components/recent-chapters";
import { HomeTour } from "@/components/tutorial/home-tour";
import { hasSeenTutorial } from "@/lib/tutorial";

/**
 * Home: the face of the app, whether or not there is a library behind it.
 *
 * It briefly wasn't. A connected folder swapped this page for the shelf
 * itself, on the reasoning that the shelf is the answer to "what now" —
 * and it cost the app its front door. The mask, the wordmark and the two
 * ways into a chapter are what the product looks like, and landing
 * straight on a grid of covers reads like having been dropped somewhere
 * mid-app. The shelf keeps its own page at `/library`; the card below
 * counts what is on it and points there.
 */
export function HomePage() {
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
 * Logo, wordmark and the one line that says what this is. Lives inside
 * the centered column rather than a page header, so it stays grouped
 * with the cards instead of being pinned to the top with a viewport of
 * dead space below it. The logo is the living mask (3D tilt +
 * greetings); while the tour is on stage its own mask does the talking,
 * so this one steps out of the frame instead of showing up doubled
 * behind the dim layer.
 *
 * There used to be a headline above the line below — "Open → Breathe →
 * Enjoy!", set large, with drawn manga arrows between the words. It was
 * three words of rhythm that said nothing the picker underneath it
 * doesn't say better, and it pushed the actual way into a chapter down
 * the page. The sentence that survived it is the one with the claim in
 * it, so it takes the headline's size and place.
 */
function Brand({ tourActive }: { tourActive: boolean }) {
  return (
    <div className="flex flex-col items-center gap-2 text-center">
      <div className={tourActive ? "invisible" : undefined}>
        <GreetingMask enabled={!tourActive} />
      </div>
      <span className="text-sm font-semibold tracking-tight text-muted-foreground">
        Vanga - eManga Reader
      </span>
      <p className="text-base tracking-tight text-muted-foreground sm:text-lg">
        Panels and speech balloons, auto-detected.
      </p>
    </div>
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
      {/* Plain anchors, not routes: these are static pages served from
          public/, reachable without the app (Google's consent screen
          links straight to them). */}
      <a href="/privacy.html" className="transition-colors hover:text-primary">
        Privacy
      </a>
      <a href="/terms.html" className="transition-colors hover:text-primary">
        Terms
      </a>
    </footer>
  );
}
