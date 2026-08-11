// Smart Vanga Reader — vanilla JS, single module, no build step.

const state = {
  manifest: null,
  pageIdx: 0,
  panelIdx: 0,
  textIdx: -1,       // -1 means "entered panel, no bubbles revealed yet"
  fullPage: false,
  bridgeTo: -1,      // when >= 0, we're paused on a bridge bubble; value is
                     // the sibling panel index we'll advance into next.
  shownBridges: new Set(), // page-scoped: bridges the user has already
                           // seen (revealed in a bridge view). Bridge
                           // bubbles stay revealed once consumed.
  debugBoxes: false,       // when true, overlay all raw detections
                           // colour-coded by class. Toggle with "D".
};

const els = {
  canvas: document.getElementById("page-canvas"),
  image: document.getElementById("page-image"),
  viewport: document.getElementById("viewport"),
  progress: document.getElementById("progress"),
  error: document.getElementById("error"),
  hudPrev: document.getElementById("hud-prev"),
  hudNext: document.getElementById("hud-next"),
  pageNavPrev: document.getElementById("page-nav-prev"),
  pageNavNext: document.getElementById("page-nav-next"),
};

// Progress persistence — keyed by manifest URL so it works whether the
// reader is embedded (React app) or standalone (svr-reader serve).
// localStorage is same-origin, so the parent window sees updates via
// the "storage" event and can display "page X/Y" in the recent list.
let progressStorageKey = null;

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
      const nTexts = currentPanel().texts.length;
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

async function boot() {
  const qs = new URLSearchParams(location.search);
  const url = qs.get("manifest") || "./manifest.json";
  if (qs.get("debug") === "1") state.debugBoxes = true;
  progressStorageKey = `svr:reader-progress:${url}`;
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    state.manifest = await res.json();
    if (!state.manifest.pages?.length) throw new Error("manifest has no pages");
    loadProgress();
    render();
    saveProgress();
    window.addEventListener("resize", updateTransform);
    document.addEventListener("keydown", onKey);
    els.viewport.addEventListener("click", advance);
    const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
    els.hudPrev.addEventListener("click", stop(prevPage));
    els.hudNext.addEventListener("click", stop(nextPage));
    els.pageNavPrev.addEventListener("click", stop(prevPage));
    els.pageNavNext.addEventListener("click", stop(nextPage));
  } catch (err) {
    els.error.hidden = false;
    els.error.textContent = `Failed to load manifest from ${url}\n\n${err.message}`;
  }
}

function currentPage() { return state.manifest.pages[state.pageIdx]; }
function currentPanel() { return currentPage().panels[state.panelIdx]; }
function isSkipPage(page) { return page.skip === true || page.panels.length === 0; }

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

function render() {
  const page = currentPage();
  const src = `${state.manifest.pages_base}/${page.image}`;
  if (els.image.getAttribute("src") !== src) {
    els.image.setAttribute("src", src);
    els.image.onload = () => updateTransform();
  }
  els.canvas.style.width = page.width + "px";
  els.canvas.style.height = page.height + "px";
  renderBubbles();
  renderDebugBoxes();
  updateTransform();
  updateHUD();
}

function renderDebugBoxes() {
  els.canvas.querySelectorAll(".debug-box").forEach(n => n.remove());
  if (!state.debugBoxes) return;
  const page = currentPage();
  const boxes = page.boxes || [];
  for (const b of boxes) {
    const el = document.createElement("div");
    el.className = `debug-box debug-cls-${b.cls}`;
    const [x1, y1, x2, y2] = b.xyxy;
    Object.assign(el.style, {
      left: x1 + "px",
      top: y1 + "px",
      width: (x2 - x1) + "px",
      height: (y2 - y1) + "px",
    });
    const label = document.createElement("span");
    label.className = "debug-label";
    label.textContent = b.score < 1 ? `${b.cls} ${b.score.toFixed(2)}` : b.cls;
    el.appendChild(label);
    els.canvas.appendChild(el);
  }
}

function toggleDebug() {
  state.debugBoxes = !state.debugBoxes;
  // Re-render everything — clip-path, bubble visibility, and the debug
  // overlay all depend on this flag.
  render();
}

function renderBubbles() {
  els.canvas.querySelectorAll(".bubble").forEach(n => n.remove());
  // Hide the reveal-overlay covers in debug mode — they'd occlude the
  // colour-coded raw detections we're actually here to look at.
  if (state.fullPage || state.debugBoxes || isSkipPage(currentPage())) return;
  const page = currentPage();
  const panel = currentPanel();
  // Own bubbles: non-bridge revealed via textIdx; bridge bubbles only
  // revealed when the bridge itself has been (or is being) shown.
  panel.texts.forEach((t, i) => {
    const revealed = isBridge(t)
      ? isBridgeRevealed(state.panelIdx, t)
      : i <= state.textIdx;
    els.canvas.appendChild(makeBubble(t, revealed));
  });
  // "Intruder" bubbles: primary in a later panel but bleeding into this
  // one. Cover them until the bridge view reveals them.
  page.panels.forEach((p, idx) => {
    if (idx <= state.panelIdx) return;
    p.texts.forEach(t => {
      if (t.bridge_to !== state.panelIdx) return;
      els.canvas.appendChild(makeBubble(t, isBridgeRevealed(idx, t)));
    });
  });
}

function makeBubble(t, revealed) {
  const b = document.createElement("div");
  b.className = `bubble ${t.cls}`;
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

function findBridgeBubble(fromIdx, toIdx) {
  // A bridge across the fromIdx <-> toIdx border may be stored on either
  // panel, depending on which one contains most of the bubble's area.
  const panels = currentPage().panels;
  return (
    panels[fromIdx].texts.find(t => t.bridge_to === toIdx) ||
    panels[toIdx].texts.find(t => t.bridge_to === fromIdx) ||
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
  const showFullPage = state.fullPage || state.debugBoxes || isSkipPage(page);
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
  const debugSuffix = state.debugBoxes ? `  ·  debug (${(page.boxes || []).length})` : "";
  if (isSkipPage(page)) {
    els.progress.textContent = `page ${p}/${P}  ·  filler${debugSuffix}`;
  } else {
    const panel = state.panelIdx + 1;
    const nPanels = page.panels.length;
    const nTexts = currentPanel().texts.length;
    const shown = state.textIdx + 1;
    els.progress.textContent =
      `page ${p}/${P}  ·  panel ${panel}/${nPanels}` +
      (nTexts ? `  ·  bubble ${shown}/${nTexts}` : "  ·  (no text)") +
      (state.fullPage ? "  ·  full page" : "") +
      (state.bridgeTo >= 0 ? `  ·  bridge → panel ${state.bridgeTo + 1}` : "") +
      debugSuffix;
  }
  els.hudPrev.disabled = state.pageIdx === 0;
  els.hudNext.disabled = state.pageIdx === P - 1;
  const showSideNav = state.fullPage || isSkipPage(page);
  els.pageNavPrev.dataset.visible = showSideNav ? "true" : "false";
  els.pageNavNext.dataset.visible = showSideNav ? "true" : "false";
  els.pageNavPrev.disabled = state.pageIdx === 0;
  els.pageNavNext.disabled = state.pageIdx === P - 1;
  // updateHUD() is called on every state mutation (via render() or
  // directly), so hooking persistence here covers every path.
  saveProgress();
}

function nextRevealableTextIdx(from) {
  // Skip over bridge bubbles when advancing — they belong to the bridge
  // view, not the inline reading sequence.
  const texts = currentPanel().texts;
  let i = from;
  while (i < texts.length && isBridge(texts[i])) i += 1;
  return i;
}

function prevRevealableTextIdx(from) {
  const texts = currentPanel().texts;
  let i = from;
  while (i >= 0 && isBridge(texts[i])) i -= 1;
  return i;
}

function advance() {
  if (state.fullPage) return;
  if (isSkipPage(currentPage())) {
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
  const panel = currentPanel();
  const nextText = nextRevealableTextIdx(state.textIdx + 1);
  if (nextText < panel.texts.length) {
    state.textIdx = nextText;
    renderBubbles();
    updateHUD();
    return;
  }
  // All non-bridge bubbles in this panel revealed. If a bridge connects
  // us to the next panel (in either direction), pause on the bridge view
  // so the user can read the straddling balloon.
  if (state.bridgeTo < 0) {
    const nextIdx = state.panelIdx + 1;
    if (
      nextIdx < currentPage().panels.length &&
      findBridgeBubble(state.panelIdx, nextIdx)
    ) {
      state.bridgeTo = nextIdx;
      state.shownBridges.add(bridgeKey(state.panelIdx, nextIdx));
      renderBubbles();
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
  if (state.fullPage) return;
  if (isSkipPage(currentPage())) {
    if (state.pageIdx > 0) {
      state.pageIdx -= 1;
      const prev = currentPage();
      state.panelIdx = Math.max(0, prev.panels.length - 1);
      state.textIdx = isSkipPage(prev)
        ? -1
        : prevRevealableTextIdx(currentPanel().texts.length - 1);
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
    renderBubbles();
    updateTransform();
    updateHUD();
    return;
  }
  if (state.textIdx >= 0) {
    // Step back one non-bridge bubble so "back" mirrors "advance".
    state.textIdx = prevRevealableTextIdx(state.textIdx - 1);
    renderBubbles();
    updateHUD();
    return;
  }
  if (state.panelIdx > 0) {
    state.panelIdx -= 1;
    state.textIdx = currentPanel().texts.length - 1;
    // Land after any trailing bridge bubbles.
    state.textIdx = prevRevealableTextIdx(state.textIdx);
    render();
    return;
  }
  if (state.pageIdx > 0) {
    state.pageIdx -= 1;
    const prev = currentPage();
    if (isSkipPage(prev)) {
      state.panelIdx = 0;
      state.textIdx = -1;
    } else {
      state.panelIdx = prev.panels.length - 1;
      state.textIdx = prevRevealableTextIdx(currentPanel().texts.length - 1);
    }
    state.shownBridges = new Set();
    render();
  }
}

function nextPage() {
  if (state.pageIdx >= state.manifest.pages.length - 1) return;
  state.pageIdx += 1;
  state.panelIdx = 0;
  state.textIdx = -1;
  state.bridgeTo = -1;
  state.shownBridges = new Set();
  render();
}

function prevPage() {
  if (state.pageIdx <= 0) return;
  state.pageIdx -= 1;
  state.panelIdx = 0;
  state.textIdx = -1;
  state.bridgeTo = -1;
  state.shownBridges = new Set();
  render();
}

function toggleFullPage() {
  state.fullPage = !state.fullPage;
  state.bridgeTo = -1;
  renderBubbles();
  updateTransform();
  updateHUD();
}

function restartPanel() {
  state.textIdx = -1;
  state.bridgeTo = -1;
  renderBubbles();
  updateTransform();
  updateHUD();
}

function onKey(e) {
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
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
      toggleDebug(); break;
  }
}

boot();
