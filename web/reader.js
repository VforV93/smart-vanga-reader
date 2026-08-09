// Smart Vanga Reader — vanilla JS, single module, no build step.

const state = {
  manifest: null,
  pageIdx: 0,
  panelIdx: 0,
  textIdx: -1,       // -1 means "entered panel, no bubbles revealed yet"
  fullPage: false,
};

const els = {
  canvas: document.getElementById("page-canvas"),
  image: document.getElementById("page-image"),
  viewport: document.getElementById("viewport"),
  progress: document.getElementById("progress"),
  error: document.getElementById("error"),
};

async function boot() {
  const url = new URLSearchParams(location.search).get("manifest") || "./manifest.json";
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    state.manifest = await res.json();
    if (!state.manifest.pages?.length) throw new Error("manifest has no pages");
    render();
    window.addEventListener("resize", updateTransform);
    document.addEventListener("keydown", onKey);
    els.viewport.addEventListener("click", advance);
  } catch (err) {
    els.error.hidden = false;
    els.error.textContent = `Failed to load manifest from ${url}\n\n${err.message}`;
  }
}

function currentPage() { return state.manifest.pages[state.pageIdx]; }
function currentPanel() { return currentPage().panels[state.panelIdx]; }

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
  updateTransform();
  updateHUD();
}

function renderBubbles() {
  els.canvas.querySelectorAll(".bubble").forEach(n => n.remove());
  if (state.fullPage) return;
  const panel = currentPanel();
  panel.texts.forEach((t, i) => {
    const b = document.createElement("div");
    b.className = `bubble ${t.cls}`;
    if (i <= state.textIdx) b.classList.add("revealed");
    const [x1, y1, x2, y2] = t.xyxy;
    Object.assign(b.style, {
      left: x1 + "px",
      top: y1 + "px",
      width: (x2 - x1) + "px",
      height: (y2 - y1) + "px",
    });
    els.canvas.appendChild(b);
  });
}

function updateTransform() {
  const page = currentPage();
  const [vx1, vy1, vx2, vy2] = state.fullPage
    ? [0, 0, page.width, page.height]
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
  if (state.fullPage) {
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
  const panel = state.panelIdx + 1;
  const nPanels = currentPage().panels.length;
  const nTexts = currentPanel().texts.length;
  const shown = state.textIdx + 1;
  els.progress.textContent =
    `page ${p}/${P}  ·  panel ${panel}/${nPanels}` +
    (nTexts ? `  ·  bubble ${shown}/${nTexts}` : "  ·  (no text)") +
    (state.fullPage ? "  ·  full page" : "");
}

function advance() {
  if (state.fullPage) return;
  const panel = currentPanel();
  if (state.textIdx < panel.texts.length - 1) {
    state.textIdx += 1;
    renderBubbles();
    updateHUD();
    return;
  }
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
    render();
  }
}

function back() {
  if (state.fullPage) return;
  if (state.textIdx >= 0) {
    state.textIdx -= 1;
    renderBubbles();
    updateHUD();
    return;
  }
  if (state.panelIdx > 0) {
    state.panelIdx -= 1;
    state.textIdx = currentPanel().texts.length - 1;
    render();
    return;
  }
  if (state.pageIdx > 0) {
    state.pageIdx -= 1;
    state.panelIdx = currentPage().panels.length - 1;
    state.textIdx = currentPanel().texts.length - 1;
    render();
  }
}

function toggleFullPage() {
  state.fullPage = !state.fullPage;
  renderBubbles();
  updateTransform();
  updateHUD();
}

function restartPanel() {
  state.textIdx = -1;
  renderBubbles();
  updateHUD();
}

function onKey(e) {
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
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
  }
}

boot();
