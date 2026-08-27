import { BookOpen } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { GreetingMask } from "@/components/greeting-mask";
import { HelpPanel } from "@/components/help-panel";
import { RecentChapters } from "@/components/recent-chapters";
import { HomeTour } from "@/components/tutorial/home-tour";
import { Card, CardContent } from "@/components/ui/card";
import { hasSeenTutorial } from "@/lib/tutorial";

export function HomePage() {
  // First visit auto-starts the tour; the help panel can replay it.
  const [tourActive, setTourActive] = useState(() => !hasSeenTutorial());

  return (
    <div className="flex min-h-full flex-col">
      <HelpPanel onReplayTour={() => setTourActive(true)} />
      {tourActive && <HomeTour onClose={() => setTourActive(false)} />}
      <main className="grid flex-1 place-items-center px-4 py-8">
        {/* min-w-0: as a grid item this div defaults to min-width:auto,
            so one unwrappable line deep in the recent-chapters list
            (truncated text is nowrap, and nowrap reports its full width
            during intrinsic sizing) would widen the whole page past a
            phone screen instead of truncating. */}
        <div className="w-full min-w-0 max-w-2xl space-y-8">
          <Brand tourActive={tourActive} />
          <Hero />
          <ComingSoon />
          <RecentChapters />
        </div>
      </main>
      <Footer />
    </div>
  );
}

/**
 * What stands where the search used to. Nothing can be submitted right
 * now: the connectors are gone and `POST /chapters` answers 503 until
 * the upload flow lands, so this says so plainly rather than showing an
 * input that would only fail. The one action offered is the demo
 * chapter, which is bundled in the app and really does work.
 */
function ComingSoon() {
  const navigate = useNavigate();
  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <div className="flex items-center gap-2">
          <BookOpen className="h-4 w-4 text-primary" aria-hidden />
          <h2 className="text-sm font-medium">A reader for your own comics</h2>
        </div>
        <p className="text-sm text-muted-foreground">
          Vanga no longer looks anything up for you. It is becoming a
          reader for the comics you already have, and opening your own
          files is the next thing being built.
        </p>
        <button
          type="button"
          onClick={() => navigate("/tutorial")}
          className="text-sm font-medium text-primary transition-colors hover:text-primary/80"
        >
          See how the reader works →
        </button>
      </CardContent>
    </Card>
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

function Footer() {
  return (
    <footer className="px-6 py-4 text-center text-xs text-muted-foreground/70">
      Panels and balloons detected automatically.
    </footer>
  );
}
