// Smart Vanga Reader — vanilla JS, single module, no build step.
//
// Two kinds of detection are on screen at once, and they behave very
// differently:
//
//   * Ordered — panels, and the reveal units inside them (`panel.texts`).
//     These drive the click-through: one panel at a time, one utterance
//     at a time, in the reading order the manifest baked in.
//   * Unordered — everything else the detector saw (characters, faces,
//     tails, sfx, balloon shells whose lettering was detected separately).
//     No reading position, so they're drawn in place as outlines and
//     never cover anything.
//
// Which classes are on screen at all is a per-user setting, persisted in
// a cookie. See LAYER_COOKIE.

const state = {
  manifest: null,
  manifestUrl: null,
  pollTimer: null,   // set while an incomplete manifest is being watched
  stalled: false,    // detection stopped before the chapter finished
  layerKey: "",      // class set the settings rows were last built from
  pageIdx: 0,
  panelIdx: 0,
  textIdx: -1,       // -1 means "entered panel, no bubbles revealed yet"
  fullPage: false,
  bridgeTo: -1,      // when >= 0, we're paused on a bridge bubble; value is
                     // the sibling panel index we'll advance into next.
  shownBridges: new Set(), // page-scoped: bridges the user has already
                           // seen (revealed in a bridge view). Bridge
                           // bubbles stay revealed once consumed.
  debugBoxes: false,       // when true, drop the covers and label every
                           // box with its class + score. Toggle with "D".
  debugAllowed: true,      // false when the embedding page passed debug=0
                           // (deployed builds) — the toggle goes dead.
  classes: [],             // every class present in this manifest, in
                           // display order, with counts + reveal flag.
  defaultOn: new Set(),    // classes shown unless the user says otherwise.
  overrides: {},           // cls -> bool, only where the user has chosen.
  debugOverrides: {},      // same, but scoped to the current debug session:
                           // debug starts every layer on, the user can still
                           // switch some off, and re-entering starts over.
};

const els = {
  canvas: document.getElementById("page-canvas"),
  flip: document.getElementById("flip"),
  image: document.getElementById("page-image"),
  viewport: document.getElementById("viewport"),
  progress: document.getElementById("progress"),
  error: document.getElementById("error"),
  pending: document.getElementById("pending"),
  pendingText: document.getElementById("pending-text"),
  batches: document.getElementById("batches"),
  batchesTrack: document.getElementById("batches-track"),
  batchesLabel: document.getElementById("batches-label"),
  hudPrev: document.getElementById("hud-prev"),
  hudNext: document.getElementById("hud-next"),
  pageNavPrev: document.getElementById("page-nav-prev"),
  pageNavNext: document.getElementById("page-nav-next"),
  settings: document.getElementById("settings"),
  fullpageToggle: document.getElementById("fullpage-toggle"),
  settingsOpen: document.getElementById("settings-open"),
  settingsClose: document.getElementById("settings-close"),
  settingsClasses: document.getElementById("settings-classes"),
  settingsReset: document.getElementById("settings-reset"),
};

// Display order for the layer list — reading machinery first, then the
// art annotations. Classes a future detector adds land at the end.
// Full-page click zones, as fractions of the viewport width. The middle
// band between them is deliberately inert: in full-page mode you're
// looking at the artwork, and a stray click on it shouldn't cost you your
// place. The edges are wide enough to hit without aiming, and the side
// arrows sit inside them so the affordance matches the behaviour.
const PAGE_TURN_EDGE_LEFT = 0.35;
const PAGE_TURN_EDGE_RIGHT = 0.65;

// Coarse pointer ≈ touch device. Swipes turn pages, the left edge of the
// panel view taps back (there is no ← key), and the HUD's keyboard hint
// gives way to buttons (see the matching media queries in reader.css).
const touchUI = window.matchMedia("(pointer: coarse)");
// Narrow screens get the compact HUD text — same breakpoint as the CSS.
const narrowUI = window.matchMedia("(max-width: 640px)");

const CLASS_ORDER = [
  "panel",
  "speech_balloon",
  "thought_balloon",
  "narration_box",
  "text",
  "sfx",
  "character",
  "face",
  "tail",
];

// Progress persistence — keyed by manifest URL so it works whether the
// reader is embedded (React app) or standalone (svr-reader serve).
// localStorage is same-origin, so the parent window sees updates via
// the "storage" event and can display "page X/Y" in the recent list.
let progressStorageKey = null;

// Layer visibility is a property of the *reader*, not of one chapter, so
// it lives in a single cookie shared by every manifest. Only explicit
// user choices are stored: a class the user never touched keeps taking
// the manifest-derived default, which is what makes the same cookie work
// across detectors that emit different class sets.
const LAYER_COOKIE = "svr_reader_layers";
const LAYER_COOKIE_MAX_AGE = 60 * 60 * 24 * 365;

function saveProgress() {
  if (!progressStorageKey || !state.manifest) return;
  try {
    localStorage.setItem(progressStorageKey, JSON.stringify({
      page_idx: state.pageIdx,
      panel_idx: state.panelIdx,
      text_idx: state.textIdx,
      full_page: state.fullPage,
      bridge_to: state.bridgeTo,
      shown_bridges: Array.from(state.shownBridges),
      total_pages: state.manifest.pages.length,
      updated_at: Date.now(),
    }));
  } catch { /* quota / private mode — skip */ }
}

function loadProgress() {
  if (!progressStorageKey) return;
  try {
    const raw = localStorage.getItem(progressStorageKey);
    if (!raw) return;
    const d = JSON.parse(raw);
    if (!d || typeof d !== "object") return;
    const P = state.manifest.pages.length;
    if (typeof d.page_idx !== "number" || d.page_idx < 0 || d.page_idx >= P) return;
    state.pageIdx = d.page_idx;
    const page = currentPage();
    if (typeof d.panel_idx === "number" && d.panel_idx >= 0 && d.panel_idx < page.panels.length) {
      state.panelIdx = d.panel_idx;
      const nTexts = panelTexts().length;
      if (typeof d.text_idx === "number" && d.text_idx >= -1 && d.text_idx < nTexts) {
        state.textIdx = d.text_idx;
      }
    }
    if (typeof d.full_page === "boolean") state.fullPage = d.full_page;
    if (typeof d.bridge_to === "number" && d.bridge_to >= 0 && d.bridge_to < page.panels.length) {
      state.bridgeTo = d.bridge_to;
    }
    if (Array.isArray(d.shown_bridges)) state.shownBridges = new Set(d.shown_bridges);
  } catch { /* corrupt entry — start fresh */ }
}

// ── Layer settings ───────────────────────────────────────────────────────

function readLayerCookie() {
  const hit = document.cookie
    .split("; ")
    .find(c => c.startsWith(`${LAYER_COOKIE}=`));
  if (!hit) return {};
  try {
    const parsed = JSON.parse(decodeURIComponent(hit.slice(LAYER_COOKIE.length + 1)));
    if (!parsed || typeof parsed !== "object") return {};
    const out = {};
    for (const [cls, on] of Object.entries(parsed)) {
      if (typeof on === "boolean") out[cls] = on;
    }
    return out;
  } catch { return {}; }
}

function writeLayerCookie() {
  const value = encodeURIComponent(JSON.stringify(state.overrides));
  document.cookie =
    `${LAYER_COOKIE}=${value}; path=/; max-age=${LAYER_COOKIE_MAX_AGE}; samesite=lax`;
}

function initLayers() {
  // Survey the manifest: which classes exist, how often, and which of
  // them actually drive the reveal sequence. Re-run on every manifest
  // refresh: a class the first batch happened not to contain still has
  // to appear in the settings list once a later batch produces one.
  const counts = new Map();
  const revealCounts = new Map();
  for (const page of state.manifest.pages) {
    for (const b of page.boxes || []) {
      counts.set(b.cls, (counts.get(b.cls) || 0) + 1);
      if (b.reveal) revealCounts.set(b.cls, (revealCounts.get(b.cls) || 0) + 1);
    }
  }
  // A class is the click-through layer when *most* of its boxes are
  // reveal units, not merely when one of them is. magi_v2_ultra emits a
  // stray shell here and there whose lettering it missed; those shouldn't
  // promote all 139 speech_balloons into the reading path.
  const isRevealLayer = cls =>
    (revealCounts.get(cls) || 0) * 2 >= (counts.get(cls) || 0);
  state.classes = Array.from(counts.keys())
    .sort((a, b) => {
      const ia = CLASS_ORDER.indexOf(a);
      const ib = CLASS_ORDER.indexOf(b);
      if (ia !== ib) return (ia < 0 ? CLASS_ORDER.length : ia) - (ib < 0 ? CLASS_ORDER.length : ib);
      return a.localeCompare(b);
    })
    .map(cls => ({ cls, count: counts.get(cls), reveal: isRevealLayer(cls) }));
  // Default to a clean read: the classes that carry the dialogue you
  // click through, and nothing else. Which classes those are depends on
  // the detector — magi_v2 reveals balloon shells, magi_v2_ultra reveals
  // the tight text boxes inside them — so it's derived, not hardcoded.
  state.defaultOn = new Set(state.classes.filter(c => c.reveal).map(c => c.cls));
  state.overrides = readLayerCookie();
  // Rebuilding the rows steals focus and resets checkbox DOM, which is
  // hostile if the panel is open while batches land every few seconds.
  // The class *set* is what the rows encode; counts alone just update.
  const key = state.classes.map(c => c.cls).join(",");
  if (key === state.layerKey) {
    syncSettingsCounts();
    return;
  }
  state.layerKey = key;
  buildSettingsRows();
}

function syncSettingsCounts() {
  for (const { cls, count } of state.classes) {
    const row = els.settingsClasses.querySelector(`.settings-row.cls-${cls}`);
    if (!row) continue;
    row.classList.toggle("is-empty", !count);
    const n = row.querySelector(".settings-count");
    if (n) n.textContent = count;
  }
}

function classEnabled(cls) {
  // Debug mode shows every raw detection, so it starts from all-on and
  // reads its own override map. The stored config is never consulted or
  // written while debug is up, which is what makes leaving it restore the
  // user's normal setup without anything having to be stashed and replayed.
  if (state.debugBoxes) {
    const override = state.debugOverrides[cls];
    return override === undefined ? true : override;
  }
  const override = state.overrides[cls];
  return override === undefined ? state.defaultOn.has(cls) : override;
}

function setClassEnabled(cls, on) {
  if (state.debugBoxes) {
    // Deselecting inside a debug session is deliberately throwaway: it is
    // not persisted, and toggleDebug wipes it on the way back in.
    if (on) delete state.debugOverrides[cls];
    else state.debugOverrides[cls] = false;
    onLayersChanged();
    return;
  }
  if (state.defaultOn.has(cls) === on) delete state.overrides[cls];
  else state.overrides[cls] = on;
  writeLayerCookie();
  onLayersChanged();
  emit("layer", { cls, on });
}

function resetLayers() {
  // In debug, "reset" means back to the all-on the session opened with —
  // the persistent config isn't in play, so it shouldn't be cleared.
  if (state.debugBoxes) {
    state.debugOverrides = {};
    onLayersChanged();
    return;
  }
  state.overrides = {};
  writeLayerCookie();
  onLayersChanged();
}

function onLayersChanged() {
  // Hiding a reveal class shortens the current panel's click sequence, so
  // the cursor can end up past the end. Clamp before anything reads it.
  const n = panelTexts().length;
  if (state.textIdx >= n) state.textIdx = n - 1;
  syncSettingsRows();
  render();
}

function buildSettingsRows() {
  els.settingsClasses.replaceChildren();
  for (const { cls, count, reveal } of state.classes) {
    const row = document.createElement("label");
    row.className = `settings-row cls-${cls}`;
    if (!count) row.classList.add("is-empty");

    const box = document.createElement("input");
    box.type = "checkbox";
    box.dataset.cls = cls;
    box.addEventListener("change", () => setClassEnabled(cls, box.checked));

    const swatch = document.createElement("span");
    swatch.className = "settings-swatch";

    const name = document.createElement("span");
    name.className = "settings-name";
    name.textContent = cls;

    row.append(box, swatch, name);
    if (reveal) {
      const tag = document.createElement("span");
      tag.className = "settings-tag";
      tag.textContent = "reveal";
      tag.title = "Revealed one at a time, in reading order";
      row.appendChild(tag);
    }
    const n = document.createElement("span");
    n.className = "settings-count";
    n.textContent = count;
    row.appendChild(n);

    els.settingsClasses.appendChild(row);
  }
  syncSettingsRows();
}

function syncSettingsRows() {
  for (const box of els.settingsClasses.querySelectorAll("input[data-cls]")) {
    box.checked = classEnabled(box.dataset.cls);
  }
}

function toggleSettings(force) {
  const open = force === undefined ? els.settings.hidden : force;
  els.settings.hidden = !open;
  els.settingsOpen.dataset.open = open ? "true" : "false";
  emit("settings", { open });
}

// ── Embedding bridge ─────────────────────────────────────────────────────
// The tutorial overlay in the parent window narrates what happens in here,
// so the interactions it reacts to are announced via postMessage. Commands
// exist for the same reason in reverse: on touch devices the tutorial can't
// tell the user to "press F", so its balloons need buttons that do it.
// Standalone (no parent window) both directions are inert.

function emit(event, detail) {
  if (window.parent === window) return;
  window.parent.postMessage(
    { type: "svr-reader", event, ...detail },
    window.location.origin
  );
}

window.addEventListener("message", (e) => {
  if (e.origin !== window.location.origin) return;
  const d = e.data;
  if (!d || d.type !== "svr-reader-cmd" || !state.manifest) return;
  if (d.cmd === "fullpage") toggleFullPage();
  else if (d.cmd === "settings") toggleSettings(d.open);
});

// ── Boot ─────────────────────────────────────────────────────────────────

// How often an incomplete manifest is re-fetched. Detection batches take
// tens of seconds on CPU, so this is fast enough to feel immediate and
// slow enough that it costs nothing.
const POLL_INTERVAL_MS = 2500;

async function fetchManifest(url) {
  // no-store: the URL never changes as the chapter fills in, so a cached
  // response would freeze the reader at whatever batch it first saw.
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) {
    const err = new Error(`${res.status} ${res.statusText}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

async function boot() {
  const qs = new URLSearchParams(location.search);
  const url = qs.get("manifest") || "./manifest.json";
  if (qs.get("debug") === "0") {
    state.debugAllowed = false;
    const hint = document.getElementById("hint");
    if (hint) hint.textContent = hint.textContent.replace(" · D: debug", "");
  }
  if (state.debugAllowed && qs.get("debug") === "1") state.debugBoxes = true;
  progressStorageKey = `svr:reader-progress:${url}`;
  state.manifestUrl = url;
  try {
    state.manifest = await fetchManifest(url);
    if (!state.manifest.pages?.length) throw new Error("manifest has no pages");
    initLayers();
    loadProgress();
    render();
    saveProgress();
    emit("ready", { pages: state.manifest.pages.length });
    schedulePoll();
    window.addEventListener("resize", updateTransform);
    narrowUI.addEventListener("change", updateHUD);
    document.addEventListener("keydown", onKey);
    els.viewport.addEventListener("click", onViewportClick);
    els.viewport.addEventListener("touchstart", onTouchStart, { passive: true });
    // Not passive: an active page drag preventDefaults the browser's own
    // overscroll/refresh gestures so the page tracks the finger cleanly.
    els.viewport.addEventListener("touchmove", onTouchMove, { passive: false });
    els.viewport.addEventListener("touchend", onTouchEnd, { passive: true });
    els.viewport.addEventListener("touchcancel", onTouchCancel, { passive: true });
    const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
    els.hudPrev.addEventListener("click", stop(prevPage));
    els.hudNext.addEventListener("click", stop(nextPage));
    els.pageNavPrev.addEventListener("click", stop(prevPage));
    els.pageNavNext.addEventListener("click", stop(nextPage));
    els.fullpageToggle.addEventListener("click", stop(toggleFullPage));
    els.settingsOpen.addEventListener("click", stop(() => toggleSettings()));
    els.settingsClose.addEventListener("click", stop(() => toggleSettings(false)));
    els.settingsReset.addEventListener("click", stop(resetLayers));
  } catch (err) {
    els.error.hidden = false;
    els.error.textContent = `Failed to load manifest from ${url}\n\n${err.message}`;
  }
}

// ── Progressive refresh ──────────────────────────────────────────────────

function isComplete() { return state.manifest.complete !== false; }

function schedulePoll() {
  // A manifest that never says `complete: false` is a finished chapter
  // (or a static one from `svr-reader serve`) — nothing to watch.
  if (isComplete() || state.stalled || state.pollTimer !== null) return;
  state.pollTimer = setTimeout(pollManifest, POLL_INTERVAL_MS);
}

async function pollManifest() {
  state.pollTimer = null;
  try {
    applyManifest(await fetchManifest(state.manifestUrl));
  } catch (err) {
    // 409 means the job failed: the API refuses a failed job's manifest
    // precisely so we stop here instead of polling a chapter that can
    // never finish. 404 means it was discarded. Anything else — a blip,
    // a redeploy — is worth retrying.
    if (err.status === 409 || err.status === 404) {
      state.stalled = true;
      updateHUD();
      return;
    }
  }
  schedulePoll();
}

/** Swap in a newer manifest without disturbing where the reader is. */
function applyManifest(next) {
  if (!next.pages?.length) return;
  state.manifest = next;
  initLayers();
  clampCursor();
  render();
}

/** Keep the cursor inside a page whose panels only just appeared. */
function clampCursor() {
  const pages = state.manifest.pages;
  if (state.pageIdx >= pages.length) state.pageIdx = pages.length - 1;
  const page = currentPage();
  if (state.panelIdx >= page.panels.length) {
    state.panelIdx = Math.max(0, page.panels.length - 1);
  }
  if (state.bridgeTo >= page.panels.length) state.bridgeTo = -1;
  const n = panelTexts().length;
  if (state.textIdx >= n) state.textIdx = n - 1;
}

function currentPage() { return state.manifest.pages[state.pageIdx]; }
function currentPanel() { return currentPage().panels[state.panelIdx]; }
function isSkipPage(page) {
  return !isPendingPage(page) && (page.skip === true || page.panels.length === 0);
}

/** Downloaded, but its detection batch hasn't landed yet. */
function isPendingPage(page) { return page.pending === true; }

/** A page with no click-through sequence: filler, or not yet panelled.
 *  Both are navigated by turning the page rather than revealing bubbles. */
function isSequenceless(page) { return isPendingPage(page) || isSkipPage(page); }

/** Reveal units of a panel, minus the classes the user switched off. */
function panelTexts(panelIdx = state.panelIdx) {
  const panel = currentPage().panels[panelIdx];
  if (!panel) return [];
  return panel.texts.filter(t => classEnabled(t.cls));
}

function bridgeKey(a, b) { return a < b ? `${a}-${b}` : `${b}-${a}`; }
function isBridge(bubble) { return typeof bubble.bridge_to === "number"; }

function isBridgeRevealed(ownerIdx, bubble) {
  // A bridge bubble is revealed iff its bridge has been consumed (the
  // user has already seen the bridge view), or the bridge view for this
  // exact pair is active right now.
  const key = bridgeKey(ownerIdx, bubble.bridge_to);
  if (state.shownBridges.has(key)) return true;
  return (
    state.bridgeTo >= 0 &&
    bridgeKey(state.panelIdx, state.bridgeTo) === key
  );
}

// ── Page preloading ──────────────────────────────────────────────────────
// Turning a page swaps the <img> src, and without this the fetch+decode
// happens right on the transition — a visible stall, especially online
// where each page is a redirect to object storage. Warm the neighbours
// instead: nearest pages first, both directions, and hold a reference so
// the browser keeps them cached and decoded.
const PRELOAD_RADIUS = 4;
const preloadedPages = new Map(); // src -> Image, kept alive while in window

function preloadNeighbours() {
  const pages = state.manifest.pages;
  const wanted = [];
  for (let d = 1; d <= PRELOAD_RADIUS; d++) {
    for (const i of [state.pageIdx + d, state.pageIdx - d]) {
      if (i >= 0 && i < pages.length) {
        wanted.push(`${state.manifest.pages_base}/${pages[i].image}`);
      }
    }
  }
  const keep = new Set(wanted);
  for (const src of preloadedPages.keys()) {
    if (!keep.has(src)) preloadedPages.delete(src);
  }
  for (const src of wanted) {
    if (preloadedPages.has(src)) continue;
    const img = new Image();
    img.decoding = "async";
    img.src = src;
    // decode() pre-rasterizes so the eventual swap doesn't pay it either;
    // failures (still-downloading page, eviction) are the render path's
    // problem, not the preloader's.
    if (img.decode) img.decode().catch(() => {});
    preloadedPages.set(src, img);
  }
}

function render() {
  const page = currentPage();
  const src = `${state.manifest.pages_base}/${page.image}`;
  if (els.image.getAttribute("src") !== src) {
    els.image.setAttribute("src", src);
    els.image.onload = () => updateTransform();
  }
  preloadNeighbours();
  els.canvas.style.width = page.width + "px";
  els.canvas.style.height = page.height + "px";
  const pending = isPendingPage(page);
  els.canvas.classList.toggle("is-pending", pending);
  els.pending.hidden = !pending;
  renderCovers();
  renderOverlays();
  updateTransform();
  updateHUD();
}

/** Static outlines for boxes with no reading position. */
function renderOverlays() {
  els.canvas.querySelectorAll(".overlay").forEach(n => n.remove());
  // In the panel view reveal units are represented by their covers, so
  // outlining them too would double up. But every view that drops the
  // covers (debug, full page, filler/pending pages) would otherwise show
  // *nothing* for an enabled reveal class — its checkbox would be dead
  // while every other layer draws. Outline them there.
  const coversShown =
    !state.debugBoxes && !state.fullPage && !isSequenceless(currentPage());
  for (const b of currentPage().boxes || []) {
    if (b.reveal && coversShown) continue;
    if (!classEnabled(b.cls)) continue;
    const el = document.createElement("div");
    el.className = `overlay cls-${b.cls}`;
    const [x1, y1, x2, y2] = b.xyxy;
    Object.assign(el.style, {
      left: x1 + "px",
      top: y1 + "px",
      width: (x2 - x1) + "px",
      height: (y2 - y1) + "px",
    });
    if (state.debugBoxes) {
      const label = document.createElement("span");
      label.className = "overlay-label";
      label.textContent = b.score < 1 ? `${b.cls} ${b.score.toFixed(2)}` : b.cls;
      el.appendChild(label);
    }
    els.canvas.appendChild(el);
  }
}

function toggleDebug() {
  state.debugBoxes = !state.debugBoxes;
  // Each debug session opens with every layer on, whatever was switched
  // off during the last one.
  if (state.debugBoxes) state.debugOverrides = {};
  // Goes through onLayersChanged rather than straight to render: flipping
  // the flag changes which classes count as enabled, so the panel's reveal
  // sequence grows on the way in and shrinks on the way out — textIdx has
  // to be re-clamped and the settings checkboxes re-synced, on top of the
  // re-render that clip-path, cover visibility and overlay labels need.
  onLayersChanged();
}

function renderCovers() {
  els.canvas.querySelectorAll(".cover").forEach(n => n.remove());
  // Debug mode drops the covers entirely — they'd occlude the raw
  // detections we're here to inspect.
  if (state.fullPage || state.debugBoxes || isSequenceless(currentPage())) return;
  const page = currentPage();
  // Own reveal units: non-bridge revealed via textIdx; bridge bubbles
  // only revealed when the bridge itself has been (or is being) shown.
  panelTexts().forEach((t, i) => {
    const revealed = isBridge(t)
      ? isBridgeRevealed(state.panelIdx, t)
      : i <= state.textIdx;
    els.canvas.appendChild(makeCover(t, revealed));
  });
  // "Intruder" bubbles: primary in a later panel but bleeding into this
  // one. Cover them until the bridge view reveals them.
  page.panels.forEach((p, idx) => {
    if (idx <= state.panelIdx) return;
    panelTexts(idx).forEach(t => {
      if (t.bridge_to !== state.panelIdx) return;
      els.canvas.appendChild(makeCover(t, isBridgeRevealed(idx, t)));
    });
  });
}

function makeCover(t, revealed) {
  const b = document.createElement("div");
  b.className = `cover cls-${t.cls}`;
  if (revealed) b.classList.add("revealed");
  const [x1, y1, x2, y2] = t.xyxy;
  Object.assign(b.style, {
    left: x1 + "px",
    top: y1 + "px",
    width: (x2 - x1) + "px",
    height: (y2 - y1) + "px",
  });
  return b;
}

function nextBridgeTarget() {
  // Which panel to show a bridge view with when leaving the current one.
  //
  // The common case first: a bridge across the border we're about to
  // cross. This one pauses on every pass — re-reading a panel re-shows
  // its bridge, mirroring how back()/advance() replay ordinary bubbles.
  //
  // Bridges to a *non-adjacent* panel (a bubble straddling two panels
  // that aren't consecutive in reading order — column layouts do this)
  // have no border-crossing moment, so without a fallback their covers
  // would never lift: the reveal loop skips bridge bubbles, and the old
  // adjacent-only check never fired for them. Show those once, the first
  // time their earlier panel is read out; `shownBridges` keeps them from
  // re-triggering on every later panel.
  const here = state.panelIdx;
  const panels = currentPage().panels;
  const nextIdx = here + 1;
  if (nextIdx < panels.length && findBridgeBubble(here, nextIdx)) return nextIdx;
  for (const t of panelTexts()) {
    if (isBridge(t) && !state.shownBridges.has(bridgeKey(here, t.bridge_to))) {
      return t.bridge_to;
    }
  }
  for (let idx = 0; idx < panels.length; idx++) {
    if (idx === here) continue;
    for (const t of panelTexts(idx)) {
      if (t.bridge_to === here && !state.shownBridges.has(bridgeKey(here, idx))) {
        return idx;
      }
    }
  }
  return -1;
}

function findBridgeBubble(fromIdx, toIdx) {
  // A bridge across the fromIdx <-> toIdx border may be stored on either
  // panel, depending on which one contains most of the bubble's area.
  return (
    panelTexts(fromIdx).find(t => t.bridge_to === toIdx) ||
    panelTexts(toIdx).find(t => t.bridge_to === fromIdx) ||
    null
  );
}

function bridgeBox() {
  // Zoom to the bridge bubble (with generous padding), not the whole
  // union of both panels — the user is here to read the bubble.
  // The padding is clamped to the union of both panels so we never spill
  // into unrelated art on the page.
  const cur = currentPanel();
  const sib = currentPage().panels[state.bridgeTo];
  const bubble = findBridgeBubble(state.panelIdx, state.bridgeTo);
  const union = [
    Math.min(cur.xyxy[0], sib.xyxy[0]),
    Math.min(cur.xyxy[1], sib.xyxy[1]),
    Math.max(cur.xyxy[2], sib.xyxy[2]),
    Math.max(cur.xyxy[3], sib.xyxy[3]),
  ];
  if (!bubble) return union;
  const [bx1, by1, bx2, by2] = bubble.xyxy;
  // Pad by 40% of the bubble's larger dimension so both sides of the
  // gutter are visible around it.
  const pad = 0.4 * Math.max(bx2 - bx1, by2 - by1);
  return [
    Math.max(union[0], bx1 - pad),
    Math.max(union[1], by1 - pad),
    Math.min(union[2], bx2 + pad),
    Math.min(union[3], by2 + pad),
  ];
}

function updateTransform() {
  const page = currentPage();
  // Debug mode forces a full-page view — colour-coded boxes are only
  // meaningful when you can see the whole page at once, and the clip-
  // path used by the panel view would hide most of them.
  const showFullPage =
    state.fullPage || state.debugBoxes || isSequenceless(page);
  const [vx1, vy1, vx2, vy2] = showFullPage
    ? [0, 0, page.width, page.height]
    : state.bridgeTo >= 0
      ? bridgeBox()
      : currentPanel().xyxy;
  const boxW = vx2 - vx1;
  const boxH = vy2 - vy1;
  const margin = 24;
  const vw = els.viewport.clientWidth - margin * 2;
  const vh = els.viewport.clientHeight - margin * 2;
  if (boxW <= 0 || boxH <= 0 || vw <= 0 || vh <= 0) return;
  const scale = Math.min(vw / boxW, vh / boxH);
  const dx = (els.viewport.clientWidth - boxW * scale) / 2 - vx1 * scale;
  const dy = (els.viewport.clientHeight - boxH * scale) / 2 - vy1 * scale;
  els.canvas.style.transform = `translate(${dx}px, ${dy}px) scale(${scale})`;
  // Clip the canvas to the current panel so adjacent panels don't bleed
  // into the letterbox space around it. inset() values are in the
  // canvas's local (image-pixel) coordinate space.
  if (showFullPage) {
    els.canvas.style.clipPath = "none";
  } else {
    const t = vy1;
    const r = page.width - vx2;
    const b = page.height - vy2;
    const l = vx1;
    els.canvas.style.clipPath = `inset(${t}px ${r}px ${b}px ${l}px)`;
  }
}

function updateHUD() {
  const p = state.pageIdx + 1;
  const P = state.manifest.pages.length;
  const page = currentPage();
  // Narrow screens: drop the "page" word and the full-page suffix (the ⛶
  // button lights up instead) so the counters survive a phone-width HUD.
  const compact = narrowUI.matches;
  const pageLabel = compact ? `${p}/${P}` : `page ${p}/${P}`;
  const debugSuffix = state.debugBoxes ? `  ·  debug (${(page.boxes || []).length})` : "";
  if (isPendingPage(page)) {
    els.progress.textContent =
      `${pageLabel}  ·  ${state.stalled ? "not panelled" : "panelling…"}`;
  } else if (isSkipPage(page)) {
    els.progress.textContent = `${pageLabel}  ·  filler${debugSuffix}`;
  } else {
    const panel = state.panelIdx + 1;
    const nPanels = page.panels.length;
    const nTexts = panelTexts().length;
    const shown = state.textIdx + 1;
    els.progress.textContent =
      `${pageLabel}  ·  panel ${panel}/${nPanels}` +
      (nTexts ? `  ·  bubble ${shown}/${nTexts}` : "  ·  (no text)") +
      (state.fullPage && !compact ? "  ·  full page" : "") +
      (state.bridgeTo >= 0 ? `  ·  bridge → panel ${state.bridgeTo + 1}` : "") +
      debugSuffix;
  }
  els.hudPrev.disabled = state.pageIdx === 0;
  els.hudNext.disabled = state.pageIdx === P - 1;
  els.fullpageToggle.dataset.on = state.fullPage ? "true" : "false";
  const showSideNav = state.fullPage || isSequenceless(page);
  els.pageNavPrev.dataset.visible = showSideNav ? "true" : "false";
  els.pageNavNext.dataset.visible = showSideNav ? "true" : "false";
  els.pageNavPrev.disabled = state.pageIdx === 0;
  els.pageNavNext.disabled = state.pageIdx === P - 1;
  updatePendingCard();
  updateBatchBar();
  // updateHUD() is called on every state mutation (via render() or
  // directly), so hooking persistence here covers every path.
  saveProgress();
}

function updatePendingCard() {
  if (els.pending.hidden) return;
  const { done, total } = batchCounts();
  els.pendingText.textContent = state.stalled
    ? "This page was never panelled — processing stopped early."
    : `Panelling this page… batch ${Math.min(done + 1, total)} of ${total}`;
}

/** Batches finished / total, derived from how many pages are detected.
 *  Batches complete atomically and in order, so rounding up is exact —
 *  including for a final short batch. */
function batchCounts() {
  const pages = state.manifest.pages;
  const size = Math.max(1, state.manifest.batch_size || pages.length);
  const detected = pages.filter(pg => !isPendingPage(pg)).length;
  return {
    done: Math.ceil(detected / size),
    total: Math.ceil(pages.length / size),
    detected,
    pages: pages.length,
  };
}

function updateBatchBar() {
  if (isComplete()) {
    els.batches.hidden = true;
    return;
  }
  const { done, total, detected, pages } = batchCounts();
  els.batches.hidden = false;
  els.batches.classList.toggle("is-stalled", state.stalled);

  // Rebuild the cells only when the count changes — this runs on every
  // click, and replacing the DOM would restart the pulse animation.
  if (els.batchesTrack.childElementCount !== total) {
    els.batchesTrack.replaceChildren(
      ...Array.from({ length: total }, () => {
        const cell = document.createElement("span");
        cell.className = "batch-cell";
        return cell;
      })
    );
  }
  els.batchesTrack.childNodes.forEach((cell, i) => {
    cell.classList.toggle("is-done", i < done);
    cell.classList.toggle("is-active", i === done && !state.stalled);
  });

  els.batchesLabel.textContent = state.stalled
    ? `stopped — ${detected}/${pages} pages panelled`
    : `batch ${Math.min(done + 1, total)}/${total}  ·  ${detected}/${pages} pages`;
}

function nextRevealableTextIdx(from) {
  // Skip over bridge bubbles when advancing — they belong to the bridge
  // view, not the inline reading sequence.
  const texts = panelTexts();
  let i = from;
  while (i < texts.length && isBridge(texts[i])) i += 1;
  return i;
}

function prevRevealableTextIdx(from) {
  const texts = panelTexts();
  let i = from;
  while (i >= 0 && isBridge(texts[i])) i -= 1;
  return i;
}

/** True when the view has no panel sequence to step through, so the only
 *  meaningful navigation is turning the page. */
function pageTurnMode() {
  return state.fullPage || isSequenceless(currentPage());
}

// ── Touch navigation ─────────────────────────────────────────────────────
// Two gestures share the touch handlers:
//
//   * Page-turn mode (full page, filler, pending): a horizontal drag
//     moves the whole page with the finger, shorts-style — the
//     neighbouring page rides in alongside as a ghost preview, and
//     releasing either commits the turn or glides everything back.
//   * Panel mode: the view is a zoomed crop, so dragging it sideways
//     would fight the zoom. A quick horizontal flick turns the page
//     instead, and taps keep their click behaviour.
const SWIPE_MIN_PX = 48;    // below this it's a sloppy tap, not a swipe
const SWIPE_MAX_MS = 600;   // slower than this is a hesitation, not a flick
// Panel view on touch: left third steps back, the rest advances — wide
// enough that "tap left to go back" is true wherever on the left you tap.
const TAP_BACK_EDGE = 1 / 3;
const DRAG_START_PX = 8;           // horizontal intent before tracking starts
const DRAG_COMMIT_FRACTION = 0.25; // dragged this far → the turn commits
const DRAG_FLICK_PX = 40;          // a short-but-fast throw also commits
const DRAG_FLICK_MS = 250;
// Resistance when dragging past the first or last page — the page
// follows a little, so the end of the chapter feels like an edge
// rather than a dead screen.
const DRAG_RUBBER_BAND = 0.35;

let gesture = null;  // one-finger gesture in flight; .drag set once tracking
let swipedAt = 0;    // suppresses the click a swipe may still fire

function reducedMotion() {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function onTouchStart(e) {
  if (e.touches.length !== 1) {
    // A second finger means pinch/scroll territory — stand down, and
    // glide any half-dragged page back where it was.
    if (gesture?.drag) settleDrag(gesture.drag, false);
    gesture = null;
    return;
  }
  landPendingTurn();
  gesture = {
    x: e.touches[0].clientX,
    y: e.touches[0].clientY,
    t: Date.now(),
    drag: null,
  };
}

function onTouchMove(e) {
  if (!gesture || e.touches.length !== 1) return;
  const dx = e.touches[0].clientX - gesture.x;
  const dy = e.touches[0].clientY - gesture.y;
  if (!gesture.drag) {
    if (!pageTurnMode() || reducedMotion()) return;
    if (Math.abs(dx) < DRAG_START_PX || Math.abs(dx) < Math.abs(dy) * 1.2) {
      return;
    }
    gesture.drag = startDrag();
  }
  // The drag owns this touch — no browser overscroll/refresh gestures.
  e.preventDefault();
  moveDrag(gesture.drag, dx);
}

function onTouchCancel() {
  if (gesture?.drag) settleDrag(gesture.drag, false);
  gesture = null;
}

function onTouchEnd(e) {
  if (!gesture || e.touches.length > 0) return;
  const g = gesture;
  gesture = null;
  const dx = e.changedTouches[0].clientX - g.x;
  const dy = e.changedTouches[0].clientY - g.y;
  const dt = Date.now() - g.t;
  if (g.drag) {
    swipedAt = Date.now();
    const pulled = g.drag.dx;
    const commit =
      Math.abs(pulled) > g.drag.vpw * DRAG_COMMIT_FRACTION ||
      (Math.abs(pulled) > DRAG_FLICK_PX && dt < DRAG_FLICK_MS);
    settleDrag(g.drag, commit);
    return;
  }
  // No drag started (panel mode, vertical noise, reduced motion): the
  // quick-flick page turn.
  if (dt > SWIPE_MAX_MS) return;
  if (Math.abs(dx) < SWIPE_MIN_PX || Math.abs(dx) < Math.abs(dy) * 1.5) return;
  swipedAt = Date.now();
  (dx < 0 ? nextPage : prevPage)();
}

function startDrag() {
  cleanupSlide();
  const vpw = els.viewport.clientWidth;
  const pages = state.manifest.pages;
  return {
    vpw,
    dx: 0,
    prev: state.pageIdx > 0 ? makeGhost(state.pageIdx - 1, -vpw) : null,
    next:
      state.pageIdx < pages.length - 1
        ? makeGhost(state.pageIdx + 1, vpw)
        : null,
  };
}

function moveDrag(drag, dx) {
  if ((dx > 0 && !drag.prev) || (dx < 0 && !drag.next)) {
    dx *= DRAG_RUBBER_BAND;
  }
  drag.dx = dx;
  els.flip.style.transform = `translateX(${dx}px)`;
  if (drag.prev) drag.prev.style.transform = `translateX(${dx - drag.vpw}px)`;
  if (drag.next) drag.next.style.transform = `translateX(${dx + drag.vpw}px)`;
}

/** Finish a drag: slide on to the neighbouring page, or glide back. */
function settleDrag(drag, commit) {
  const dir = drag.dx < 0 ? 1 : -1;
  const ghostIn = dir > 0 ? drag.next : drag.prev;
  const ghostOut = dir > 0 ? drag.prev : drag.next;
  if (ghostOut) ghostOut.remove();
  if (commit && ghostIn) {
    const target = state.pageIdx + dir;
    const swap = () => applyPage(target);
    pendingTurnSwap = swap;
    slideAnim(ghostIn, drag.dx + dir * drag.vpw, 0);
    slideAnim(els.flip, drag.dx, -dir * drag.vpw, () => {
      if (pendingTurnSwap !== swap) return; // landed early by a newer turn
      pendingTurnSwap = null;
      swap();
    });
    return;
  }
  slideAnim(els.flip, drag.dx, 0, () => {
    for (const a of els.flip.getAnimations()) a.cancel();
    els.flip.style.transform = "";
  });
  if (ghostIn) {
    slideAnim(ghostIn, drag.dx + dir * drag.vpw, dir * drag.vpw, () =>
      ghostIn.remove()
    );
  }
}

/** Viewport clicks turn the page in full-page mode — right edge forward,
 *  left edge back — and step the reveal sequence otherwise. On touch
 *  devices the panel view also gives the left edge to back(), because
 *  there is no ← key to retreat with. */
function onViewportClick(e) {
  // Browsers don't promise a big swipe won't also deliver a click; a
  // page turn that instantly advances a bubble on the new page is jarring.
  if (Date.now() - swipedAt < 500) return;
  const rect = els.viewport.getBoundingClientRect();
  if (rect.width <= 0) return;
  const x = (e.clientX - rect.left) / rect.width;
  if (!pageTurnMode()) {
    if (touchUI.matches && x <= TAP_BACK_EDGE) back();
    else advance();
    return;
  }
  if (x >= PAGE_TURN_EDGE_RIGHT) nextPage();
  else if (x <= PAGE_TURN_EDGE_LEFT) prevPage();
  // Between the two edges nothing happens, by design — see the constants.
}

function advance() {
  if (state.fullPage) { nextPage(); return; }
  if (isSequenceless(currentPage())) {
    if (state.pageIdx < state.manifest.pages.length - 1) {
      state.pageIdx += 1;
      state.panelIdx = 0;
      state.textIdx = -1;
      state.bridgeTo = -1;
      state.shownBridges = new Set();
      render();
    }
    return;
  }
  const nextText = nextRevealableTextIdx(state.textIdx + 1);
  if (nextText < panelTexts().length) {
    state.textIdx = nextText;
    renderCovers();
    updateHUD();
    emit("reveal", { page: state.pageIdx, panel: state.panelIdx, text: state.textIdx });
    return;
  }
  // All non-bridge bubbles in this panel revealed. If a bridge involves
  // this panel, pause on the bridge view so the user can read the
  // straddling balloon before moving on.
  if (state.bridgeTo < 0) {
    const target = nextBridgeTarget();
    if (target >= 0) {
      state.bridgeTo = target;
      state.shownBridges.add(bridgeKey(state.panelIdx, target));
      renderCovers();
      updateTransform();
      updateHUD();
      return;
    }
  }
  state.bridgeTo = -1;
  if (state.panelIdx < currentPage().panels.length - 1) {
    state.panelIdx += 1;
    state.textIdx = -1;
    render();
    return;
  }
  if (state.pageIdx < state.manifest.pages.length - 1) {
    state.pageIdx += 1;
    state.panelIdx = 0;
    state.textIdx = -1;
    state.shownBridges = new Set();
    render();
  }
}

function back() {
  if (state.fullPage) { prevPage(); return; }
  if (isSequenceless(currentPage())) {
    if (state.pageIdx > 0) {
      state.pageIdx -= 1;
      const prev = currentPage();
      state.panelIdx = Math.max(0, prev.panels.length - 1);
      state.textIdx = isSequenceless(prev)
        ? -1
        : prevRevealableTextIdx(panelTexts().length - 1);
      state.bridgeTo = -1;
      state.shownBridges = new Set();
      render();
    }
    return;
  }
  // Exit a bridge view without unrevealing anything — the connecting
  // bubble stays visible on the current panel.
  if (state.bridgeTo >= 0) {
    state.bridgeTo = -1;
    renderCovers();
    updateTransform();
    updateHUD();
    return;
  }
  if (state.textIdx >= 0) {
    // Step back one non-bridge bubble so "back" mirrors "advance".
    state.textIdx = prevRevealableTextIdx(state.textIdx - 1);
    renderCovers();
    updateHUD();
    return;
  }
  if (state.panelIdx > 0) {
    state.panelIdx -= 1;
    // Land after any trailing bridge bubbles.
    state.textIdx = prevRevealableTextIdx(panelTexts().length - 1);
    render();
    return;
  }
  if (state.pageIdx > 0) {
    state.pageIdx -= 1;
    const prev = currentPage();
    if (isSequenceless(prev)) {
      state.panelIdx = 0;
      state.textIdx = -1;
    } else {
      state.panelIdx = prev.panels.length - 1;
      state.textIdx = prevRevealableTextIdx(panelTexts().length - 1);
    }
    state.shownBridges = new Set();
    render();
  }
}

// ── Page-turn slide ──────────────────────────────────────────────────────
// In full-page mode (and on filler/pending pages) a page turn slides the
// whole screen sideways, shorts-style: the current page rides out and
// the neighbour rides in beside it. The moving pieces are #flip (which
// wraps the canvas, so this composes with the canvas's own fit/zoom
// transform) and a "ghost" — a plain fitted <img> of the neighbouring
// page, cheap to stamp out because the preloader has already decoded it.
const SLIDE_MS = 260;
const SLIDE_EASING = "cubic-bezier(.25,.8,.35,1)";

// The state swap of the turn currently animating. Kept so a second turn
// that arrives mid-flight can land it immediately — rapid taps must
// advance two pages, not eat one.
let pendingTurnSwap = null;

function landPendingTurn() {
  if (!pendingTurnSwap) return;
  const land = pendingTurnSwap;
  pendingTurnSwap = null;
  land();
}

function slideAnim(el, fromX, toX, done) {
  const a = el.animate(
    [
      { transform: `translateX(${fromX}px)` },
      { transform: `translateX(${toX}px)` },
    ],
    { duration: SLIDE_MS, easing: SLIDE_EASING, fill: "forwards" }
  );
  if (done) a.onfinish = done;
  return a;
}

/** Drop any in-flight slide: transforms reset, ghosts gone. */
function cleanupSlide() {
  if (els.flip.getAnimations) {
    for (const a of els.flip.getAnimations()) a.cancel();
  }
  els.flip.style.transform = "";
  els.viewport.querySelectorAll(".page-ghost").forEach((n) => n.remove());
}

/**
 * A stand-in for a neighbouring page while it slides: just the page
 * image, laid out exactly as updateTransform would fit the full page,
 * parked at `offsetX`. Overlays and covers appear when the real render
 * lands at the end of the slide.
 */
function makeGhost(idx, offsetX) {
  const page = state.manifest.pages[idx];
  const wrap = document.createElement("div");
  wrap.className = "page-ghost";
  if (isPendingPage(page)) wrap.classList.add("is-pending");
  wrap.style.transform = `translateX(${offsetX}px)`;
  const margin = 24;
  const availW = els.viewport.clientWidth - margin * 2;
  const availH = els.viewport.clientHeight - margin * 2;
  const scale = Math.min(availW / page.width, availH / page.height);
  const w = page.width * scale;
  const h = page.height * scale;
  const img = document.createElement("img");
  img.src = `${state.manifest.pages_base}/${page.image}`;
  img.draggable = false;
  Object.assign(img.style, {
    left: (els.viewport.clientWidth - w) / 2 + "px",
    top: (els.viewport.clientHeight - h) / 2 + "px",
    width: w + "px",
    height: h + "px",
  });
  wrap.appendChild(img);
  els.viewport.appendChild(wrap);
  return wrap;
}

/** Land on `target` and clear whatever slide got us there. */
function applyPage(target) {
  state.pageIdx = target;
  state.panelIdx = 0;
  state.textIdx = -1;
  state.bridgeTo = -1;
  state.shownBridges = new Set();
  render();
  cleanupSlide();
}

/** Button/key/tap-edge page turns: the same slide, without the finger. */
function animatePageTurn(dir, target, swap) {
  if (typeof els.flip.animate !== "function" || reducedMotion()) {
    swap();
    return;
  }
  cleanupSlide();
  const vpw = els.viewport.clientWidth;
  const ghost = makeGhost(target, dir * vpw);
  pendingTurnSwap = swap;
  slideAnim(ghost, dir * vpw, 0);
  slideAnim(els.flip, 0, -dir * vpw, () => {
    if (pendingTurnSwap !== swap) return; // landed early by a newer turn
    pendingTurnSwap = null;
    swap();
  });
}

function turnPage(dir) {
  // Land any turn still animating BEFORE reading pageIdx — otherwise a
  // rapid second tap computes its target against a page that is about
  // to be swapped out from under it.
  landPendingTurn();
  const target = state.pageIdx + dir;
  if (target < 0 || target >= state.manifest.pages.length) return;
  const swap = () => applyPage(target);
  // Panel-mode page changes keep the existing zoom transition — the
  // slide is the full-page (and filler/pending) browsing gesture.
  if (pageTurnMode()) animatePageTurn(dir, target, swap);
  else swap();
}

function nextPage() { turnPage(1); }

function prevPage() { turnPage(-1); }

function toggleFullPage() {
  state.fullPage = !state.fullPage;
  state.bridgeTo = -1;
  renderCovers();
  renderOverlays(); // reveal classes switch between covers and outlines
  updateTransform();
  updateHUD();
  emit("fullpage", { on: state.fullPage });
}

function restartPanel() {
  state.textIdx = -1;
  state.bridgeTo = -1;
  renderCovers();
  updateTransform();
  updateHUD();
}

function onKey(e) {
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
  if (e.key === "Escape") { toggleSettings(false); return; }
  if (e.shiftKey && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
    e.preventDefault();
    (e.key === "ArrowRight" ? nextPage : prevPage)();
    return;
  }
  switch (e.key) {
    case " ":
    case "ArrowRight":
    case "ArrowDown":
      e.preventDefault(); advance(); break;
    case "ArrowLeft":
    case "ArrowUp":
      e.preventDefault(); back(); break;
    case "f": case "F":
      toggleFullPage(); break;
    case "r": case "R":
      restartPanel(); break;
    case "d": case "D":
      if (state.debugAllowed) toggleDebug();
      break;
    case "s": case "S":
      toggleSettings(); break;
  }
}

boot();
