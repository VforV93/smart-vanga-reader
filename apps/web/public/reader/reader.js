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
// a cookie. See LAYER_COOKIE — and PREFS_COOKIE for the control
// preferences (which side is forward, which way scrolling runs).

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
  prefs: null,             // control preferences; see DEFAULT_PREFS.
  localPages: null,        // page name -> blob URL, when the embedding app
                           // holds the chapter's images itself. Null under
                           // `svr-reader serve` and for the bundled demo,
                           // where pages_base serves them.
};

const els = {
  canvas: document.getElementById("page-canvas"),
  clip: document.getElementById("page-clip"),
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
  pageNavLeft: document.getElementById("page-nav-left"),
  pageNavRight: document.getElementById("page-nav-right"),
  settings: document.getElementById("settings"),
  hint: document.getElementById("hint"),
  fullpageToggle: document.getElementById("fullpage-toggle"),
  settingsOpen: document.getElementById("settings-open"),
  settingsClose: document.getElementById("settings-close"),
  settingsClasses: document.getElementById("settings-classes"),
  settingsSummary: document.getElementById("settings-summary"),
  settingsReset: document.getElementById("settings-reset"),
  settingsAdvanced: document.getElementById("settings-advanced"),
  settingsControls: document.getElementById("settings-controls"),
  optInvert: document.getElementById("opt-invert"),
  optVertical: document.getElementById("opt-vertical"),
  optPanelScroll: document.getElementById("opt-panel-scroll"),
};

// Display order for the layer list — reading machinery first, then the
// art annotations. Classes a future detector adds land at the end.
// Full-page click zones, as fractions of the viewport width measured from
// the back edge (onViewportClick mirrors the fraction when "forward is on
// the left"). The middle band between them is deliberately inert: in
// full-page mode you're looking at the artwork, and a stray click on it
// shouldn't cost you your place. The edges are wide enough to hit without
// aiming, and the side arrows sit inside them so the affordance matches
// the behaviour.
const PAGE_TURN_EDGE_BACK = 0.35;
const PAGE_TURN_EDGE_FORWARD = 0.65;

// Coarse pointer ≈ touch device. Swipes turn pages, the back edge of the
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
const COOKIE_MAX_AGE = 60 * 60 * 24 * 365;

// How the reader's inputs map to "forward" and "back". Personal rather
// than per-chapter — someone reading left-handed wants the same mapping
// everywhere — so it rides in its own cookie next to the layer set, and
// unlike the layers every key has a fixed default.
// Mirrored (cookie name, keys, defaults) by the React app's reader of the
// same cookie: apps/web/src/lib/reader-prefs.ts. Change them together.
const PREFS_COOKIE = "svr_reader_prefs";
const DEFAULT_PREFS = {
  invert: false,      // forward lives on the left instead of the right
  vertical: false,    // swipes/scrolls run up-down instead of left-right
  panelScroll: false, // in panel view a scroll steps panels, not pages
};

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

// ── Settings storage ─────────────────────────────────────────────────────
// Both settings cookies hold a flat JSON object of booleans, so they read
// and write through the same pair of helpers. Anything else that turns up
// in one (hand-edited, or written by an older build) is dropped rather
// than trusted.

function readBoolCookie(name) {
  const hit = document.cookie
    .split("; ")
    .find(c => c.startsWith(`${name}=`));
  if (!hit) return {};
  try {
    const parsed = JSON.parse(decodeURIComponent(hit.slice(name.length + 1)));
    if (!parsed || typeof parsed !== "object") return {};
    const out = {};
    for (const [key, on] of Object.entries(parsed)) {
      if (typeof on === "boolean") out[key] = on;
    }
    return out;
  } catch { return {}; }
}

function writeBoolCookie(name, value) {
  document.cookie =
    `${name}=${encodeURIComponent(JSON.stringify(value))}` +
    `; path=/; max-age=${COOKIE_MAX_AGE}; samesite=lax`;
}

// ── Control preferences ──────────────────────────────────────────────────

function loadPrefs() {
  state.prefs = { ...DEFAULT_PREFS, ...readBoolCookie(PREFS_COOKIE) };
}

function setPref(key, on) {
  state.prefs[key] = on;
  writeBoolCookie(PREFS_COOKIE, state.prefs);
  syncPrefRows();
  // The side arrows advertise the click zones, and inverting swaps which
  // page each one turns to — so the HUD has to be redrawn, not just the
  // checkbox.
  updateHUD();
  emitPrefs();
}

function resetPrefs() {
  state.prefs = { ...DEFAULT_PREFS };
  writeBoolCookie(PREFS_COOKIE, state.prefs);
  syncPrefRows();
  updateHUD();
  emitPrefs();
}

function syncPrefRows() {
  els.optInvert.checked = state.prefs.invert;
  els.optVertical.checked = state.prefs.vertical;
  els.optPanelScroll.checked = state.prefs.panelScroll;
  els.settingsSummary.textContent = prefsSummary();
  els.hint.textContent = hintText();
}

/** The keyboard legend in the HUD. Built here rather than written into
 *  the markup because two things move it: the arrow that means "forward",
 *  and whether debug is available at all in this build. */
function hintText() {
  const forward = state.prefs.invert ? "←" : "→";
  const backward = state.prefs.invert ? "→" : "←";
  const parts = [
    `${forward} / Space: next`,
    `${backward}: back`,
    "Shift+←/→: page",
    "F: full page",
    "R: restart panel",
  ];
  if (state.debugAllowed) parts.push("D: debug");
  parts.push("S: settings");
  return parts.join(" · ");
}

/** Phone-width disclosure for the controls (see reader.css). */
function toggleAdvanced(force) {
  const open =
    force === undefined ? els.settingsControls.dataset.open !== "true" : force;
  els.settingsControls.dataset.open = open ? "true" : "false";
  els.settingsAdvanced.setAttribute("aria-expanded", open ? "true" : "false");
}

/** The three checkboxes in one sentence, so nobody has to combine them
 *  in their head. Shown under the Controls section. */
function prefsSummary() {
  const { invert, vertical, panelScroll } = state.prefs;
  const forward = invert ? "left" : "right";
  const backward = invert ? "right" : "left";
  const gesture = vertical
    ? (invert ? "Swipe down (or scroll up)" : "Swipe up (or scroll down)")
    : (invert ? "Swipe right (or scroll left)" : "Swipe left (or scroll right)");
  const target = panelScroll
    ? "for the next panel, or the next page when you're on a full page"
    : "for the next page";
  return (
    `Right now: click or tap the ${forward} side to move forward, ` +
    `the ${backward} side to go back. ${gesture} ${target}. ` +
    `On a keyboard, ${invert ? "←" : "→"} moves forward and ` +
    `${invert ? "→" : "←"} goes back.`
  );
}

// ── Layer settings ───────────────────────────────────────────────────────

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
  state.overrides = readBoolCookie(LAYER_COOKIE);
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
  writeBoolCookie(LAYER_COOKIE, state.overrides);
  onLayersChanged();
  emit("layer", { cls, on });
}

function resetSettings() {
  // The control prefs aren't debug-scoped, so they reset regardless of
  // which mode the layer list is in.
  resetPrefs();
  // In debug, layer "reset" means back to the all-on the session opened
  // with — the persistent config isn't in play, so it isn't cleared.
  if (state.debugBoxes) {
    state.debugOverrides = {};
    onLayersChanged();
    return;
  }
  state.overrides = {};
  writeBoolCookie(LAYER_COOKIE, state.overrides);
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
// so the interactions it reacts to are announced via postMessage — plus
// the control preferences, because narration that says "tap the right
// side" has to follow the setting that decides which side is forward.
// Commands exist for the same reason in reverse: on touch devices the
// tutorial can't tell the user to "press F", so its balloons need buttons
// that do it. Standalone (no parent window) both directions are inert.

function emitPrefs() { emit("prefs", { ...state.prefs }); }

function emit(event, detail) {
  if (window.parent === window) return;
  window.parent.postMessage(
    { type: "svr-reader", event, ...detail },
    window.location.origin
  );
}

// Resolves the wait in boot() once the page images arrive; see localPages().
let localPagesReady = null;

window.addEventListener("message", (e) => {
  if (e.origin !== window.location.origin) return;
  const d = e.data;
  if (!d) return;
  if (d.type === "svr-reader-pages") {
    state.localPages = d.urls || {};
    if (localPagesReady) {
      localPagesReady();
      localPagesReady = null;
    } else if (state.manifest) {
      render();
    }
    return;
  }
  if (d.type !== "svr-reader-cmd" || !state.manifest) return;
  if (d.cmd === "fullpage") toggleFullPage();
  else if (d.cmd === "settings") toggleSettings(d.open);
  else if (d.cmd === "advanced") toggleAdvanced(d.open);
});

/**
 * Where a page's image comes from.
 *
 * The chapter's images may live only in the embedding app's browser
 * storage — the server holds a page's bytes just long enough to panel
 * it, and not at all for one answered from the prediction cache. When
 * they've been handed over, they win; the manifest's own base is the
 * fallback, which is what keeps `svr-reader serve` and the bundled demo
 * chapter working untouched.
 */
function pageSrc(page) {
  const local = state.localPages && state.localPages[page.image];
  return local || `${state.manifest.pages_base}/${page.image}`;
}

/**
 * Wait for the embedding app to hand over this chapter's images.
 *
 * Gated at boot rather than patched in afterwards: the first render
 * would otherwise ask the server for pages it does not have, and the
 * chapter would flash a screenful of broken images before the message
 * landed. The timeout is the escape hatch for a parent that never
 * answers — the pages then fail to load and say so, which is a better
 * end than a reader stuck on "loading…" forever.
 */
const LOCAL_PAGES_TIMEOUT_MS = 8000;

function localPages() {
  return new Promise((resolve) => {
    localPagesReady = resolve;
    setTimeout(resolve, LOCAL_PAGES_TIMEOUT_MS);
  });
}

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
  if (qs.get("debug") === "0") state.debugAllowed = false;
  if (state.debugAllowed && qs.get("debug") === "1") state.debugBoxes = true;
  progressStorageKey = `svr:reader-progress:${url}`;
  state.manifestUrl = url;
  loadPrefs();
  syncPrefRows();
  try {
    if (qs.get("local") === "1") await localPages();
    state.manifest = await fetchManifest(url);
    if (!state.manifest.pages?.length) throw new Error("manifest has no pages");
    initLayers();
    loadProgress();
    render();
    saveProgress();
    emit("ready", { pages: state.manifest.pages.length });
    emitPrefs();
    schedulePoll();
    // A page that will not load is not something the manifest can
    // express: the images may live only in the browser the chapter was
    // opened in, and this may not be it. The embedding app is the half
    // that can do something about that, so it gets told.
    els.image.addEventListener("error", () =>
      emit("missing", { page: currentPage().image }));
    window.addEventListener("resize", () => updateTransform(true));
    narrowUI.addEventListener("change", updateHUD);
    document.addEventListener("keydown", onKey);
    els.viewport.addEventListener("click", onViewportClick);
    // Not passive: a sideways trackpad scroll is the browser's own
    // back-gesture, and it has to be ours instead.
    els.viewport.addEventListener("wheel", onWheel, { passive: false });
    els.viewport.addEventListener("touchstart", onTouchStart, { passive: true });
    // Not passive: an active page drag preventDefaults the browser's own
    // overscroll/refresh gestures so the page tracks the finger cleanly.
    els.viewport.addEventListener("touchmove", onTouchMove, { passive: false });
    els.viewport.addEventListener("touchend", onTouchEnd, { passive: true });
    els.viewport.addEventListener("touchcancel", onTouchCancel, { passive: true });
    const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
    els.hudPrev.addEventListener("click", stop(prevPage));
    els.hudNext.addEventListener("click", stop(nextPage));
    // The side arrows sit inside the click zones they advertise, so they
    // turn the page that side of the screen turns — which "forward is on
    // the left" swaps.
    els.pageNavLeft.addEventListener("click", stop(() => sideTurn(-1)));
    els.pageNavRight.addEventListener("click", stop(() => sideTurn(1)));
    els.fullpageToggle.addEventListener("click", stop(toggleFullPage));
    els.settingsOpen.addEventListener("click", stop(() => toggleSettings()));
    els.settingsClose.addEventListener("click", stop(() => toggleSettings(false)));
    els.settingsReset.addEventListener("click", stop(resetSettings));
    els.settingsAdvanced.addEventListener("click", stop(() => toggleAdvanced()));
    els.optInvert.addEventListener("change", () =>
      setPref("invert", els.optInvert.checked));
    els.optVertical.addEventListener("change", () =>
      setPref("vertical", els.optVertical.checked));
    els.optPanelScroll.addEventListener("change", () =>
      setPref("panelScroll", els.optPanelScroll.checked));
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
//
// How many is a memory decision, not a bandwidth one. A decoded 1400x2100
// page is ~11MB of bitmap and a 2000x3000 one ~23MB, and these are held
// deliberately alive; eight neighbours plus the page on screen is over
// 100MB of decoded images. A laptop absorbs that. A phone's whole image
// decode budget is around that size, so overrunning it makes Chrome evict
// decodes and raster tiles *while you read* — which looks like parts of a
// page not being there until you nudge the view. Keep the window to the
// two pages a turn can reach where memory is tight; that is still enough
// for the page-turn ghost, which only ever previews an immediate
// neighbour. deviceMemory is Chromium-only and absent elsewhere, hence the
// pointer check alongside it.
const PRELOAD_RADIUS =
  touchUI.matches || (navigator.deviceMemory || 8) <= 4 ? 1 : 4;
const preloadedPages = new Map(); // src -> Image, kept alive while in window

function preloadNeighbours() {
  const pages = state.manifest.pages;
  const wanted = [];
  for (let d = 1; d <= PRELOAD_RADIUS; d++) {
    for (const i of [state.pageIdx + d, state.pageIdx - d]) {
      if (i >= 0 && i < pages.length) {
        wanted.push(pageSrc(pages[i]));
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

/**
 * Can this page's artwork be shown in the very next frame?
 *
 * A page turn slides the current page out and a ghost of the neighbour in.
 * If the neighbour's image has not arrived, the ghost is an empty box: the
 * page you were reading leaves and nothing takes its place, so the screen
 * goes black for the length of the slide. An instant turn is much better
 * than that, so the callers fall back to one. The preloader keeps the
 * immediate neighbours warm, so this is the exception — a cold jump, a slow
 * connection, or turning faster than the pages load.
 */
function pageImageReady(page) {
  const src = pageSrc(page);
  if (els.image.getAttribute("src") === src && els.image.complete) return true;
  const warm = preloadedPages.get(src);
  return !!(warm && warm.complete && warm.naturalWidth > 0);
}

function render() {
  const page = currentPage();
  const src = pageSrc(page);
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
  // re-render that the crop, cover visibility and overlay labels need.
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

// ── The zoom glide ───────────────────────────────────────────────────────
// Moving between panels changes two things at once: where the artwork sits
// (a transform on #page-canvas) and which rectangle of the glass shows it
// (#page-clip). They have to arrive together. Left to a CSS transition they
// do not — they are separate properties, interpolated independently, and
// the crop reaches the destination panel's width while the artwork is still
// on its way, cutting a rectangle out of the page.
//
// So neither is transitioned. One rAF loop drives a single progress value
// through the same 380ms and the same easing curve the CSS transition used,
// and *derives* both the crop and the transform from it every frame. There
// is one source of truth — the view: the box of the page being looked at,
// in image pixels — and everything on screen is computed from it, so the
// panel's edges are glued to the artwork for the whole glide and there is
// nothing left to tighten afterwards.
//
// It is also cheaper than a compositor transition. Blink gives a transform
// node with a *running animation* an unbounded cull rect, so a CSS glide
// repaints the whole page every frame; a transform restyled per frame from
// script is an ordinary style change, and the cull rect stays inside the
// crop — which now tracks the panel rather than being held open across it.

const ZOOM_MS = 380;

/** cubic-bezier(.4, 0, .2, 1) — the curve the CSS transition used, so the
 *  glide keeps exactly the motion it had. Newton's method to invert x, then
 *  the matching y; well inside a pixel over this duration. */
function cubicBezierEase(x1, y1, x2, y2) {
  const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
  const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
  const atX = (t) => ((ax * t + bx) * t + cx) * t;
  const slopeX = (t) => (3 * ax * t + 2 * bx) * t + cx;
  return (x) => {
    let t = x;
    for (let i = 0; i < 6; i++) {
      const err = atX(t) - x;
      if (Math.abs(err) < 1e-6) break;
      const s = slopeX(t);
      if (Math.abs(s) < 1e-6) break;
      t -= err / s;
    }
    return ((ay * t + by) * t + cy) * t;
  };
}
const easeZoom = cubicBezierEase(.4, 0, .2, 1);

/** Rounded to a thousandth of a pixel: far below anything that can show,
 *  and it keeps a float that drifted in its last digits from counting as a
 *  new layout. Also the reason no value ever reaches CSS in exponent
 *  notation, which CSS would reject. */
function px(v) { return v.toFixed(3) + "px"; }

/**
 * Everything on screen, computed from one view.
 *
 * `open` is how far the crop has let go of the box and spread to the whole
 * viewport: 0 in panel view, where the crop is exactly the box's on-screen
 * rectangle, and 1 for the full page, where it is the viewport (the page
 * already fits inside it, so nothing is cut, and debug labels that overhang
 * the top of the page survive). In between it is a blend of the two, which
 * always contains the box — so a glide in or out of the full page cannot
 * cut either, even though only `open === 0` is glued to the panel edges.
 */
function fitView(view) {
  const margin = 24;
  const vpW = els.viewport.clientWidth;
  const vpH = els.viewport.clientHeight;
  const boxW = view.vx2 - view.vx1;
  const boxH = view.vy2 - view.vy1;
  if (boxW <= 0 || boxH <= 0 || vpW - margin * 2 <= 0 || vpH - margin * 2 <= 0) {
    return null;
  }
  const scale = Math.min((vpW - margin * 2) / boxW, (vpH - margin * 2) / boxH);
  // Where the page's top-left corner lands on the glass, such that the
  // chosen box ends up centred.
  const dx = (vpW - boxW * scale) / 2 - view.vx1 * scale;
  const dy = (vpH - boxH * scale) / 2 - view.vy1 * scale;
  const bl = dx + view.vx1 * scale;
  const bt = dy + view.vy1 * scale;
  const o = view.open;
  const cl = bl * (1 - o);
  const ct = bt * (1 - o);
  const cw = boxW * scale * (1 - o) + vpW * o;
  const ch = boxH * scale * (1 - o) + vpH * o;
  // #page-canvas is positioned inside the crop, so its translate is
  // relative to the crop's origin rather than the viewport's. The page
  // keeps its image-pixel coordinate space either way, which is what every
  // cover and overlay is positioned in.
  return { cl, ct, cw, ch, tx: dx - cl, ty: dy - ct, scale };
}

function applyView(view) {
  const f = fitView(view);
  if (!f) return;
  els.clip.style.left = px(f.cl);
  els.clip.style.top = px(f.ct);
  els.clip.style.width = px(f.cw);
  els.clip.style.height = px(f.ch);
  els.canvas.style.transform =
    `translate(${px(f.tx)}, ${px(f.ty)}) scale(${f.scale})`;
  appliedView = view;
}

function lerpView(a, b, e) {
  return {
    vx1: a.vx1 + (b.vx1 - a.vx1) * e,
    vy1: a.vy1 + (b.vy1 - a.vy1) * e,
    vx2: a.vx2 + (b.vx2 - a.vx2) * e,
    vy2: a.vy2 + (b.vy2 - a.vy2) * e,
    open: a.open + (b.open - a.open) * e,
  };
}

// The view currently on screen — the interpolated one while a glide runs,
// which is what makes an interrupted glide continue from where the eye last
// saw it rather than snapping back to its start.
let appliedView = null;
let zoomRaf = 0;
// The target the last call asked for, so a repeated request for the view we
// are already showing (or already gliding towards) is ignored rather than
// restarting the glide. The viewport is part of it because the fit depends
// on it: a resize genuinely is a new target.
let zoomKey = "";

function stopZoom() {
  if (zoomRaf) cancelAnimationFrame(zoomRaf);
  zoomRaf = 0;
}

function glideTo(view, immediate) {
  stopZoom();
  if (immediate || !appliedView || reducedMotion()) {
    applyView(view);
    return;
  }
  const from = appliedView;
  const start = performance.now();
  const step = (now) => {
    const t = Math.min(1, (now - start) / ZOOM_MS);
    applyView(t >= 1 ? view : lerpView(from, view, easeZoom(t)));
    zoomRaf = t < 1 ? requestAnimationFrame(step) : 0;
  };
  zoomRaf = requestAnimationFrame(step);
}

function updateTransform(immediate) {
  const page = currentPage();
  // Debug mode forces a full-page view — colour-coded boxes are only
  // meaningful when you can see the whole page at once, and the crop
  // used by the panel view would hide most of them.
  const showFullPage =
    state.fullPage || state.debugBoxes || isSequenceless(page);
  const [vx1, vy1, vx2, vy2] = showFullPage
    ? [0, 0, page.width, page.height]
    : state.bridgeTo >= 0
      ? bridgeBox()
      : currentPanel().xyxy;
  const view = { vx1, vy1, vx2, vy2, open: showFullPage ? 1 : 0 };
  // updateTransform() runs on every state change *and* on every resize, and
  // on a phone `resize` is a stream: Chrome fires it through the whole
  // URL-bar collapse, and the React app sizes the iframe with `h-dvh`,
  // which tracks that. Asking again for the view already on its way would
  // restart the glide on each one.
  const key = `${vx1}|${vy1}|${vx2}|${vy2}|${view.open}|` +
    `${els.viewport.clientWidth}|${els.viewport.clientHeight}`;
  if (key === zoomKey) return;
  zoomKey = key;
  // A resize is not a navigation: the view should follow the new viewport
  // straight away rather than glide to it.
  glideTo(view, immediate);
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
  for (const [side, el] of [[-1, els.pageNavLeft], [1, els.pageNavRight]]) {
    const forward = sideDir(side) > 0;
    el.dataset.visible = showSideNav ? "true" : "false";
    el.textContent = forward ? "›" : "‹";
    el.setAttribute("aria-label", forward ? "Next page" : "Previous page");
    el.disabled = forward ? state.pageIdx === P - 1 : state.pageIdx === 0;
  }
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
    ? "This page was never panelled. Processing stopped early."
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
    ? `stopped  ·  ${detected}/${pages} pages panelled`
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

// ── Direction mapping ────────────────────────────────────────────────────
// Every input funnels through here, so taps, swipes, the wheel and the
// side arrows can never disagree about which way is forward. Two knobs:
// `invert` swaps the two ends of the mapping, `vertical` only chooses
// which axis swipes and scrolls are read along.

/** +1 when the right-hand / bottom end of an axis means forward. */
function forwardSign() { return state.prefs.invert ? -1 : 1; }

/** Reading direction for a click on the left (-1) or right (+1) side. */
function sideDir(side) { return side * forwardSign(); }

/** The component of a gesture along the axis the reader scrolls on. */
function alongAxis(dx, dy) { return state.prefs.vertical ? dy : dx; }

/** …and the one across it, which decides whether the gesture counts. */
function acrossAxis(dx, dy) { return state.prefs.vertical ? dx : dy; }

/** One step of a scroll or swipe: pages normally, panels when the reader
 *  has asked for panel scrolling and is actually looking at a panel. */
function gestureStep(dir) {
  if (state.prefs.panelScroll && !pageTurnMode()) {
    (dir > 0 ? nextPanel : prevPanel)();
    return;
  }
  (dir > 0 ? nextPage : prevPage)();
}

/** A click on the side arrows / page-turn edges. */
function sideTurn(side) {
  (sideDir(side) > 0 ? nextPage : prevPage)();
}

// ── Wheel / trackpad ─────────────────────────────────────────────────────
// A trackpad flick fires wheel events for a second after the fingers
// lift, so raw events can't drive steps one-for-one. Deltas accumulate
// until they add up to a step, and after one lands the next needs either
// a pause (a fresh flick) or a long sustained push (someone holding a
// mouse wheel down) — otherwise the momentum tail runs off with half the
// chapter.
const WHEEL_STEP_DELTA = 90;
const WHEEL_GAP_MS = 220;
const WHEEL_REPEAT_MS = 600;
let wheelAcc = 0;
let wheelAt = 0;
let wheelStepAt = 0;

/** Wheel deltas come in pixels, lines or pages depending on the device. */
function wheelPixels(delta, mode, extent) {
  if (mode === 1) return delta * 16;
  if (mode === 2) return delta * extent;
  return delta;
}

function onWheel(e) {
  if (!state.manifest) return;
  const extent = axisExtent();
  const along = wheelPixels(alongAxis(e.deltaX, e.deltaY), e.deltaMode, extent);
  const across = wheelPixels(acrossAxis(e.deltaX, e.deltaY), e.deltaMode, extent);
  if (Math.abs(along) <= Math.abs(across)) return;
  // Ours now — in particular, no browser history swipe on a sideways
  // trackpad scroll.
  e.preventDefault();
  const now = Date.now();
  const fresh = now - wheelAt > WHEEL_GAP_MS;
  wheelAt = now;
  if (fresh) wheelAcc = 0;
  else if (now - wheelStepAt < WHEEL_REPEAT_MS) return;
  wheelAcc += along;
  if (Math.abs(wheelAcc) < WHEEL_STEP_DELTA) return;
  // Scrolling down (or right) walks forward, the way a scrollbar does —
  // the opposite raw sign from a drag, which moves the page itself.
  const dir = wheelAcc > 0 ? forwardSign() : -forwardSign();
  wheelAcc = 0;
  wheelStepAt = now;
  gestureStep(dir);
}

// ── Touch navigation ─────────────────────────────────────────────────────
// Two gestures share the touch handlers:
//
//   * Page-turn mode (full page, filler, pending): a drag along the
//     scroll axis moves the whole page with the finger, shorts-style —
//     the neighbouring page rides in alongside as a ghost preview, and
//     releasing either commits the turn or glides everything back.
//   * Panel mode: the view is a zoomed crop, so dragging it around would
//     fight the zoom. A quick flick steps instead — a page, or a panel
//     when "scrolling moves panels" is on — and taps keep their click
//     behaviour.
//
// Which axis both gestures run along, and which end of it means forward,
// come from the control preferences.
const SWIPE_MIN_PX = 48;    // below this it's a sloppy tap, not a swipe
const SWIPE_MAX_MS = 600;   // slower than this is a hesitation, not a flick
// A gesture must be this much longer along the scroll axis than across it
// to count — a diagonal smear shouldn't move anything.
const SWIPE_AXIS_RATIO = 1.5;
const DRAG_AXIS_RATIO = 1.2;
// Panel view on touch: the back third steps back, the rest advances —
// wide enough that "tap that side to go back" is true wherever on it you
// tap. Measured from the back edge, whichever side the prefs put it on.
const TAP_BACK_EDGE = 1 / 3;
const DRAG_START_PX = 8;           // along-axis intent before tracking starts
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
  const along = alongAxis(dx, dy);
  const across = acrossAxis(dx, dy);
  if (!gesture.drag) {
    if (!pageTurnMode() || reducedMotion()) return;
    if (
      Math.abs(along) < DRAG_START_PX ||
      Math.abs(along) < Math.abs(across) * DRAG_AXIS_RATIO
    ) {
      return;
    }
    gesture.drag = startDrag();
  }
  // The drag owns this touch — no browser overscroll/refresh gestures.
  e.preventDefault();
  moveDrag(gesture.drag, along);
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
  const along = alongAxis(dx, dy);
  const across = acrossAxis(dx, dy);
  const dt = Date.now() - g.t;
  if (g.drag) {
    swipedAt = Date.now();
    const pulled = g.drag.delta;
    const commit =
      Math.abs(pulled) > g.drag.extent * DRAG_COMMIT_FRACTION ||
      (Math.abs(pulled) > DRAG_FLICK_PX && dt < DRAG_FLICK_MS);
    settleDrag(g.drag, commit);
    return;
  }
  // No drag started (panel mode, off-axis noise, reduced motion): the
  // quick-flick step.
  if (dt > SWIPE_MAX_MS) return;
  if (
    Math.abs(along) < SWIPE_MIN_PX ||
    Math.abs(along) < Math.abs(across) * SWIPE_AXIS_RATIO
  ) {
    return;
  }
  swipedAt = Date.now();
  // Dragging the page towards the negative end of the axis pulls the next
  // one into view, so that's forward — until `invert` says otherwise.
  gestureStep(along < 0 ? forwardSign() : -forwardSign());
}

function startDrag() {
  cleanupSlide();
  const extent = axisExtent();
  const pages = state.manifest.pages;
  const inRange = (i) => (i >= 0 && i < pages.length ? i : -1);
  // The two ends of the axis, named after the direction you drag to reach
  // them rather than after the pages they hold: which page is which is
  // exactly what "forward is on the left" swaps. A ghost parked at +extent
  // rides in as you drag negative, so it's the negative end's page.
  const negIdx = inRange(state.pageIdx + forwardSign());
  const posIdx = inRange(state.pageIdx - forwardSign());
  return {
    extent,
    delta: 0,
    negIdx,
    posIdx,
    negGhost: negIdx >= 0 ? makeGhost(negIdx, extent) : null,
    posGhost: posIdx >= 0 ? makeGhost(posIdx, -extent) : null,
  };
}

function moveDrag(drag, delta) {
  if ((delta > 0 && drag.posIdx < 0) || (delta < 0 && drag.negIdx < 0)) {
    delta *= DRAG_RUBBER_BAND;
  }
  drag.delta = delta;
  setOffset(els.flip, delta);
  if (drag.posGhost) setOffset(drag.posGhost, delta - drag.extent);
  if (drag.negGhost) setOffset(drag.negGhost, delta + drag.extent);
}

/** Finish a drag: slide on to the neighbouring page, or glide back. */
function settleDrag(drag, commit) {
  const dir = drag.delta < 0 ? 1 : -1; // which end of the axis we're headed for
  const ghostIn = dir > 0 ? drag.negGhost : drag.posGhost;
  const ghostOut = dir > 0 ? drag.posGhost : drag.negGhost;
  const target = dir > 0 ? drag.negIdx : drag.posIdx;
  if (ghostOut) ghostOut.remove();
  if (commit && ghostIn && target >= 0) {
    // The ghost was stamped when the drag began; its art may still not have
    // arrived. Land the turn now rather than slide onto an empty screen.
    if (!pageImageReady(state.manifest.pages[target])) {
      cleanupSlide();
      applyPage(target);
      return;
    }
    const swap = () => applyPage(target);
    pendingTurnSwap = swap;
    slideAnim(ghostIn, drag.delta + dir * drag.extent, 0);
    slideAnim(els.flip, drag.delta, -dir * drag.extent, () => {
      if (pendingTurnSwap !== swap) return; // landed early by a newer turn
      pendingTurnSwap = null;
      swap();
    });
    return;
  }
  slideAnim(els.flip, drag.delta, 0, () => {
    for (const a of els.flip.getAnimations()) a.cancel();
    els.flip.style.transform = "";
  });
  if (ghostIn) {
    slideAnim(ghostIn, drag.delta + dir * drag.extent, dir * drag.extent, () =>
      ghostIn.remove()
    );
  }
}

/** Viewport clicks turn the page in full-page mode — forward edge on, back
 *  edge back — and step the reveal sequence otherwise. On touch devices
 *  the panel view also gives the back edge to back(), because there is no
 *  ← key to retreat with. */
function onViewportClick(e) {
  // Browsers don't promise a big swipe won't also deliver a click; a
  // page turn that instantly advances a bubble on the new page is jarring.
  if (Date.now() - swipedAt < 500) return;
  const rect = els.viewport.getBoundingClientRect();
  if (rect.width <= 0) return;
  // Fraction across the viewport, mirrored when the controls are
  // inverted: every edge below is then measured from the "back" side,
  // whichever side of the glass that is.
  let x = (e.clientX - rect.left) / rect.width;
  if (state.prefs.invert) x = 1 - x;
  if (!pageTurnMode()) {
    if (touchUI.matches && x <= TAP_BACK_EDGE) back();
    else advance();
    return;
  }
  if (x >= PAGE_TURN_EDGE_FORWARD) nextPage();
  else if (x <= PAGE_TURN_EDGE_BACK) prevPage();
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

/** Step back into the previous page, landing on its last panel with the
 *  bubbles you'd already read still showing. */
function enterPrevPage() {
  state.pageIdx -= 1;
  const prev = currentPage();
  if (isSequenceless(prev)) {
    state.panelIdx = 0;
    state.textIdx = -1;
  } else {
    state.panelIdx = prev.panels.length - 1;
    state.textIdx = prevRevealableTextIdx(panelTexts().length - 1);
  }
  state.bridgeTo = -1;
  state.shownBridges = new Set();
  render();
}

function back() {
  if (state.fullPage) { prevPage(); return; }
  if (isSequenceless(currentPage())) {
    if (state.pageIdx > 0) enterPrevPage();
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
  if (state.pageIdx > 0) enterPrevPage();
}

// ── Panel stepping ───────────────────────────────────────────────────────
// What a scroll does in panel view when "scrolling moves panels" is on.
// Distinct from advance()/back(), which walk the bubbles *inside* a panel:
// these jump whole panels and cross into the neighbouring page at either
// end, so a scroll skims the artwork while clicks read the dialogue.

function nextPanel() {
  landPendingTurn();
  state.bridgeTo = -1;
  if (state.panelIdx < currentPage().panels.length - 1) {
    state.panelIdx += 1;
    state.textIdx = -1;
    render();
    return;
  }
  nextPage();
}

function prevPanel() {
  landPendingTurn();
  state.bridgeTo = -1;
  if (state.panelIdx > 0) {
    state.panelIdx -= 1;
    // Coming back to a panel you've already walked through: show it the
    // way you left it, as back() does.
    state.textIdx = prevRevealableTextIdx(panelTexts().length - 1);
    render();
    return;
  }
  if (state.pageIdx > 0) enterPrevPage();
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

/** How far a page has to travel to leave the screen, along whichever axis
 *  the reader scrolls on. */
function axisExtent() {
  return state.prefs.vertical
    ? els.viewport.clientHeight
    : els.viewport.clientWidth;
}

function offsetTransform(v) {
  return state.prefs.vertical ? `translateY(${v}px)` : `translateX(${v}px)`;
}

function setOffset(el, v) { el.style.transform = offsetTransform(v); }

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

function slideAnim(el, from, to, done) {
  const a = el.animate(
    [{ transform: offsetTransform(from) }, { transform: offsetTransform(to) }],
    { duration: SLIDE_MS, easing: SLIDE_EASING, fill: "forwards" }
  );
  if (done) a.onfinish = done;
  return a;
}

/** Drop any in-flight slide: transforms reset, ghosts gone. */
function cleanupSlide() {
  for (const a of els.flip.getAnimations()) a.cancel();
  els.flip.style.transform = "";
  els.viewport.querySelectorAll(".page-ghost").forEach((n) => n.remove());
}

/**
 * A stand-in for a neighbouring page while it slides: just the page
 * image, laid out exactly as updateTransform would fit the full page,
 * parked `offset` px along the scroll axis. Overlays and covers appear
 * when the real render lands at the end of the slide.
 */
function makeGhost(idx, offset) {
  const page = state.manifest.pages[idx];
  const wrap = document.createElement("div");
  wrap.className = "page-ghost";
  if (isPendingPage(page)) wrap.classList.add("is-pending");
  setOffset(wrap, offset);
  const margin = 24;
  const availW = els.viewport.clientWidth - margin * 2;
  const availH = els.viewport.clientHeight - margin * 2;
  const scale = Math.min(availW / page.width, availH / page.height);
  const w = page.width * scale;
  const h = page.height * scale;
  const img = document.createElement("img");
  img.src = pageSrc(page);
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
  if (reducedMotion() || !pageImageReady(state.manifest.pages[target])) {
    swap();
    return;
  }
  cleanupSlide();
  // The next page arrives from whichever end of the axis a swipe would
  // have pulled it in from, so a tapped turn looks like a dragged one.
  const from = dir * forwardSign() * axisExtent();
  const ghost = makeGhost(target, from);
  pendingTurnSwap = swap;
  slideAnim(ghost, from, 0);
  slideAnim(els.flip, 0, -from, () => {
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

// Which way each arrow points, before the controls have their say.
const ARROW_DIR = {
  ArrowRight: 1,
  ArrowDown: 1,
  ArrowLeft: -1,
  ArrowUp: -1,
};

function onKey(e) {
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
  if (e.key === "Escape") { toggleSettings(false); return; }
  // An arrow key is a direction, so "forward is on the left" turns it
  // round exactly as it turns a click round: whichever key points the way
  // you read is the one that moves you on. Space has no direction and
  // always advances.
  const arrow = ARROW_DIR[e.key];
  if (arrow !== undefined) {
    e.preventDefault();
    const dir = arrow * forwardSign();
    if (e.shiftKey) (dir > 0 ? nextPage : prevPage)();
    else (dir > 0 ? advance : back)();
    return;
  }
  switch (e.key) {
    case " ":
      e.preventDefault(); advance(); break;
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
