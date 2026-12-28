// A webtoon, read the way it was drawn: one long strip, scrolled.
//
// The other half of the reader turns pages and steps through panels. A webtoon
// has neither, only an order from top to bottom, so all that is kept is the part
// that matters for reading: text stays covered until you scroll to it.
//
// Positions are "page index + how far down that page" (3.25 is a quarter into
// the fourth). Pixels would change meaning with every window size.

/** Text is uncovered once its middle rises above this share of the screen. */
const READING_LINE = 0.65;
/** Wider than this, a strip drawn for a phone only gets blurry. */
const MAX_WIDTH = 800;

/**
 * @param host      element the strip fills
 * @param pageSrc   page -> image URL
 * @param boxesOf   page -> {covers, outlines}: what to draw on it, by layer
 * @param onMove    called after every scroll
 * @param onMissing called with a page whose image would not load
 */
export function createStrip({ host, pageSrc, boxesOf, onMove, onMissing }) {
  const scroller = document.createElement("div");
  scroller.id = "strip";
  scroller.tabIndex = 0;
  host.appendChild(scroller);

  let pages = [];
  let rows = [];     // one element per page
  let tops = [];     // where each starts, in pixels, plus where the last one ends
  let covers = [];   // {el, at}
  let resumeAt = 0;  // where to start; used once, by the first render
  let furthest = 0;  // everything above this has been read, and stays uncovered

  function makeRow(page) {
    const row = document.createElement("div");
    row.className = "strip-page";
    const img = document.createElement("img");
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.draggable = false;
    img.addEventListener("error", () => onMissing(page));
    row.appendChild(img);
    return row;
  }

  /** Whole pixels only: a fraction would show as a line between two pages. */
  function layout() {
    const width = Math.min(scroller.clientWidth, MAX_WIDTH);
    tops = [0];
    rows.forEach((row, i) => {
      const height = Math.round((pages[i].height * width) / pages[i].width);
      row.style.width = `${width}px`;
      row.style.height = `${height}px`;
      tops.push(tops[i] + height);
    });
    // Without this the last lines could never rise to the reading line.
    scroller.style.setProperty(
      "--strip-end", `${Math.ceil(scroller.clientHeight * (1 - READING_LINE))}px`
    );
  }

  function positionAt(y) {
    let i = 0;
    while (i < pages.length - 1 && tops[i + 1] <= y) i += 1;
    const within = (y - tops[i]) / (tops[i + 1] - tops[i]);
    return i + Math.min(1, Math.max(0, within));
  }

  function scrollToPosition(position) {
    const i = Math.min(Math.floor(position), pages.length - 1);
    scroller.scrollTop = tops[i] + (position - i) * (tops[i + 1] - tops[i]);
  }

  function readingPosition() {
    return positionAt(scroller.scrollTop + scroller.clientHeight * READING_LINE);
  }

  function uncover() {
    furthest = Math.max(furthest, readingPosition());
    for (const { el, at } of covers) el.classList.toggle("revealed", at <= furthest);
  }

  function place(el, box, page) {
    const [x1, y1, x2, y2] = box.xyxy;
    Object.assign(el.style, {
      left: `${(x1 / page.width) * 100}%`,
      top: `${(y1 / page.height) * 100}%`,
      width: `${((x2 - x1) / page.width) * 100}%`,
      height: `${((y2 - y1) / page.height) * 100}%`,
    });
  }

  function drawBoxes(row, page, index) {
    row.querySelectorAll(".cover, .overlay").forEach((n) => n.remove());
    const drawn = boxesOf(page);
    for (const { el, box } of drawn.outlines) {
      place(el, box, page);
      row.appendChild(el);
    }
    for (const { el, box } of drawn.covers) {
      const at = index + (box.xyxy[1] + box.xyxy[3]) / 2 / page.height;
      // Every manifest refresh redraws the covers. One that was already lifted
      // has to start out lifted, or it shows again and fades each time.
      el.classList.toggle("revealed", at <= furthest);
      place(el, box, page);
      row.appendChild(el);
      covers.push({ el, at });
    }
  }

  scroller.addEventListener("scroll", () => {
    uncover();
    onMove();
  }, { passive: true });

  window.addEventListener("resize", () => {
    const here = positionAt(scroller.scrollTop);
    layout();
    scrollToPosition(here);
  });

  return {
    /** Draw `next`, keeping the place. `isWaiting` marks pages still to be read
     *  by the detector: their text is not covered yet, so they are blurred. */
    render(next, isWaiting) {
      pages = next;
      if (rows.length !== pages.length) {
        rows = pages.map(makeRow);
        scroller.replaceChildren(...rows);
        layout();
        scrollToPosition(resumeAt);
      }
      covers = [];
      rows.forEach((row, i) => {
        const img = row.firstChild;
        const src = pageSrc(pages[i]);
        if (img.getAttribute("src") !== src) img.setAttribute("src", src);
        row.classList.toggle("is-waiting", isWaiting(pages[i]));
        drawBoxes(row, pages[i], i);
      });
      uncover();
    },

    /** Where the reader is, in the shape saveProgress() stores. */
    place() {
      return {
        page_idx: Math.min(Math.floor(readingPosition()), pages.length - 1),
        strip_at: positionAt(scroller.scrollTop),
        strip_furthest: furthest,
      };
    },

    /** Before the first render, which is what lays the strip out. */
    restore({ strip_at: at, strip_furthest: read }) {
      if (typeof read === "number") furthest = read;
      if (typeof at === "number" && at >= 0) resumeAt = at;
    },

    /** How far down the strip, 0 to 1. */
    progress() {
      const end = scroller.scrollHeight - scroller.clientHeight;
      return end > 0 ? Math.min(1, scroller.scrollTop / end) : 1;
    },

    /** The browser scrolls whatever has the focus, so its own keys just work. */
    focus() { scroller.focus({ preventScroll: true }); },
  };
}
