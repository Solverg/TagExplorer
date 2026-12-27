import { icon } from "./icons.js";

const root = document.documentElement;
const $ = id => document.getElementById(id);
const workspace = document.querySelector(".workspace");
const panels = [...document.querySelectorAll("header, .workspace > .gk-glass")];
const reduce = matchMedia("(prefers-reduced-transparency: reduce), (forced-colors: active), (prefers-contrast: more)");
const narrow = matchMedia("(max-width: 829px)");
let frame, scheduled = false, lastLayout;

export function fitSidebar() {
  const compact = (narrow.matches && !$("preview").hidden) || localStorage.getItem("sidebar") === "compact";
  workspace.classList.toggle("compact", compact);
  $("toggleSidebar").setAttribute("aria-expanded", !compact);
}

narrow.addEventListener("change", fitSidebar);
$("toggleSidebar").onclick = () => {
  const compact = !workspace.classList.contains("compact");
  localStorage.setItem("sidebar", compact ? "compact" : "full");
  if (!compact && narrow.matches && !$("preview").hidden) $("closePreview").click();
  fitSidebar();
};

function caption(maximized) {
  root.toggleAttribute("data-maximized", maximized);
  const button = $("maximize");
  button.dataset.en = maximized ? "Restore" : "Maximize";
  button.dataset.ru = maximized ? "Восстановить" : "Развернуть";
  button.title = button.dataset[root.lang];
  button.setAttribute("aria-label", button.title);
  button.replaceChildren(icon(maximized ? "restore" : "maximize"));
}

// The WebView is the source of truth for panel sizes, including zoom and DPI.
// Keep the HWND rectangular while a menu or modal can span multiple panels.
function physicalRect(element) {
  const {left, top, right, bottom} = element.getBoundingClientRect();
  const radius = parseFloat(getComputedStyle(element).borderTopLeftRadius);
  return [left, top, right, bottom, radius].map(n => Math.round(n * devicePixelRatio));
}

async function syncPanels() {
  scheduled = false;
  const floating = root.hasAttribute("data-floating");
  const overlay = $("dialog").open || $("sequence").open || !$("menu").hidden || !$("ring").hidden || !$("notice").hidden;
  const layout = {
    panels: panels.filter(p => !p.hidden).map(physicalRect),
    maximize: overlay ? null : physicalRect($("maximize")),
    blur: floating && root.dataset.gkQuality !== "low" && !reduce.matches,
    through: floating && !overlay && localStorage.getItem("clickThrough") === "on",
  };
  const key = JSON.stringify(layout);
  if (key === lastLayout || !innerWidth || !innerHeight) return;
  lastLayout = key;
  try {
    const active = await window.__TAURI__.core.invoke("sync_panels", {layout});
    if (key === lastLayout) root.toggleAttribute("data-blur", active);
  } catch (reason) {
    if (key !== lastLayout) return;
    lastLayout = undefined;
    root.removeAttribute("data-blur");
    console.warn("Window effects unavailable", reason);
  }
}

function schedule() {
  if (!frame || scheduled) return;
  scheduled = true;
  requestAnimationFrame(syncPanels);
}

// A monitor change can keep the same CSS viewport.
function watchScale() {
  let scale, resolution;
  function check() {
    if (scale === devicePixelRatio) return;
    resolution?.removeEventListener("change", check);
    scale = devicePixelRatio;
    resolution = matchMedia(`(resolution: ${scale}dppx)`);
    resolution.addEventListener("change", check);
    schedule();
  }
  check();
  // Chromium can update devicePixelRatio without firing either resize or
  // a media query change. This fallback reads no layout while the ratio is stable.
  setInterval(check, 250);
}

export function refreshFrame() {
  root.toggleAttribute("data-floating", !!frame && localStorage.getItem("background") !== "lake");
  schedule();
}

export function initFrame() {
  if (frame) return;
  fitSidebar();
  // Keep F5 able to attach the frame if Tauri missed the startup timeout.
  frame = window.__TAURI__?.window?.getCurrentWindow?.();
  refreshFrame();
  if (!frame) return;
  $("caption").hidden = false;
  $("minimize").onclick = () => frame.minimize();
  $("maximize").onclick = () => frame.toggleMaximize();
  // close() still runs the native pending-write and pending-tag guards.
  $("closeWindow").onclick = () => frame.close();
  const resized = async () => {
    const maximized = await frame.isMaximized();
    if (maximized !== root.hasAttribute("data-maximized")) caption(maximized);
    schedule();
  };
  window.addEventListener("resize", resized);
  resized();
  watchScale();
  reduce.addEventListener("change", schedule);
  const resize = new ResizeObserver(schedule);
  [...panels, $("maximize")].forEach(p => resize.observe(p));
  const overlay = new MutationObserver(schedule);
  for (const id of ["dialog","sequence","menu","ring","notice"])
    overlay.observe($(id), {attributeFilter:["hidden","open"]});
}
