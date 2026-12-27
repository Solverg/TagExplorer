import { createGlassModal, setAppearance } from "./vendor/glasskit/index.js";
import { icon } from "./icons.js";
import { fitSidebar, initFrame, refreshFrame } from "./frame.js";
import { Palette, DraftIndex, tagMatches, tagStates, suggestions } from "./sorter.js";
import { reviewList } from "./review.js";
import { inspectionDialog, confirmRepairs } from "./recovery.js";
import { migrationDialog } from "./migration.js";
import { modeName, modeDescription, switchHint, draftHint, moveWarning, backupHint, restoreSelection, storageDialog } from "./storage.js";
import { createSequence } from "./sequence.js";

const $ = id => document.getElementById(id);
const invoke = (cmd, args) => window.__TAURI__.core.invoke(cmd, args);
const request = (action, args = {}) => invoke("request", {request:{action, revision:scan.revision, ...args}});
const t = (en, ru) => prefs.language === "ru" ? ru : en;
const modal = createGlassModal($("dialog"), {dismissOnBackdrop:true});
const menu = $("menu");
const prefs = {theme:"dark", language:"en", front:false, metadata:false};
let scan = {revision:0, rows:[], tags:[], children:[], icons:{}, crumbs:[]};
const palette = new Palette(), drafts = new DraftIndex();
let pending = {tags:[],can_undo:false,can_redo:false}, changes = drafts.visible;
let folders = false, recursive = false, tiles = false, sorter = false, all = false, showFilters = false;
let sort = "name", descending = false, busy = false, anchor, focused, searchId = 0;
// Use the page's start time so a reload cannot reuse an earlier scan's ID.
let scanSerial = Math.trunc(performance.timeOrigin * 1000);
let cancelRequested = false;
let dialogVersion = 0, reviewing = false, writing = false;
let results = [], selection = new Set(), history = [], position = -1;
const include = new Set(), exclude = new Set(), types = new Set(), folded = new Set();
let noticeTimer, warnings = [], mediaId = 0;
const symbols = {heart:"♥", star:"★", circle:"○", diamond:"◆", square:"■", triangle:"▲", plus:"+", check:"✓"};
const typeNames = {
  image:["Images","Изображения"], video:["Video","Видео"], audio:["Audio","Аудио"],
  document:["Documents","Документы"], other:["Other","Другое"], folder:["Folder","Папка"],
};
const places = {
  home:["Home","Главная"], Desktop:["Desktop","Рабочий стол"], Documents:["Documents","Документы"],
  Download:["Downloads","Загрузки"], Pictures:["Pictures","Изображения"], Music:["Music","Музыка"], Movies:["Videos","Видео"],
};

function node(name, cls = "", text = "") {
  const element = document.createElement(name);
  element.className = cls;
  element.textContent = text;
  return element;
}
function button(text, fn, glyph, cls = "") {
  const b = node("button", cls, text);
  if (glyph) b.prepend(icon(glyph));
  b.onclick = fn;
  return b;
}
function primary(text, fn) {
  const b = button(text, fn, null, "gk-button");
  b.dataset.gkVariant = "primary";
  return b;
}
function label(element, text) {
  element.title = text;
  element.setAttribute("aria-label", text);
  return element;
}
function pressed(el, value) { el.setAttribute("aria-pressed", value); }
function segment(id, value) {
  [...$(id).children].forEach((el, i) => pressed(el, Boolean(i) === value));
}
function notice(text) {
  clearTimeout(noticeTimer);
  $("notice").textContent = String(text);
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => $("notice").hidden = true, 6500);
}
function storageNotice(message,metadata) {
  notice(message);
  if (metadata===prefs.metadata) return;
  const text=metadata ? t("Show metadata tags","Показать теги в метаданных") : t("Show name tags","Показать теги в именах");
  $("notice").append(button(text,event=>{
    event.stopPropagation();
    return switchStorage(metadata);
  },null,"link"));
}
function error(reason) {
  const message = String(reason?.message || reason);
  if ($("dialog").open) {
    $("problem")?.remove();
    const problem = node("p","danger",message);
    problem.id = "problem";
    $("body").prepend(problem);
  } else if ($("sequence").open) sequence.feedback(message);
  else notice(message);
}
window.addEventListener("unhandledrejection", event => error(event.reason));
window.addEventListener("error", event => error(event.message));
function showDialog(title, body, actions = [], cls = "") {
  ++dialogVersion;
  menu.hidden = true;
  $("dialog").className = "gk-glass gk-modal " + cls;
  $("dialogTitle").textContent = title;
  $("body").replaceChildren(...body);
  $("actions").replaceChildren(...actions);
  modal.open();
  $("body").querySelector("input:not([type=checkbox])")?.focus();
}
let menuOrigin;
function dismissMenu() {
  const restore=menu.contains(document.activeElement);
  menu.hidden=true;
  if (restore) menuOrigin?.focus({preventScroll:true});
  menuOrigin=null;
}
function popup(x, y, controls, kind, origin=document.activeElement) {
  menuOrigin=origin;
  const container = $("dialog").open ? $("dialog") : $("sequence").open ? $("sequence") : document.body;
  container.append(menu);
  menu.replaceChildren(...controls);
  menu.classList.toggle("icon-menu", kind === "icons");
  menu.style.left = menu.style.top = "0px";
  menu.hidden = false;
  const rect = container.getBoundingClientRect();
  const left = Math.max(4, Math.min(x - rect.left - container.clientLeft, container.clientWidth - menu.offsetWidth - 4));
  const top = Math.max(4, Math.min(y - rect.top - container.clientTop, container.clientHeight - menu.offsetHeight - 4));
  menu.style.left = left + container.scrollLeft + "px";
  menu.style.top = top + container.scrollTop + "px";
  menu.scrollTop = 0;
  controls[0]?.focus({preventScroll:true});
}
menu.onclick = dismissMenu;
document.addEventListener("pointerdown", e => { if (!menu.contains(e.target)) menu.hidden = true; });
$("close").onclick = () => modal.close();
// Once a write has been submitted, block native Esc and backdrop dismissal
// as well as the explicit buttons. The worker cannot interrupt a rename.
$("dialog").addEventListener("cancel", e => { if (writing) e.preventDefault(); });
$("dialog").addEventListener("click", e => { if (writing) e.stopImmediatePropagation(); }, true);
$("dialog").onclose = () => {
  if ($("dialog").open) return; // A new dialog opened before the close event arrived.
  menu.hidden = true;
  document.body.append(menu);
  viewerRows = [];
  viewerRow = undefined;
  $("body").replaceChildren();
  if ($("dialog").matches(".tag-search,.review-dialog")) {
    if (sequence.active()) sequence.restoreFocus();
    else if (document.activeElement===document.body) view.focus({preventScroll:true});
  }
};
$("notice").onclick = () => $("notice").hidden = true;

function appearance() {
  const root = document.documentElement;
  root.lang = prefs.language;
  setAppearance(root, {theme:prefs.theme, quality:prefs.quality || "balanced"});
  for (const el of document.querySelectorAll("[data-ru]")) {
    const prop = el.placeholder ? "placeholder" : el.title ? "title" : "textContent";
    el.dataset.en ??= el[prop];
    el[prop] = t(el.dataset.en, el.dataset.ru);
    if (prop === "title") label(el, el.title);
  }
  $("theme").replaceChildren(icon(prefs.theme === "dark" ? "sun" : "moon"));
  label($("open"), $("open").textContent);
  label($("edit"), $("edit").textContent);
  $("resumeMigration").hidden = !scan.pending_migration;
  const active=modeName(prefs.metadata,t);
  $("storage").querySelector("span").textContent=active;
  label($("storage"),t("Tag storage","Хранение тегов")+" · "+active+" · "+t("Switch mode","Сменить режим")+" (Ctrl+M)");
  const check=$("checkMetadata"), report=scan.metadata_check;
  check.hidden=!prefs.metadata || !report;
  if (!check.hidden) {
    const issues=report.issues+report.unavailable;
    const hint=issues ? t("Check metadata · Needs attention","Проверка метаданных · Требуют внимания")+" "+issues :
      t("Check metadata in this folder","Проверить метаданные в этой папке");
    label(check,hint);
    check.classList.toggle("attention",!!issues);
    check.replaceChildren(icon(issues ? "warning" : "search"),
      issues ? String(issues) : node("span","",t("Check","Проверить")));
  }
  refreshFrame();
  $("search").placeholder = folders ? t("Search folders","Поиск папок") : t("Search files","Поиск файлов");
}
async function save() {
  appearance();
  const result = await request("settings", {theme:prefs.theme, language:prefs.language, front:prefs.front});
  setPending(result);
  if (result.settings_warning) notice(result.settings_warning);
  navigation();
  filters();
  layout();
  status();
}
$("theme").onclick = () => {
  prefs.theme = prefs.theme === "dark" ? "light" : "dark";
  return save();
};
$("settings").onclick = () => {
  const language = node("select","gk-input");
  language.add(new Option("English","en"));
  language.add(new Option("Русский","ru"));
  language.value = prefs.language;
  const quality = node("select","gk-input");
  for (const [key,en,ru] of [["high","High","Высокое"],["balanced","Balanced","Среднее"],["low","Low","Низкое"]])
    quality.add(new Option(t(en,ru),key));
  quality.value = prefs.quality;
  const floating = node("input");
  floating.type = "checkbox";
  floating.checked = localStorage.getItem("background") !== "lake";
  const panels = node("label","line",t("Float panels over the desktop","Парящие панели над рабочим столом"));
  panels.prepend(floating);
  const through = node("input");
  through.type = "checkbox";
  through.checked = localStorage.getItem("clickThrough") === "on";
  const gaps = node("label","line",t("Click through gaps to other windows","Пропускать клики между панелями в другие окна"));
  gaps.prepend(through);
  floating.onchange = () => through.disabled = !floating.checked;
  floating.onchange();
  const storage = node("select","gk-input");
  storage.id = "tagStorage";
  storage.add(new Option(modeName(false,t),"names"));
  storage.add(new Option(modeName(true,t),"metadata"));
  storage.value = prefs.metadata ? "metadata" : "names";
  storage.disabled = !!(busy || writing || reviewing || draftJobs || drafts.files.size);
  const storageLabel = node("label","",t("Tag storage","Хранение тегов"));
  storageLabel.htmlFor = storage.id;
  const help = node("small","storage-help");
  storage.onchange = () => {
    help.textContent = modeDescription(storage.value==="metadata",t)+" "+(drafts.files.size ? draftHint(t) : switchHint(t));
    if (storage.value==="metadata") help.append(moveWarning(node,t));
  };
  storage.onchange();
  const storageGroup = node("div","storage-group");
  storageGroup.append(storageLabel,storage,help);
  const front = node("input");
  front.type = "checkbox";
  front.checked = prefs.front;
  const row = node("label","line",t("Tags at the beginning of the name","Теги в начале имени"));
  row.prepend(front);
  const auto = node("input");
  auto.type = "checkbox";
  auto.checked = localStorage.getItem("autoUpdates") !== "off";
  const onLaunch = node("label","line",t("Check for updates at startup","Проверять обновления при запуске"));
  onLaunch.prepend(auto);
  const version = node("div","line update-version","TagExplorer " + prefs.version);
  version.append(button(t("Check for updates","Проверить обновления"), () => showUpdates(openSettings),"refresh","gk-button"));
  const openSettings = () => showDialog(t("Settings","Настройки"), [
    node("label","",t("Language","Язык")), language, node("label","",t("Glass quality","Качество стекла")), quality,
    panels, gaps, storageGroup, row,
    version, onLaunch,
  ], [primary(t("Save","Сохранить"), async () => {
    const metadata=storage.value==="metadata";
    const changeMode=!storage.disabled && metadata!==prefs.metadata;
    Object.assign(prefs,{language:language.value, front:front.checked, quality:quality.value});
    localStorage.setItem("quality", quality.value);
    localStorage.setItem("background", floating.checked ? "desktop" : "lake");
    localStorage.setItem("clickThrough", through.checked ? "on" : "off");
    localStorage.setItem("autoUpdates", auto.checked ? "on" : "off");
    modal.close();
    await save();
    if (changeMode) await switchStorage(metadata);
  })]);
  openSettings();
};
function switchStorage(metadata) {
  if (metadata===prefs.metadata || busy || writing || reviewing || draftJobs) return;
  if (drafts.files.size) return notice(draftHint(t));
  return navigate(scan.path || prefs.path,{metadata});
}
$("storage").onclick = () => storageDialog({
  metadata:prefs.metadata,front:prefs.front,draftCount:drafts.files.size,filtered:include.size || exclude.size,
  choose:metadata=>{ modal.close(); return switchStorage(metadata); },
  reviewDraft:()=>review("draft"),
},{node,button,showDialog,t});

let checking, available, transfer, checkedForUpdates = false;
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function checkUpdate() {
  if (checking) return checking;
  checkedForUpdates = true;
  available = null;
  $("update").hidden = true;
  checking = (async () => {
    let result = await request("check_update");
    while (result === false) {
      await delay(350);
      result = await request("check_update");
    }
    if (result) {
      available = result;
      $("update").querySelector("span").textContent = result.tag;
      $("update").hidden = false;
    }
    return result;
  })();
  try { return await checking; }
  finally { checking = null; }
}
$("update").onclick = () => showUpdates(null, available);

async function showUpdates(back, release) {
  const status = node("div","update-status");
  status.setAttribute("role","status");
  const visible = () => $("dialog").open && status.isConnected;
  const leave = button(back ? t("Back","Назад") : t("Later","Позже"), back || (() => modal.close()), null, "gk-button");
  const retry = button(t("Try again","Повторить"), () => showUpdates(back), "refresh", "gk-button");
  const summary = node("div","line update-summary");
  summary.append(node("strong","","TagExplorer " + prefs.version));
  showDialog(t("Updates","Обновления"), [summary,status], [leave]);
  status.textContent = t("Checking for updates…","Проверяем обновления…");
  function failure(reason) {
    if (!visible()) return;
    status.replaceChildren(node("p","danger",String(reason?.message || reason)));
    $("actions").replaceChildren(leave,retry);
  }
  try {
    if (transfer) await transfer;
    if (!visible()) return;
    release ??= await checkUpdate();
  } catch (e) { return failure(e); }
  if (!visible()) return;
  if (!release) {
    status.textContent = t("TagExplorer is up to date.","Установлена последняя версия.");
    return;
  }
  const {tag,size,notes} = release;
  summary.firstChild.textContent += " → " + tag.replace(/^v/, "");
  summary.append(node("span","",bytes(size)));
  if (notes) status.before(node("div","update-notes",notes));
  if (!prefs.installed) {
    status.textContent = t("Updates can only be installed in the packaged app.","Установка доступна только в собранном приложении.");
    return;
  }
  if (drafts.files.size) {
    status.textContent = t("Apply or discard pending tags before updating.","Перед обновлением примените или сбросьте изменения тегов.");
    return;
  }
  status.textContent = t("Installation requires your confirmation.","Установка начнётся только после вашего подтверждения.");
  const cancel = button(t("Cancel","Отмена"), () => modal.close(), null, "gk-button");
  $("actions").append(primary(t("Download","Скачать"), () => {
    transfer = download().finally(() => transfer = null);
  }));

  function confirmInstall() {
    status.replaceChildren(node("p","",t("Download verified.","Файл скачан и проверен.")),
      node("p","update-help",t("TagExplorer will close, start the installer and reopen after installation.",
        "TagExplorer закроется, запустит установщик и откроется после установки.")));
    return new Promise(resolve => {
      const dismiss = () => resolve(false);
      $("dialog").addEventListener("close",dismiss,{once:true});
      $("actions").replaceChildren(cancel,primary(t("Install and restart","Установить и перезапустить"), () => {
        $("dialog").removeEventListener("close",dismiss);
        resolve(true);
      }));
    });
  }

  async function download() {
    const bar = node("progress");
    bar.max = 100;
    bar.value = 0;
    label(bar, t("Downloading update","Загрузка обновления"));
    const caption = node("p","",t("Connecting…","Подключение…"));
    status.replaceChildren(caption,bar);
    $("actions").replaceChildren(cancel);
    // Dismissal can race the final progress response. Always require explicit consent.
    try {
      await request("download_update",{tag});
      while (visible()) {
        const {ready, progress} = await request("update_status");
        if (!visible()) break;
        if (ready) {
          if (!await confirmInstall() || !visible()) break;
          $("actions").replaceChildren();
          status.textContent = t("Starting the installer…","Запускаем установщик…");
          await request("install_update",{tag});
          return;
        }
        bar.value = progress;
        caption.textContent = progress >= 99 ? t("Verifying update…","Проверяем обновление…")
          : t("Downloading… ","Загрузка… ") + progress + "%";
        await delay(250);
      }
      await request("cancel_update");
    } catch (e) {
      await request("cancel_update").catch(() => {});
      failure(e);
    }
  }
}

function relocateFolders(moves) {
  if (!moves?.length) return;
  // Only successful, checked folder renames are returned by the worker.
  // Walk path components so a rename of "Art" never rewrites "Artwork".
  const targets = new Map(moves.map(({source,target})=>[source,target]));
  function moved(path) {
    for (let end=path.length; end>0; end=path.lastIndexOf("\\",end-1)) {
      const target=targets.get(path.slice(0,end));
      if (target) return target+path.slice(end);
    }
    return path;
  }
  history=history.map(moved);
  if (scan.path) scan.path=moved(scan.path);
  const pages=palette.pages;
  for (const [path,page] of [...pages]) {
    const target=moved(path);
    if (target!==path) {
      pages.delete(path);
      pages.set(target,page);
    }
  }
}
function navigation() {
  $("back").disabled = position <= 0 || busy;
  $("forward").disabled = position >= history.length-1 || busy;
  $("up").disabled = scan.crumbs.length <= 1 || busy;
  $("refresh").replaceChildren(icon(busy ? "close" : "refresh"));
  label($("refresh"), busy ? t("Cancel scan","Отменить сканирование") : t("Rescan (F5)","Обновить (F5)"));
  $("crumbs").replaceChildren();
  scan.crumbs.slice(-4).forEach(({path,name}, index) => {
    if (index) $("crumbs").append(icon("right"));
    $("crumbs").append(label(button(name, () => navigate(path)),path));
  });
  $("locations").replaceChildren(node("h3","",t("Quick access","Быстрый доступ")));
  const add = (id, key, name, path) => {
    const b = label(button("",() => navigate(path),key,"gk-sidebar-item"),path);
    if (key === "drive") b.dataset.drive = path.slice(0,2);
    b.append(node("span","ellipsis",name));
    if (path === scan.path) b.setAttribute("aria-current","page");
    $(id).append(b);
  };
  add("locations","home",t(...places.home),prefs.path);
  for (const {key,path} of prefs.places.filter(p => p.key !== "drive"))
    add("locations",key,t(...places[key]),path);
  $("locations").append(node("h3","",t("This PC","Этот компьютер")));
  for (const p of prefs.places.filter(p => p.key === "drive"))
    add("locations","drive",p.label.includes(":") ? p.label : p.label+" ("+p.path.slice(0,2)+")",p.path);
  $("folders").hidden = !scan.children.length;
  $("folders").replaceChildren(node("h3","",t("Subfolders","Вложенные папки")));
  let count = 0;
  function more() {
    $("loadMore")?.remove();
    for (const name of scan.children.slice(count,count+80))
      add("folders","folder",name,scan.path.replace(/[\\/]$/,"") + "\\" + name);
    count += 80;
    if (count < scan.children.length) {
      const title = t("Show more","Показать ещё");
      const b = label(button("",more,"more"),title);
      b.append(node("span","ellipsis",title));
      b.id = "loadMore";
      $("folders").append(b);
    }
  }
  more();
}
async function navigate(path, options = {}) {
  if (!path || busy || writing) return;
  const nextFolders = options.folders ?? folders;
  const nextRecursive = options.recursive ?? recursive;
  const metadata = options.metadata ?? prefs.metadata;
  const switched = metadata !== prefs.metadata;
  if ($("notice").querySelector("button")) $("notice").hidden=true;
  busy = true;
  cancelRequested = false;
  menu.hidden = true;
  const scan_id = ++scanSerial;
  // The old index stays live until finish_scan. Let its filters settle even
  // if this scan is cancelled. An accepted scan starts its own search below.
  closeRing();
  navigation();
  $("status").textContent = switched ? t("Switching…","Смена режима…") : t("Scanning…","Сканирование…");
  $("viewport").inert = $("details").inert = $("reveal").inert = true;
  status();
  try {
    // Run queued additions and their undo against the selection's original revision.
    if (draftJobs) await draftQueue;
    let next, target = options.position;
    const step = target === undefined ? 0 : Math.sign(target-position);
    while (!cancelRequested) {
      next = await request("scan", {scan_id, path, metadata, recursive:nextRecursive, folders:nextFolders,
        background:metadata,live:!!options.live,refresh:!!options.refresh,
        pinned:palette.pins,retain:switched || options.live ? [...selection] : []});
      if (!next) return;
      if (!next.unavailable) break;
      const message = t("Folder unavailable: ","Папка недоступна: ")+path;
      if (!step) throw new Error(message);
      notice(message);
      // Skip only missing history entries. Keep them for a later reconnect.
      target += step;
      path = history[target];
      if (!path) return;
    }
    if (!next || next.unavailable) return;
    const accept = !cancelRequested;
    $("refresh").disabled = true;
    await request("finish_scan", {scan_id,accept});
    if (!accept) return;
    const reset = scan.path !== next.path || nextFolders !== folders;
    folders = nextFolders;
    recursive = nextRecursive;
    if (folders) sorter = false;
    if (reset || switched) {
      include.clear(); exclude.clear(); folded.clear();
    }
    if (reset) {
      types.clear();
      $("search").value = "";
    }
    if ((switched || options.live) && !reset) {
      ({selection,anchor,focused}=restoreSelection(next.retained,selection,anchor,focused));
    } else {
      selection.clear();
      anchor = focused = undefined;
    }
    if (target !== undefined) position = target;
    else if (history[position] !== next.path) {
      history.splice(position+1);
      position = history.push(next.path)-1;
    }
    const emptyMode = switched && !reset && scan.tags.length && !next.tags.length;
    scan = next;
    if (switched) {
      prefs.metadata = metadata;
      pending.can_undo = pending.can_redo = false;
      if (emptyMode && next.background) next.emptyHint=true;
      else if (emptyMode && !next.warnings.length)
        storageNotice(t("No tags found in this mode.","В этом режиме тегов не найдено."),!metadata);
      try { localStorage.setItem("tagStorage",metadata ? "metadata" : "names"); }
      catch { notice(t("Could not save the storage preference.","Не удалось запомнить режим хранения.")); }
    }
    drafts.rescan(next.stale_drafts);
    changes=drafts.visible;
    warnings = [...prefs.warnings,...scan.warnings];
    $("warning").hidden = !warnings.length;
    if (warnings.length) notice(warnings.join("\n"));
    $("warning").textContent = "⚠ " + warnings.length;
    label($("warning"),t("Show warnings","Показать предупреждения")+" · "+warnings.length);
    thumbnails.clear();
    results = [];
    appearance();
    filters();
    await search(reset || switched);
    if (switched) scrollToFocus();
    scheduleMetadata(scan, 200);
  } finally {
    busy = false;
    $("refresh").disabled = false;
    $("viewport").inert = $("details").inert = $("reveal").inert = false;
    navigation();
    status();
    if (switched && document.activeElement===document.body) $("storage").focus({preventScroll:true});
    loadTiles();
  }
}
let metadataTimer;
function scheduleMetadata(source, ms) {
  if (source!==scan) return;
  clearTimeout(metadataTimer);
  if (source.background && ms)
    metadataTimer=setTimeout(()=>updateMetadata(source),ms);
}
function pauseMetadata() {
  return document.hidden || busy || writing || reviewing || draftJobs || drag || !menu.hidden ||
    $("dialog").open || sequence.active();
}
async function updateMetadata(source) {
  if (source!==scan || source.stale) return;
  if (pauseMetadata()) return scheduleMetadata(source,700);
  try {
    const part=await request("metadata_step",{revision:source.revision});
    if (source!==scan || source.stale) return;
    if (part.refresh) {
      if (pauseMetadata() || drafts.files.size) return scheduleMetadata(source,1200);
      return await navigate(source.path,{live:true});
    }
    if (part.warnings.length && warnings.length<8) {
      warnings.push(...part.warnings.slice(0,8-warnings.length));
      $("warning").hidden=false;
      $("warning").textContent="⚠ "+warnings.length;
      label($("warning"),t("Show warnings","Показать предупреждения")+" · "+warnings.length);
    }
    if (part.metadata_check && (!source.metadata_check ||
        source.metadata_check.issues!==part.metadata_check.issues ||
        source.metadata_check.unavailable!==part.metadata_check.unavailable)) {
      source.metadata_check=part.metadata_check;
      appearance();
    }
    if (part.updates.length) {
      for (const {id,tags} of part.updates) {
        source.rows[id].tags=tags;
        if (selection.has(id)) source.updateDetails=true;
      }
      Object.assign(source.icons,part.icons);
      source.redraw=true;
    }
    if (part.loaded && !source.loaded) {
      source.loaded=true;
      source.redraw=true;
      appearance();
    }
    if (source.redraw && !pauseMetadata() && (source.loaded || performance.now()-(source.lastPaint||0)>450)) {
      source.redraw=false;
      source.lastPaint=performance.now();
      counted=paletteCache=undefined;
      source.tags=[...new Set(source.rows.flatMap(row=>row.tags))].sort((a,b)=>a.localeCompare(b));
      filters();
      if (include.size || exclude.size) await search(false);
      else {
        layout();
        status();
        if (source.updateDetails) details();
      }
      source.updateDetails=false;
      if (source===scan && source.loaded && source.emptyHint && !source.tags.length && !warnings.length)
        storageNotice(t("No tags found in this mode.","В этом режиме тегов не найдено."),false);
    }
    scheduleMetadata(source,source.redraw && !part.delay ? 500 : part.delay);
  } catch (reason) {
    if (source===scan && !source.stale && !busy) error(reason);
    else if (busy) scheduleMetadata(source,700);
  }
}
$("warning").onclick = () => {
  $("notice").hidden=true;
  showDialog(t("Warnings","Предупреждения"),warnings.map(message=>node("p","",message)),
    [button(t("Close","Закрыть"),()=>modal.close())],"wide scan-warnings");
};
$("open").onclick = async () => navigate(await invoke("pick_folder"));
$("back").onclick = () => navigate(history[position-1],{position:position-1});
$("forward").onclick = () => navigate(history[position+1],{position:position+1});
$("up").onclick = () => navigate(scan.crumbs.at(-2)?.path);
$("refresh").onclick = () => {
  if (!prefs.path) return start();
  if (busy) {
    cancelRequested = true;
    return invoke("cancel_scan",{scanId:scanSerial});
  }
  if (!scan.path) return openHome();
  return navigate(scan.path,{refresh:true});
};
$("recursive").onclick = () => navigate(scan.path,{recursive:!recursive});
$("mode").children[0].onclick = () => folders && navigate(scan.path,{folders:false});
$("mode").children[1].onclick = () => !folders && navigate(scan.path,{folders:true});
function setTiles(value) {
  closeRing();
  tiles = value;
  localStorage.setItem("view", tiles ? "tiles" : "list");
  segment("view",tiles);
  layout();
  scrollToFocus();
}
$("view").children[0].onclick = () => setTiles(false);
$("view").children[1].onclick = () => setTiles(true);
function togglePreview() {
  $("preview").hidden = !$("preview").hidden;
  $("preview").parentElement.classList.toggle("no-preview",$("preview").hidden);
  pressed($("togglePreview"),!$("preview").hidden);
  fitSidebar();
  details();
}
$("togglePreview").onclick = $("closePreview").onclick = togglePreview;
$("logic").onclick = e => {
  if (e.target.tagName !== "BUTTON") return;
  all = e.target === $("logic").lastElementChild;
  filters(); search();
};
$("clear").onclick = () => { include.clear(); exclude.clear(); types.clear(); filters(); search(); };
$("types").onclick = e => popup(e.clientX,e.clientY,Object.keys(typeNames).filter(k=>k!=="folder").map(kind =>
  button(t(...typeNames[kind]), () => {
    if (!types.delete(kind)) types.add(kind);
    filters(); search();
  },types.has(kind) ? "check" : kind)
));
let debounce;
$("search").oninput = () => { clearTimeout(debounce); debounce=setTimeout(search,100); };
for (const el of document.querySelectorAll("[data-sort]")) el.onclick = () => {
  descending = el.dataset.sort === sort && !descending;
  sort = el.dataset.sort;
  search();
};

async function search(reset = true) {
  if (!scan.revision || scan.stale) return;
  const serial = ++searchId;
  const ids = await invoke("search",{query:{
    revision:scan.revision, include:[...include], exclude:[...exclude], types:[...types],
    all, text:$("search").value, sort, descending,
  }});
  if (serial !== searchId) return;
  if (sequence.active()) {
    if ($("dialog").open) modal.close();
    sequence.close();
  }
  results = ids;
  const visible = new Set(ids);
  const kept = new Set([...selection].filter(id => visible.has(id)));
  if (kept.size !== selection.size) {
    menu.hidden = true;
    closeRing();
    if ($("dialog").open && $("dialog").matches(".tag-editor,.tag-search,.rename")) {
      modal.close();
      notice(t("Selection changed. Check the selection and try again.","Выделение изменилось. Проверьте выбор и повторите попытку."));
    }
  }
  selection = kept;
  if (!visible.has(focused)) focused = undefined;
  if (!visible.has(anchor)) anchor = undefined;
  for (const el of document.querySelectorAll("[data-sort]"))
    el.setAttribute("aria-sort",el.dataset.sort === sort ? descending ? "descending" : "ascending" : "none");
  if (reset) $("viewport").scrollTop=0;
  layout();
  status();
  details();
}
function tone(tag) {
  let hash = 0;
  for (const ch of tag) hash = ((hash*31) + ch.codePointAt(0)) >>> 0;
  return 'hsl('+ [172,204,258,330,29,46,151,225][hash%8] + ' 82% ' + (prefs.theme === "dark" ? "76%" : "39%") + ')';
}
function tagIcon(tag) {
  const em = node("em","",symbols[scan.icons[tag]] || "●");
  em.setAttribute("aria-hidden","true");
  return em;
}
function badge(tag) {
  const b = node("span","badge", "");
  b.dataset.tag=tag;
  b.style.setProperty("--tone",tone(tag));
  b.append(tagIcon(tag),node("span","ellipsis",tag));
  b.title = tag;
  return b;
}
function chooseIcon(tag,e) {
  e.preventDefault();
  popup(e.clientX,e.clientY, ["", ...Object.keys(symbols)].map(key =>
    button(symbols[key] || t("No icon","Без значка"),async () => {
      await request("icon",{tag,symbol:key});
      scan.icons[tag] = key;
      for (const chip of document.querySelectorAll("[data-tag]")) {
        if (chip.dataset.tag===tag) chip.querySelector("em")?.replaceWith(tagIcon(tag));
      }
      filters(); render(); details(); sequence.refresh();
      if (!$("ring").hidden) drawRing();
    })
  ), "icons",e.target.closest("button") || e.currentTarget.querySelector("button"));
}
function chip(tag,state,click,negative,count) {
  const box = node("span","chip " + state);
  box.dataset.tag=tag;
  box.style.setProperty("--tone",tone(tag));
  const b = button("",click);
  b.append(tagIcon(tag),node("span","ellipsis",tag));
  if (count) b.append(node("small","",count));
  b.title=tag;
  box.append(b);
  if (negative) box.append(label(button("",negative,state?"close":"block"), state ?
    t("Remove filter","Убрать фильтр") : t("Exclude","Исключить") + " " + tag));
  box.oncontextmenu = e => chooseIcon(tag,e);
  return box;
}
function filterChip(tag,dialog=false) {
  const update = target => {
    if (include.has(tag) || exclude.has(tag)) {include.delete(tag);exclude.delete(tag);}
    else target.add(tag);
    filters();
    search();
    if (dialog) showTagList();
  };
  return chip(tag,include.has(tag) ? "include" : exclude.has(tag) ? "exclude" : "",
    () => update(include), () => update(exclude), counts.get(tag));
}
let counts = new Map(), counted;
function filters() {
  if (counted !== scan) {
    counted = scan;
    counts.clear();
    for (const row of scan.rows) for (const tag of new Set(row.tags)) counts.set(tag,(counts.get(tag)||0)+1);
  }
  segment("logic",all); segment("mode",folders); segment("view",tiles);
  pressed($("recursive"),recursive); pressed($("types"),!!types.size); pressed($("sorter"),sorter);
  $("types").hidden = folders;
  $("sorter").disabled = folders;
  const hasTags=!!(scan.tags.length || include.size || exclude.size || types.size);
  $("showFilters").hidden=!sorter || !hasTags;
  pressed($("showFilters"),showFilters);
  $("filter").hidden = !hasTags || (sorter && !showFilters);
  $("clear").hidden = !(include.size || exclude.size || types.size);
  const tags = new Set([...include,...exclude,...scan.tags.slice(0,60)]);
  $("tags").replaceChildren(...[...tags].map(tag => filterChip(tag)));
  $("allTags").lastElementChild.textContent = t("All tags","Все теги") + " · " + scan.tags.length;
  $("allTags").dataset.count = scan.tags.length;
  draftBar();
}
function textField(hint, value="") {
  const el=node("input","gk-input");
  el.placeholder=hint;
  el.value=value;
  return el;
}
function showTagList() {
  const tags = [...new Set([...include,...exclude,...scan.tags])];
  const input = textField(t("Search tags","Поиск тегов"), $("tagSearch")?.value);
  input.id="tagSearch";
  const list=node("div","chips");
  input.oninput = () => {
    const found = tags.filter(tag=>tagMatches(tag,input.value));
    list.replaceChildren(...found.slice(0,300).map(tag => filterChip(tag,true)));
    if (found.length > 300) list.append(node("p","",t("Narrow your search","Уточните поиск")));
  };
  input.oninput();
  showDialog(t("All tags","Все теги"),[input,list]);
}
$("allTags").onclick = showTagList;

const view = $("viewport");
let groups = [], cols = 1, rowHeight = 40, frame;
function layout() {
  $("columns").hidden = tiles;
  $("empty").hidden = results.length !== 0;
  view.hidden = !results.length;
  if (!results.length) {
    groups=[];
    queued=[];
    $("items").replaceChildren();
    $("empty").replaceChildren(icon("folder"),node("span","",scan.stale ?
      t("Refresh the list (F5) to see changes","Обновите список (F5), чтобы увидеть изменения") : scan.rows.length ?
      t("No matches","Ничего не найдено") : folders ? t("No folders","Нет папок") : t("No files","Нет файлов")));
    return;
  }
  rowHeight = tiles ? 144 : 39;
  cols = tiles ? Math.max(1, Math.floor((view.clientWidth-10)/138)) : 1;
  let top=0;
  const tagged=[], plain=[];
  for (const id of results) (scan.rows[id].tags.length ? tagged : plain).push(id);
  groups=[];
  for (const [i,ids] of [tagged,plain].entries()) {
    if (!ids.length) continue;
    groups.push({i,top,ids});
    top += 36 + (folded.has(i) ? 0 : Math.ceil(ids.length/cols)*rowHeight);
  }
  $("items").style.height=top+"px";
  render();
}
// Only search/scan should hide the viewport. Hiding it from its own resize
// callback while the next search is pending triggers a WebView2 resize loop.
let previousHeight = 0;
new ResizeObserver(()=>{
  if (results.length) {
    // Keep a visible keyboard selection in view when the grid reflows.
    // If the user scrolled away from it, leave their scroll position alone.
    const y = focusTop(), oldCols = cols;
    const inView = y !== undefined && y < view.scrollTop + previousHeight && y + rowHeight > view.scrollTop;
    layout();
    if (inView && (cols !== oldCols || view.clientHeight < previousHeight)) scrollToFocus();
  }
  previousHeight = view.clientHeight;
  // The sidebar can fold after the window resize event has already fired.
  if (!ring.hidden) positionRing();
}).observe(view);
view.onscroll = () => {
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(render);
};
function fileIcon(row) {
  const item = node("span","fileicon " + (row.name.toLowerCase().endsWith(".pdf")?"pdf":row.kind));
  item.append(icon(row.kind));
  return item;
}
function bytes(size) {
  const order = Math.min(4,Math.floor(Math.log(Math.max(1,size))/Math.log(1024)));
  return Number((size/1024**order).toFixed(1)) + " " + t(["B","KB","MB","GB","TB"],["Б","КБ","МБ","ГБ","ТБ"])[order];
}
const media = row => row.kind === "image" || row.kind === "video";
const thumbnails = new Map();
const thumbnailRequests = new WeakMap();
function loadThumbnail(row) {
  // The ring and the tile can request the same image while it is decoding.
  if (!thumbnailRequests.has(row)) {
    const pending=request("preview",{id:row.id,size:"tile"}).catch(()=>null).then(data=>{
      thumbnailRequests.delete(row);
      if (scan.rows[row.id]!==row) return;
      if (thumbnails.size >= 180) thumbnails.delete(thumbnails.keys().next().value);
      thumbnails.set(row.id,data?.url);
      return data?.url;
    });
    thumbnailRequests.set(row,pending);
  }
  return thumbnailRequests.get(row);
}
let queued = [], loading = false;
async function loadTiles() {
  if (loading) return;
  loading = true;
  try {
    while (queued.length && !busy) {
      const row = queued.shift();
      const url = await loadThumbnail(row);
      if (scan.rows[row.id]!==row) continue;
      const target=$("items").querySelector('[data-id="'+row.id+'"] .art');
      if (target && url) target.replaceChildren(picture(url,row.name));
    }
  } finally { loading = false; }
}
function picture(src,alt) {
  const img = node("img");
  img.draggable=false;
  Object.assign(img,{src,alt});
  return img;
}
function render() {
  const fragment=document.createDocumentFragment();
  queued=[];
  for (const {i,top,ids} of groups) {
    const heading = button("", () => {
      if (!folded.delete(i)) {
        folded.add(i);
        for (const id of ids) selection.delete(id);
        if (ids.includes(focused)) focused=undefined;
        if (ids.includes(anchor)) anchor=undefined;
      }
      status(); details(); layout();
    },folded.has(i)?"right":"down","heading");
    heading.style.top=top+"px";
    heading.append(node("span","",i ? t("Untagged","Без тегов") : t("Tagged","С тегами")),node("small","",ids.length));
    heading.setAttribute("aria-expanded",!folded.has(i));
    fragment.append(heading);
    if (folded.has(i)) continue;
    const first=Math.max(0,Math.floor((view.scrollTop-top-36)/rowHeight)-1)*cols;
    const end=Math.min(ids.length,(Math.ceil((view.scrollTop+view.clientHeight-top-36)/rowHeight)+1)*cols);
    for (let j=first;j<end;j++) {
      const id=ids[j], row=scan.rows[id];
      const el=node("div","item " + (tiles?"tile":"columns"));
      el.style.top=(top+36+Math.floor(j/cols)*rowHeight)+"px";
      el.style.height=(rowHeight-2)+"px";
      el.dataset.id=id;
      el.id="item-"+id;
      el.role="option";
      el.title=row.path;
      el.setAttribute("aria-selected",selection.has(id));
      const name = node("span","ellipsis",row.name);
      const extra = changes.get(row.path);
      if (tiles) {
        el.style.left=(j%cols*100/cols)+"%";
        el.style.width=(100/cols)+"%";
        const art=node("div","art");
        const url=thumbnails.get(id);
        art.append(url?picture(url,row.name):fileIcon(row));
        if (media(row) && !thumbnails.has(id)) queued.push(row);
        el.append(art,name);
        if (extra) el.append(node("span","pending ellipsis","+ "+extra.tags.join(", ")));
      } else {
        const title=node("span","line");
        title.append(fileIcon(row),name);
        const tags=node("span","chips");
        if (extra) tags.append(node("span","pending ellipsis","+ "+extra.tags.join(", ")));
        else {
          if (row.tags.length) tags.append(badge(row.tags[0]));
          if (row.tags.length>1) tags.append(node("small","info","+"+(row.tags.length-1)));
        }
        el.append(title,tags,node("span","info",folders?"—":bytes(row.size)),
          node("span","info",new Date(row.modified*1000).toLocaleDateString(t("en-GB","ru-RU"))));
      }
      fragment.append(el);
    }
  }
  $("items").replaceChildren(fragment);
  if (!busy) loadTiles();
}
function visibleIds() { return groups.flatMap(g=>folded.has(g.i)?[]:g.ids); }
function verticalNeighbor(id, step) {
  // Each group starts on a fresh row, including after a partially filled row.
  const open=groups.filter(group=>!folded.has(group.i));
  const index=open.findIndex(group=>group.ids.includes(id));
  if (index<0) return open[0]?.ids[0];
  const ids=open[index].ids, at=ids.indexOf(id);
  const column=at%cols, rowStart=at-column+step*cols;
  if (rowStart>=0 && rowStart<ids.length) return ids[Math.min(rowStart+column,ids.length-1)];
  const next=open[index+step]?.ids;
  if (!next) return id;
  const start=step>0 ? 0 : Math.floor((next.length-1)/cols)*cols;
  return next[Math.min(start+column,next.length-1)];
}
function focusTop() {
  if (focused === undefined) return;
  for (const group of groups) {
    const index = group.ids.indexOf(focused);
    if (index >= 0) return group.top+36+Math.floor(index/cols)*rowHeight;
  }
}
function scrollToFocus() {
  const y=focusTop();
  if (y===undefined) return;
  if (y<view.scrollTop) view.scrollTop=y;
  else if (y+rowHeight>view.scrollTop+view.clientHeight) view.scrollTop=y+rowHeight-view.clientHeight;
}
function status() {
  const count = selection.size;
  if (!busy) {
    const full=t("Showing ","Показано ") + results.length + t(" of "," из ") + scan.rows.length +
      (count ? t("   ·   Selected ","   ·   Выбрано ") + count : "") +
      (scan.background && !scan.loaded ? t("   ·   Loading tags…","   ·   Загрузка тегов…") : "");
    const compact=node("span","compact-count",results.length+"/"+scan.rows.length+(count ? " · ✓"+count : ""));
    compact.title=full;
    $("status").replaceChildren(node("span","full-count",full),compact);
  }
  $("more").disabled = !count || busy;
  $("edit").disabled = !count || busy || draftJobs>0;
  $("pick").disabled = !count || busy;
  $("types").disabled = $("allTags").disabled = busy;
  $("apply").disabled = busy || writing || reviewing || draftJobs>0;
  $("storage").disabled = busy || writing || reviewing || draftJobs>0;
  $("checkMetadata").disabled = busy || writing || reviewing || draftJobs>0 || !!scan.stale;
  $("resumeMigration").disabled = busy || writing || reviewing || draftJobs>0 || !!scan.stale;
  if (!busy && reviewingMigration) $("status").textContent=t("Checking saved operation…","Проверка операции…");
  $("undo").disabled = busy || writing || reviewing || !(pending.can_undo || draftJobs);
  $("redo").disabled = busy || writing || reviewing || !pending.can_redo;
  $("startSequence").disabled = busy || !results.length || writing || reviewing || !groups.some(g=>!folded.has(g.i));
  updateHint();
  for (const el of view.querySelectorAll("[data-id]"))
    el.setAttribute("aria-selected",selection.has(Number(el.dataset.id)));
  if (focused !== undefined) view.setAttribute("aria-activedescendant","item-"+focused);
  else view.removeAttribute("aria-activedescendant");
}
function select(id, e={}) {
  menu.hidden = true;
  if (e.shiftKey && anchor!==undefined) {
    const order=visibleIds();
    const a=order.indexOf(anchor), b=order.indexOf(id);
    if (a>=0 && b>=0) selection=new Set(order.slice(Math.min(a,b),Math.max(a,b)+1));
    else { anchor=id; selection=new Set([id]); }
  } else {
    anchor=id;
    if (!e.ctrlKey && !e.metaKey) selection.clear();
    if (!selection.delete(id)) selection.add(id);
  }
  focused=id;
  status(); details();
}
let nextPreview, loadingPreview = false;
async function loadPreview() {
  if (loadingPreview) return;
  loadingPreview = true;
  try {
    while (nextPreview) {
      const {row,serial,art,field} = nextPreview;
      nextPreview = null;
      try {
        const result = await request("preview",{id:row.id,size:"preview"});
        if (serial !== mediaId || scan.rows[row.id] !== row) continue;
        const img = picture(result.url,row.name);
        img.dataset.path = row.path;
        art.replaceChildren(img);
        if (result.duration) field(t("Duration","Длительность"),Math.round(result.duration)+t(" s"," с"));
      } catch (e) {
        if (serial === mediaId && scan.rows[row.id] === row) art.title = String(e);
      }
    }
  } finally { loadingPreview = false; }
}
function details() {
  nextPreview = null;
  const target=$("details"), serial=++mediaId;
  $("reveal").hidden = true;
  $("reveal").onclick = null;
  if ($("preview").hidden) {
    target.replaceChildren();
    return;
  }
  if (selection.size!==1) {
    const empty=node("div","placeholder");
    empty.append(icon(selection.size?"tag":"image"),node("span","",selection.size ?
      t("Selected items: ","Выбрано элементов: ")+selection.size :
      t("Select an item to preview","Выберите элемент для просмотра")));
    target.replaceChildren(empty);
    return;
  }
  const row=scan.rows[[...selection][0]];
  const art=node("button","art");
  art.append(fileIcon(row));
  art.onclick=()=>openRow(row);
  const tags=node("div","chips");
  tags.append(...row.tags.map(badge));
  const info=node("dl");
  function field(title,value) {
    const pair=node("div");
    pair.append(node("dt","",title),node("dd","",value));
    info.append(pair);
  }
  field(t("Type","Тип"), folders?t("Folder","Папка"):row.name.includes(".")?row.name.split(".").at(-1).toUpperCase():t("File","Файл"));
  if (!folders) field(t("Size","Размер"),bytes(row.size));
  field(t("Modified","Изменено"),new Date(row.modified*1000).toLocaleString(t("en-GB","ru-RU")));
  field(t("Location","Папка"),row.path.slice(0,-row.name.length));
  target.replaceChildren(art,node("h3","",row.name));
  if (row.tags.length) target.append(tags);
  const additions=node("div","draft-details");
  target.append(additions);
  draftDetails(row,additions);
  target.append(info);
  $("reveal").hidden = false;
  $("reveal").onclick = () => shell(row,true);
  if (media(row)) {
    nextPreview = {row,serial,art,field};
    return loadPreview();
  }
}
async function shell(row,reveal=false) {
  const source=scan, version=dialogVersion;
  if (busy || writing || source.rows[row.id]!==row) return;
  const args={revision:source.revision,id:row.id,reveal};
  const messages=await request("shell",{...args,confirmed:false});
  if (busy || scan!==source || version!==dialogVersion) return;
  if (messages) showDialog(t("Open item?","Открыть элемент?"),[
    ...messages.map(text=>node("p","danger",text)), node("p","",row.path),
  ],[button(t("Cancel","Отмена"),()=>modal.close()),primary(t("Open","Открыть"),()=>{
    modal.close();
    if (!busy && scan===source) return request("shell",{...args,confirmed:true});
  })]);
}
let viewerRows = [], viewerRow, nextFrame, loadingFrame=false;
async function loadViewerFrame(row, art) {
  // The worker also handles edits. Keep only the newest pending frame
  // while the single in-flight decode finishes.
  nextFrame={row,art};
  if (loadingFrame) return;
  loadingFrame=true;
  try {
    while (nextFrame) {
      const {row,art}=nextFrame;
      nextFrame=null;
      if (!art.isConnected || !art.closest("dialog[open]")) continue;
      try {
        const data=await request("preview",{id:row.id,size:"full"});
        if (art.isConnected && art.closest("dialog[open]")) art.replaceChildren(picture(data.url,row.name));
      } catch (e) { if (art.isConnected) art.textContent=String(e); }
    }
  } finally { loadingFrame=false; }
}
async function openRow(row) {
  if (busy || writing || !row || scan.rows[row.id] !== row) return;
  if (row.kind==="folder") return navigate(row.path);
  if (row.kind!=="image") return shell(row);
  // A debounced search may change the underlying list while the viewer is open.
  if (!$("dialog").open || !$("dialog").classList.contains("viewer"))
    viewerRows = visibleIds().map(id=>scan.rows[id]).filter(item=>item.kind==="image");
  viewerRow = row;
  const art=node("div","art",t("Loading…","Загрузка…"));
  const next = direction => () => stepViewer(direction);
  showDialog(row.name,[art],[
    button(t("Previous","Назад"),next(-1),"left"), button(t("Next","Далее"),next(1),"right"),
    button(t("Open externally","Открыть в приложении"),()=>shell(row),"open","gk-button"),
  ],"viewer");
  return loadViewerFrame(row,art);
}
function stepViewer(direction) {
  const at=viewerRows.indexOf(viewerRow);
  if (at<0) return;
  const row=viewerRows[(at+direction+viewerRows.length)%viewerRows.length];
  if (row!==viewerRow) openRow(row);
}
function actions(x,y) {
  if (!selection.size || busy) return;
  const rows=[...selection].map(id=>scan.rows[id]);
  const list=[button(t("Edit tags","Изменить теги"),editTags,"tag")];
  list.push(button(t("Move tags to metadata…","Перенести теги в метаданные…"),()=>review("to_metadata"),"down"),
    button(t("Move tags to names…","Перенести теги в имена…"),()=>review("to_names"),"up"));
  if (rows.length===1) {
    const row=rows[0];
    list.unshift(button(t("Open","Открыть"),()=>openRow(row),"open"));
    list.push(button(t("Rename","Переименовать"),()=>rename(row),"edit"),
      button(t("Open location","Показать в папке"),()=>shell(row,true),"folder"));
  }
  if (!folders) list.push(button(t("Delete","Удалить"),removeItems,"trash","danger"));
  popup(x,y,list);
}
$("more").onclick = e => actions(e.clientX,e.clientY);
$("edit").onclick = editTags;
function rename(row) {
  const current=()=>scan.rows[row.id]===row && selection.size===1 && selection.has(row.id);
  if (!current()) return;
  const input=textField(t("New name","Новое имя"),row.name);
  const submit=()=>current() && review("rename",{ids:[row.id],name:input.value});
  input.onkeydown = e => { if (e.key==="Enter") submit(); };
  showDialog(t("Rename","Переименовать"),[input],[primary(t("Continue","Продолжить"),submit)],"rename");
  input.select();
}
async function removeItems() {
  if (!selection.size || folders || busy || writing || reviewing) return;
  const ids=[...selection], source=scan, version=dialogVersion;
  reviewing=true;
  status();
  let plan;
  try { plan=await request("prepare_delete",{ids}); }
  finally { reviewing=false; status(); }
  if (scan!==source || busy || version!==dialogVersion || selection.size!==ids.length ||
      !ids.every(id=>selection.has(id))) return;
  showDialog(t("Move to Recycle Bin?","Переместить в корзину?"),[
    node("p","",plan.paths.join("\n")),
  ],[button(t("Cancel","Отмена"),()=>modal.close()),button(t("Delete","Удалить"),()=>
    writeAndRefresh("delete",{delete_id:plan.delete_id,revision:source.revision}),
    "trash","gk-button danger")]);
}
async function writeAndRefresh(action,args,operation) {
  if (writing || busy) return;
  writing=true;
  const controls=[...$("dialog").querySelectorAll("button:enabled,input:enabled,select:enabled")];
  const title=$("dialogTitle").textContent;
  $("dialogTitle").textContent=action==="resolve_migration" ?
    (args.goal==="before" ? t("Rolling back…","Откат изменений…") : t("Resuming migration…","Продолжение переноса…"))
    : action==="delete" ? t("Moving to Recycle Bin…","Перемещение в корзину…")
    : operation==="rename" ? t("Renaming…","Переименование…") : t("Saving tags…","Сохранение тегов…");
  for (const el of controls) el.disabled=true;
  let result;
  try {
    result=await request(action,args);
  } finally {
    writing=false;
    for (const el of controls) el.disabled=false;
    $("dialogTitle").textContent=title;
    // Deletion can partially succeed. Retire the old view even if its rescan
    // is later cancelled or the folder can no longer be read.
    if (result || action==="delete") {
      modal.close();
      const scrollTop=view.scrollTop;
      ++searchId;
      scan={...scan,revision:result?.revision ?? scan.revision,stale:true,rows:[],tags:[],children:[]};
      selection.clear();
      anchor=focused=undefined;
      results=[];
      queued=[];
      thumbnails.clear();
      layout();
      if (result) {
        relocateFolders(result.folder_moves);
        setPending(result);
      } else details();
      filters();
      await navigate(scan.path);
      if (!scan.stale) view.scrollTop=scrollTop;
      if (result?.rollback_error) notice(result.rollback_error);
      else if (action==="resolve_migration" && args.goal==="before")
        notice(t("Original names and tags restored","Исходные имена и теги восстановлены"));
      else if (operation==="repair") notice(t("Updated metadata entries","Обновлено записей")+" · "+args.checked.length);
      else if (operation==="to_metadata" || operation==="to_names") {
        const metadata=operation==="to_metadata";
        const message=metadata ? t("Moved to metadata","Перенесено в метаданные") : t("Moved to names","Перенесено в имена");
        storageNotice(message+(args.checked ? " · "+args.checked.length : ""),metadata);
      }
    }
  }
}
let reviewingMigration=false;
async function reviewMigration() {
  if (busy || writing || reviewing || draftJobs || scan.stale) return;
  if (drafts.files.size) return notice(t("Apply or discard the draft first.","Сначала примените или сбросьте черновик."));
  const source=scan, version=dialogVersion, open=$("dialog").open;
  reviewing=reviewingMigration=true;
  status();
  let report;
  try { report=await request("review_migration"); }
  finally { reviewing=reviewingMigration=false; status(); }
  if (source!==scan || version!==dialogVersion || busy || open!==$("dialog").open) return;
  if (!report) {
    if (open) modal.close();
    await navigate(scan.path);
    return;
  }
  migrationDialog(report,goal=>writeAndRefresh("resolve_migration",{
    revision:source.revision,plan_id:report.plan_id,goal
  },report.direction),reviewMigration,{node,button,primary,showDialog,close:()=>modal.close(),t});
}
$("resumeMigration").onclick=reviewMigration;
async function checkMetadata() {
  if (busy || writing || reviewing || draftJobs || !prefs.metadata || scan.stale) return;
  if (drafts.files.size) return notice(t("Apply or discard the draft before checking metadata.",
    "Перед проверкой метаданных примените или сбросьте черновик."));
  const source=scan;
  const ui={node,button,primary,label,t,showDialog,close:()=>modal.close()};
  const run=async(action,args={})=>{
    if (busy || writing || reviewing || scan!==source) return;
    const version=dialogVersion, open=$("dialog").open;
    const locked=open ? [...$("dialog").querySelectorAll("#body select:enabled,#body button:enabled,#actions button:enabled")] : [];
    reviewing=true;
    status();
    try {
      for (const el of locked) el.disabled=true;
      const result=await request(action,args);
      if (!busy && scan===source && version===dialogVersion && open===$("dialog").open) return result;
    } finally {
      for (const el of locked) el.disabled=false;
      reviewing=false;
      status();
    }
  };
  const report=await run("check_metadata");
  if (!report) return;
  if (!report.rows.length) return notice(t("No metadata issues in this folder.","В этой папке проблем с метаданными нет."));
  inspectionDialog(report,source.path,async choices=>{
    const plan=await run("prepare_repair",{check_id:report.check_id,choices});
    if (plan) confirmRepairs(plan,checked=>writeAndRefresh("commit",{
      revision:source.revision, plan_id:plan.plan_id, checked
    },"repair"),ui);
  },ui);
}
$("checkMetadata").onclick=checkMetadata;
function editTags() {
  if (!selection.size || busy || draftJobs) return;
  if (!folders && [...selection].some(id=>drafts.files.has(scan.rows[id].path))) return searchTags(true);
  const count=new Map();
  for (const id of selection) for (const tag of new Set(scan.rows[id].tags)) count.set(tag,(count.get(tag)||0)+1);
  const add=new Set(), remove=new Set();
  const list=node("div","chips");
  const row=node("div","line");
  const input=textField(t("New tag","Новый тег"));
  function redraw() {
    list.replaceChildren();
    for (const tag of new Set([...add,...count.keys(),...scan.tags])) {
      const checked=add.has(tag) || (count.get(tag)===selection.size && !remove.has(tag));
      const mixed=!checked && count.has(tag) && !remove.has(tag);
      const el=chip(tag,checked?"include":mixed?"mixed":"",()=>{
        if (checked) {add.delete(tag);remove.add(tag);}
        else {remove.delete(tag);add.add(tag);}
        redraw();
      });
      if (checked) el.querySelector("button").append(icon("check"));
      if (mixed) el.title=t("Present in some items","Есть у части элементов");
      list.append(el);
    }
  }
  function insert() {
    const text=input.value.trim();
    if (!text) return;
    add.add(text); remove.delete(text);
    input.value=""; redraw(); input.focus();
  }
  input.onkeydown=e=>{if(e.key==="Enter") insert();};
  row.append(input,button(t("Add","Добавить"),insert,"plus","gk-button"));
  redraw();
  showDialog(t("Edit tags","Изменить теги")+" · "+selection.size+" · "+modeName(prefs.metadata,t),[row,list],[
    primary(t("Review changes","Проверить изменения"),()=>{
      insert(); return review("tags",{add:[...add],remove:[...remove]});
    }),
  ],"tag-editor");
}
async function review(mode, options={}, selectedPaths=null) {
  if (reviewing || writing || busy) return;
  const source=scan, version=dialogVersion, wasOpen=$("dialog").open;
  const controlsToLock=wasOpen ? [...$("dialog").querySelectorAll("#body input:enabled, #body button:enabled, #actions button:enabled")] : [];
  let response;
  reviewing=true;
  status();
  try {
    for (const control of controlsToLock) control.disabled=true;
    response=await request("review",{mode,ids:[...selection],name:"",add:[],remove:[],...options});
  } finally {
    for (const control of controlsToLock) control.disabled=false;
    reviewing=false;
    status();
  }
  if (scan!==source || busy || version!==dialogVersion || wasOpen!==$("dialog").open) return;
  const {plan_id,rows:plan,operation="rename"}=response;
  if (!plan.length) {
    modal.close();
    notice(operation==="to_metadata" ? t("No tags in the selected names","В выбранных именах нет тегов") :
      operation==="to_names" ? t("No tags in the selected metadata","В метаданных выбранных элементов нет тегов") :
      t("No changes","Нет изменений"));
    return;
  }
  const checked=new Set();
  const selected=()=>new Set([...checked].map(i=>plan[i].path));
  const confirm=primary("",async ()=>{
    try {
      await writeAndRefresh("commit",{revision:source.revision,plan_id,checked:[...checked]},operation);
    } finally { refresh(); }
  });
  const drop=async ids=>{
    if (draftJobs || !ids.length) return;
    const version=dialogVersion;
    const controls=[...$("dialog").querySelectorAll("button:enabled,input:enabled")];
    for (const el of controls) el.disabled=true;
    try { await draft("drop","",{ids,plan_id}); }
    finally { for (const el of controls) el.disabled=false; }
    if (!$("dialog").open || version!==dialogVersion) return;
    if (!drafts.files.size) modal.close();
    else await review("draft",{},selected());
  };
  const {body,refresh}=reviewList({plan,folder:scan.path,files:mode==="draft"?drafts.files:null,
    checked,selectedPaths,confirm,drop,operation,ui:sorterUI});
  const controls=[button(t("Cancel","Отмена"),()=>modal.close()),confirm];
  if (mode==="draft") controls.unshift(button(t("Discard draft","Сбросить черновик"),()=>{
    showDialog(t("Discard all pending tags?","Сбросить все изменения тегов?"),[],[
      button(t("Cancel","Отмена"),()=>review("draft",{},selected())),button(t("Discard","Сбросить"),async()=>{
        await draft("discard");modal.close();
      },"trash","gk-button danger"),
    ]);
  },null,"danger"));
  const title = operation==="to_metadata" ? t("Move tags to metadata","Перенос тегов в метаданные") :
    operation==="to_names" ? t("Move tags to names","Перенос тегов в имена") :
    operation==="metadata" ? t("Tags in metadata","Теги в метаданных") : t("Review changes","Проверка изменений");
  showDialog(title,body,controls,"wide review-dialog");
}

const sorterUI={node,button,label,t};
let draftJobs=0, draftQueue=Promise.resolve(), feedbackTimer;
let paletteCache;
const hasAvailableTags=()=>scan.tags.length || pending.tags.length || palette.pins.length;
function orderedTags() {
  if (!scan.path || scan.stale || folders) return [];
  if (paletteCache?.scan!==scan || paletteCache?.session!==pending.tags || paletteCache?.pins!==palette.pins) {
    paletteCache={scan,session:pending.tags,pins:palette.pins,list:palette.order(scan.path,scan.tags,pending.tags)};
  }
  return paletteCache.list;
}
function updateHint() {
  const n=drafts.files.size;
  if (!sorter && !n) {
    $("hint").textContent=t("Draft is empty","Черновик пуст");
    return;
  }
  const folders=drafts.folders.size;
  const hint=n ? folders===1 && drafts.folders.has(scan.path) ?
    t("In draft · ","В черновике · ")+n :
    t("Here ","Здесь ")+(drafts.folders.get(scan.path)||0)+t(" · Total "," · Всего ")+n+
    t(" · Folders "," · Папок ")+folders :
    !selection.size ? t("Select files to tag","Выберите файлы для разметки") :
    !hasAvailableTags() ? t("Create your first tag","Создайте первый тег") :
    t("Drag or press T · Review before saving","Потяните файл или нажмите T · Запись после проверки");
  $("hint").textContent=hint;
  $("hint").title=hint;
}
function draftBar() {
  const n=drafts.files.size;
  const hasHistory=pending.can_undo || pending.can_redo;
  $("draft").hidden=!sorter && !n && !hasHistory;
  $("startSequence").hidden=$("pick").hidden=!sorter;
  label($("startSequence"),t("One by one (S)","По одному (S)"));
  const pickText=!sorter || hasAvailableTags() ? t("Tags (T)","Теги (T)") : t("Create tag (T)","Создать тег (T)");
  $("pick").querySelector("span").textContent=pickText;
  label($("pick"),pickText);
  $("showFilters").querySelector("span").textContent=include.size+exclude.size+types.size || "";
  $("undo").hidden=$("redo").hidden=!hasHistory;
  $("apply").hidden=!n;
  $("apply").textContent=t("Review","Проверить")+" ("+n+")";
  updateHint();
}
function extraChip(tag,remove) {
  const el=badge(tag);
  el.classList.add("added");
  el.prepend(node("span","","+"));
  el.append(label(button("",remove,"close"),t("Remove from draft","Убрать из черновика")+" · "+tag));
  return el;
}
function fileChips(row) {
  return [...row.tags.map(badge),...(changes.get(row.path)?.tags||[]).map(tag=>
    extraChip(tag,()=>draft("remove",tag,{ids:[row.id]})))];
}
function draftDetails(row,target) {
  const extra=changes.get(row.path);
  target.hidden=!extra;
  target.replaceChildren();
  if (!extra) return;
  const chips=node("div","chips");
  chips.append(...extra.tags.map(tag=>extraChip(tag,()=>draft("remove",tag,{ids:[row.id]}))));
  target.append(chips,node("p","pending",extra.name ?? t("Save in metadata","Запись в метаданные")));
}
function setPending(data) {
  // Most edits reuse a tag. Keep the page cache when its inputs did not change.
  const next=data.tags||[];
  const same=next.length===pending.tags.length && next.every((tag,i)=>tag===pending.tags[i]);
  pending={tags:same?pending.tags:next,can_undo:data.can_undo,can_redo:data.can_redo};
  if (data.icons) scan.icons={...scan.icons,...data.icons};
  drafts.update(data);
  draftBar();
  if (sequence.active()) sequence.refresh();
  else {
    render();
    // Preserve the decoded preview, scroll and focus while only tags change.
    const target=$("details").querySelector(".draft-details");
    if (target && selection.size===1) draftDetails(scan.rows[[...selection][0]],target);
  }
}
function feedback(message) {
  if ($("dialog").open) {
    const el=$("dialog").querySelector(".tag-feedback");
    if (el) el.textContent=message;
    return;
  }
  if (sequence.active()) { sequence.feedback(message);return; }
  clearTimeout(feedbackTimer);
  $("feedback").textContent=message;
  $("feedback").hidden=false;
  feedbackTimer=setTimeout(()=>$("feedback").hidden=true,1900);
}
function assignmentMessage(data,tag,count) {
  if (data.removed) return t("Removed from draft","Убрано из черновика")+" · "+(count===1?tag:data.affected);
  if (!data.affected) return t("Already tagged","Тег уже назначен")+" · "+tag;
  if (count===1) return t("Added","Добавлено")+" · "+tag;
  const kept=count-data.affected;
  return t("Added ","Добавлено ")+data.affected+(kept?t(" · Already tagged "," · Уже было у ")+kept:"");
}
function draft(op,tag="",options={}) {
  const args={op,ids:[...selection],tag,revision:scan.revision,delta:true,...options};
  ++draftJobs;
  status();
  const run=async()=>{
    try {
      const data=await request("draft",args);
      setPending(data);
      const n=data.affected;
      if (op==="add" || op==="toggle" || op==="remove") {
        feedback(assignmentMessage(data,tag,args.ids.length));
      } else if (op==="undo" || op==="redo") {
        feedback((op==="undo"?t("Undone","Отменено"):t("Redone","Повторено"))+" · "+n);
      }
      return data;
    } finally { --draftJobs; status(); }
  };
  const job=draftQueue.then(run);
  draftQueue=job.catch(()=>{});
  return job;
}
async function historyStep(op) {
  if (reviewing || writing || busy || drag) return;
  const result=await draft(op);
  if (!ring.hidden) drawRing();
  return result;
}
$("undo").onclick=()=>historyStep("undo");
$("redo").onclick=()=>historyStep("redo");
$("apply").onclick=()=>review("draft");
$("showFilters").onclick=()=>{showFilters=!showFilters;filters();};
$("sorter").onclick=()=>{
  if (folders || busy) return;
  menu.hidden=true;
  sorter=!sorter; showFilters=false; closeRing(); filters(); status(); view.focus();
};
$("pick").onclick=()=>openRing();
const ring=$("ring");
let drag=null, ringTags=[], page=0, hot;
const selectedRows=()=>[...selection].map(id=>scan.rows[id]);
const selectedStates=()=>tagStates(selectedRows(),changes);
function slotState(tag,states) {
  const {saved=0,added=0}=states.get(tag)||{};
  const count=saved+added;
  const all=count===selection.size;
  const state=!count ? "" : !all ? count+" / "+selection.size : added ? t("Draft","Черновик") : t("Saved","Записано");
  return {saved,added,count,all,state};
}
function slotButton(tag,i,action,states=selectedStates()) {
  const {count,all,added,state}=slotState(tag,states);
  const b=button("",action,null,"tag-slot");
  b.style.setProperty("--tone",tone(tag));
  b.dataset.tag=tag;
  label(b,(i+1)+" · "+tag+(state?" · "+state:""));
  b.setAttribute("aria-keyshortcuts",String(i+1));
  b.setAttribute("aria-pressed",count && !all?"mixed":String(all));
  b.classList.toggle("added",!!added);
  b.append(node("kbd","",i+1),tagIcon(tag),node("span","slot-label",tag));
  if (palette.pins.includes(tag)) b.append(icon("pin"));
  if (count && !all) b.append(node("small","",state));
  else if (added) b.append(node("small","slot-added","+"));
  else if (all) b.append(icon("check"));
  b.oncontextmenu=e=>chooseIcon(tag,e);
  return b;
}
function activePage() {
  const list=orderedTags();
  const total=Math.max(1,Math.ceil(list.length/6));
  const page=Math.min(palette.pages.get(scan.path)||0,total-1);
  return {tags:list.slice(page*6,page*6+6),page,total};
}
function closeRing() {
  const restore=!ring.hidden && !drag;
  ring.hidden=$("ringHint").hidden=true;
  drag=hot=null;
  ring.replaceChildren();
  if (restore && !$("dialog").open && !sequence.active()) view.focus({preventScroll:true});
}
function positionRing() {
  const rect=view.getBoundingClientRect();
  const x=drag?.x ?? rect.left+rect.width/2;
  const y=drag?.y ?? rect.top+rect.height/2;
  const cx=Math.max(316,Math.min(innerWidth-316,x));
  const cy=Math.max(239,Math.min(innerHeight-265,y));
  for (const el of [ring,$("ringHint")]) {
    el.style.setProperty("--ring-x",cx+"px");
    el.style.setProperty("--ring-y",cy+"px");
  }
  hot?.classList.remove("hot");
  hot=null;
}
window.addEventListener("resize",()=>{
  if (!menu.hidden) dismissMenu();
  if (!ring.hidden) positionRing();
});
function openRing() {
  if (!sorter || !selection.size || busy || sequence.active()) return;
  ringTags=orderedTags();
  if (!ringTags.length) return searchTags();
  page=activePage().page;
  positionRing();
  label(ring,t("Choose tags","Выбор тегов"));
  ring.removeAttribute("title");
  ring.hidden=false;
  drawRing();
}
function turnPage(step) {
  page=Math.max(0,Math.min(Math.ceil(ringTags.length/6)-1,page+step));
  palette.pages.set(scan.path,page);
  drawRing();
}
function drawRing() {
  hot=null;
  ringTags=orderedTags();
  if (!ringTags.length) return closeRing();
  page=activePage().page;
  const focusedSlot=ring.contains(document.activeElement) ? document.activeElement.dataset.target : null;
  // A page flip or a tag change does not change the selection behind this ring.
  const previousArt=ring.querySelector(".art");
  ring.replaceChildren();
  const place=(el,x,y)=>{
    el.style.left="calc(var(--ring-x) + "+x+"px)";
    el.style.top="calc(var(--ring-y) + "+y+"px)";
    ring.append(el);
  };
  const tags=ringTags.slice(page*6,page*6+6);
  const states=selectedStates();
  const positions=[[0,-140],[216,-72],[216,72],[0,140],[-216,72],[-216,-72]];
  const art=previousArt || node("div","art gk-glass");
  const caption=art.querySelector(".ring-caption") || node("div","ring-caption");
  caption.hidden=true;
  tags.forEach((tag,i)=>{
    const b=slotButton(tag,i,()=>pickTag(tag),states);
    b.classList.add("gk-glass");
    b.dataset.gkMaterial="dense";
    b.dataset.target=String(i);
    b.removeAttribute("title");
    const show=()=>{
      const {state}=slotState(tag,states);
      caption.textContent=tag+(state?" · "+state:"");
      caption.hidden=false;
    };
    b.onpointerenter=b.onfocus=show;
    b.onpointerleave=b.onblur=()=>{caption.hidden=true;};
    place(b,...positions[i]);
  });
  if (!previousArt) {
    const row=scan.rows[selection.values().next().value];
    const content=node("div","ring-image");
    art.append(content,caption);
    content.append(fileIcon(row));
    if (selection.size>1) content.append(node("strong","",selection.size));
    else if (media(row)) {
      const preview=$("details").querySelector("img");
      const src=preview?.dataset.path===row.path ? preview.src : thumbnails.get(row.id);
      if (src) content.replaceChildren(picture(src,row.name));
      else if (!thumbnails.has(row.id)) loadThumbnail(row).then(url=>{
        if (url && art.isConnected && scan.rows[row.id]===row) content.replaceChildren(picture(url,row.name));
      });
    }
  }
  place(art,0,0);
  const b=button(t("All tags","Все теги")+"  /",()=>searchTags(),"search","gk-glass");
  b.dataset.target="search";
  place(b,0,198);
  if (ringTags.length>6) {
    const nav=node("div","line gk-glass");
    const prev=label(button("",()=>turnPage(-1),"left"),t("Previous","Назад"));
    const next=label(button("",()=>turnPage(1),"right"),t("Next","Далее"));
    prev.disabled=!page;
    next.disabled=(page+1)*6>=ringTags.length;
    nav.append(prev,node("span","",(page+1)+" / "+Math.ceil(ringTags.length/6)),next);
    place(nav,0,-198);
  }
  const hint=$("ringHint");
  hint.textContent=drag ? t("Wheel for pages · Esc to cancel","Колесо — страницы · Esc — отмена") :
    t("1–6 tags · ← → pages · / search · Esc close","1–6 теги · ← → страницы · / поиск · Esc закрыть");
  hint.hidden=false;
  if (!drag) (ring.querySelector('[data-target="'+focusedSlot+'"]') || ring.querySelector("button")).focus({preventScroll:true});
}
async function pickTag(tag) {
  if (!tag) return;
  await draft("toggle",tag);
  if (!ring.hidden) drawRing();
}
const sequence=createSequence($("sequence"),sorterUI,{
  select(row) {
    selection=new Set([row.id]);
    anchor=focused=row.id;
    status();
  },
  preview(row,art) {
    if (media(row)) {
      art.textContent=t("Loading…","Загрузка…");
      loadViewerFrame(row,art);
    } else art.append(fileIcon(row),node("span","",row.name),node("small","",bytes(row.size)));
  },
  additions:row=>changes.get(row.path)?.tags||[],
  future:row=>changes.get(row.path)?.name,
  chips:fileChips,slot:slotButton,page:activePage,
  turn(step) {
    const {page,total}=activePage();
    palette.pages.set(scan.path,Math.max(0,Math.min(total-1,page+step)));
  },
  history:historyStep,canUndo:()=>pending.can_undo,canRedo:()=>pending.can_redo,
  search:()=>searchTags(),searchOpen:()=>$("dialog").open,
  count:()=>drafts.files.size,toggle:tag=>draft("toggle",tag),
  restore(){
    if (menu.parentElement===$("sequence") || !menu.isConnected) {menu.hidden=true;document.body.append(menu);}
    render();details();status();scrollToFocus();view.focus({preventScroll:true});
  }
});
$("startSequence").onclick=()=>{
  if (!sorter || busy || folders) return;
  const ids=visibleIds().filter(id=>selection.size<2 || selection.has(id));
  if (!ids.length) return;
  menu.hidden=true;
  sequence.open(ids.map(id=>scan.rows[id]),scan.rows[selection.size>1?ids[0]:focused]);
};
function searchTags(edit=false) {
  if (!selection.size || folders || busy) return;
  closeRing();
  const ticket=sequence.ticket();
  const input=textField(t("Find or create a tag","Найти или создать тег"));
  const list=node("div","tag-options");
  list.id="tag-options";
  list.role="grid";
  list.setAttribute("aria-label",t("Matching tags","Подходящие теги"));
  input.role="combobox";
  input.setAttribute("aria-label",input.placeholder);
  input.setAttribute("aria-haspopup","grid");
  input.setAttribute("aria-controls",list.id);
  input.setAttribute("aria-autocomplete","list");
  const current=node("div","chips tag-current");
  const hint=node("small","",t("↑ ↓ choose · Enter add · Shift+Enter add another · Pin up to 6",
    "↑ ↓ выбор · Enter добавить · Shift+Enter ещё · До 6 закреплённых"));
  const message=node("span","tag-feedback");
  message.role="status";
  const submit=primary("",()=>choose(false));
  const done=button(t("Done","Готово"),()=>modal.close());
  let version=0, active=0, entries=[], lastQuery="";
  const exists=()=>input.isConnected && $("dialog").open;
  function highlight(i,scroll=false) {
    active=Math.max(0,Math.min(entries.length-1,i));
    const entry=entries[active];
    submit.disabled=!entry;
    submit.textContent=entry?.create?t("Create","Создать"):t("Add","Добавить");
    for (const [index,line] of [...list.children].entries()) {
      if (line.role!=="row") continue;
      line.classList.toggle("active",index===active);
      line.setAttribute("aria-selected",String(index===active));
    }
    input.setAttribute("aria-expanded",String(!!entry));
    if (entry) {
      input.setAttribute("aria-activedescendant","tag-option-"+active);
      if (scroll) list.children[active].scrollIntoView({block:"nearest"});
    } else input.removeAttribute("aria-activedescendant");
  }
  function redraw(reset=false) {
    lastQuery=input.value;
    const {matches,create}=suggestions(orderedTags(),input.value);
    const states=selectedStates();
    current.replaceChildren();
    for (const [tag,{saved,added}] of states) {
      if (saved) {
        const el=badge(tag);
        if (saved<selection.size) el.append(node("small","",saved+"/"+selection.size));
        current.append(el);
      }
      if (added) current.append(extraChip(tag,async()=>{
        await draft("remove",tag);
        if (exists()) { redraw();input.focus(); }
      }));
    }
    current.hidden=!current.childElementCount;
    entries=matches.slice(0,200).map(tag=>({tag}));
    if (create) entries.push({tag:create,create:true});
    const fragment=document.createDocumentFragment();
    for (const [i,entry] of entries.entries()) {
      const {tag,create}=entry;
      const row=node("div","line tag-option");
      row.role="row";
      const cell=node("div");
      cell.role="gridcell";
      cell.id="tag-option-"+i;
      const b=button("",e=>add(tag,e.shiftKey || edit));
      b.title=tag;
      if (create) b.append(icon("plus"),node("span","",t("Create “","Создать «")+tag+t("”","»")));
      else {
        const {state}=slotState(tag,states);
        b.dataset.tag=tag;
        b.style.setProperty("--tone",tone(tag));
        b.append(tagIcon(tag),node("span","",tag),node("small","",state));
        b.oncontextmenu=e=>chooseIcon(tag,e);
      }
      cell.append(b);
      row.append(cell);
      if (!create) {
        const pinned=palette.pins.includes(tag);
        const pin=label(button("",()=>{
          if (!palette.pin(tag)) {
            message.textContent=t("Unpin one of the six tags first.","Сначала открепите один из шести тегов.");
            return;
          }
          message.textContent=(pinned?t("Unpinned","Откреплено"):t("Pinned","Закреплено"))+" · "+tag;
          redraw();sequence.refresh();draftBar();input.focus();
        },"pin"),(pinned?t("Unpin","Открепить"):t("Pin","Закрепить"))+" · "+tag);
        pressed(pin,pinned);
        const pinCell=node("div");
        pinCell.role="gridcell";
        pinCell.append(pin);
        row.append(pinCell);
      }
      fragment.append(row);
    }
    list.replaceChildren(fragment);
    if (matches.length>200) list.append(node("small","",t("Narrow your search","Уточните поиск")));
    if (reset) list.scrollTop=0;
    highlight(reset?0:active);
  }
  async function add(tag,stay) {
    if (!tag) return;
    const previous=input.value;
    if (stay) { input.value="";redraw(true);input.focus(); }
    const submitted=++version;
    try {
      const result=await draft("add",tag);
      if (!exists()) return;
      if (!stay) {
        modal.close();
        feedback(assignmentMessage(result,tag,selection.size));
        if (result.affected) sequence.afterAdd(ticket);
      } else redraw();
    } catch (reason) {
      if (!exists()) return error(reason);
      if (stay && submitted===version) { input.value=previous;redraw(true); }
      error(reason);
    }
  }
  function choose(stay) {
    if (lastQuery!==input.value) redraw(true);
    if (entries[active]) return add(entries[active].tag,stay || edit);
  }
  input.oninput=()=>{ ++version;$("problem")?.remove();redraw(true); };
  input.onkeydown=e=>{
    if (e.isComposing) return;
    if (e.key==="Enter") { e.preventDefault();if (!e.repeat) choose(e.shiftKey); }
    if (e.key==="ArrowDown" || e.key==="ArrowUp") {
      e.preventDefault();highlight(active+(e.key==="ArrowDown"?1:-1),true);
    }
  };
  redraw(true);
  showDialog((edit?t("Edit draft","Изменить черновик"):t("Add tag","Добавить тег"))+" · "+modeName(prefs.metadata,t),
    [current,input,list,hint,message],[done,submit],"tag-search");
}
ring.onwheel=e=>{e.preventDefault();turnPage(Math.sign(e.deltaY));};
ring.onclick=e=>{if(e.target===ring)closeRing();};
function itemAt(e) { return e.target.closest("[data-id]"); }
function ringTarget(e) {
  return document.elementFromPoint(e.clientX,e.clientY)?.closest("#ring [data-target]");
}
view.onpointerdown=e=>{
  const el=itemAt(e);
  if (!el || e.button!==0 || busy) return;
  const id=Number(el.dataset.id);
  if (!selection.has(id) || e.ctrlKey || e.shiftKey) select(id,e);
  else if (!sorter) select(id);
  if (sorter && selection.has(id)) drag={x:e.clientX,y:e.clientY,id};
};
window.addEventListener("pointermove",e=>{
  if (drag && ring.hidden && Math.hypot(e.clientX-drag.x,e.clientY-drag.y)>6) openRing();
  if (ring.hidden) return;
  hot?.classList.remove("hot");
  hot=ringTarget(e);
  hot?.classList.add("hot");
});
window.addEventListener("pointerup",e=>{
  if (!drag || e.button!==0) return;
  if (ring.hidden) {
    if (!e.ctrlKey && !e.shiftKey && (selection.size>1 || focused!==drag.id)) select(drag.id);
    drag=null;
    return;
  }
  // A page flip clears hot. Also verify the release point in case the final
  // pointermove was coalesced or the pointer left the window.
  const target=hot && hot===ringTarget(e) ? hot.dataset.target : undefined;
  closeRing();
  if (target==="search") searchTags();
  else if (target!==undefined) pickTag(ringTags[page*6+Number(target)]);
});
window.addEventListener("blur",()=>{ if(drag) closeRing(); });
window.addEventListener("pointercancel",closeRing);
view.ondblclick=e=>{
  const item=itemAt(e);
  if (item) openRow(scan.rows[Number(item.dataset.id)]);
};
view.oncontextmenu=e=>{
  e.preventDefault();
  const el=itemAt(e);
  if (!el) return;
  const id=Number(el.dataset.id);
  if (!selection.has(id)) select(id);
  actions(e.clientX,e.clientY);
};
window.addEventListener("keydown",e=>{
  if (e.isComposing || e.defaultPrevented) return;
  let key=e.key.toLowerCase();
  // Retain logical Latin shortcuts and use the physical keys on other layouts.
  if (!/^[a-z]$/.test(key) && /^Key[A-Z]$/.test(e.code)) key=e.code.slice(3).toLowerCase();
  if (e.code==="Slash" && !e.shiftKey) key="/";
  if (e.code==="BracketLeft" || e.code==="BracketRight") key=e.code==="BracketLeft"?"[":"]";
  if (key==="escape" && !menu.hidden) { e.preventDefault();dismissMenu();return; }
  if ($("dialog").open) {
    if ($("dialog").classList.contains("viewer")) {
      if (["arrowleft","a"].includes(key)) stepViewer(-1);
      if (["arrowright","d"].includes(key)) stepViewer(1);
    }
    return;
  }
  if (key==="escape" && drag) {
    e.preventDefault();
    closeRing();
    return;
  }
  if (sequence.active()) { sequence.keydown(e,key);return; }
  if (e.ctrlKey && (key==="z" || key==="y") && !drag && !busy && !writing && e.target.tagName!=="INPUT" &&
      (pending.can_undo || pending.can_redo || draftJobs)) {
    e.preventDefault();
    historyStep(key==="z"?"undo":"redo");
    return;
  }
  if (!ring.hidden) {
    if (!menu.hidden) return;
    e.preventDefault();
    if (key==="escape") closeRing();
    else if (!drag && key==="tab") {
      const controls=[...ring.querySelectorAll("button:not(:disabled)")];
      const index=controls.indexOf(document.activeElement);
      controls[(index+(e.shiftKey?-1:1)+controls.length)%controls.length].focus();
    }
    else if (!drag && !e.repeat && (key==="enter" || key===" ") && ring.contains(e.target)) e.target.click();
    else if (!drag && key==="/") searchTags();
    else if (key==="arrowleft" || key==="arrowright") turnPage(key==="arrowright"?1:-1);
    else if (!drag && !e.repeat && /^[1-6]$/.test(key)) {
      const slot=ring.querySelector('[data-target="'+(Number(key)-1)+'"]');
      slot?.focus({preventScroll:true});
      slot?.click();
    }
    return;
  }
  // Keep the pending pointer gesture tied to the original selection.
  if (drag) { e.preventDefault();return; }
  if (key==="f5" || (e.ctrlKey && key==="r")) { e.preventDefault(); if(!busy) $("refresh").click(); return; }
  if (key==="escape" && busy) return $("refresh").click();
  if (busy || !prefs.path) return;
  if (e.ctrlKey && key==="f") { e.preventDefault();menu.hidden=true;$("search").select();return; }
  if (e.ctrlKey && key==="o") { e.preventDefault();menu.hidden=true;$("open").click();return; }
  if (e.ctrlKey && key==="m" && !e.altKey && !e.shiftKey) { e.preventDefault();$("storage").click();return; }
  if (e.ctrlKey && key==="t") { e.preventDefault();$("sorter").click();return; }
  if (e.target.tagName==="INPUT") return;
  if (e.altKey && key==="arrowleft") $("back").click();
  else if (e.altKey && key==="arrowright") $("forward").click();
  else if (sorter && !e.ctrlKey && !e.altKey && !e.metaKey && ["t","s","/"].includes(key)) {
    // With an empty palette, T focuses the search input during this keydown.
    e.preventDefault();
    if (e.repeat) return;
    if (key==="t") openRing();
    else if (key==="s") $("startSequence").click();
    else searchTags();
  }
  else if (key==="f2" && selection.size===1) rename(scan.rows[[...selection][0]]);
  else if (key==="delete" && view.contains(e.target)) removeItems();
  else if (view.contains(e.target) && e.target.tagName!=="BUTTON") {
    if (e.ctrlKey && key==="a") {
      e.preventDefault(); menu.hidden=true;selection=new Set(visibleIds());status();details();
    } else if (key==="enter" && selection.size===1) openRow(scan.rows[[...selection][0]]);
    else if (key.startsWith("arrow") || key==="home" || key==="end") {
      e.preventDefault();
      const ids=visibleIds();
      if (!ids.length) return;
      if (key==="arrowup" || key==="arrowdown") {
        select(verticalNeighbor(focused,key==="arrowup"?-1:1),e);
      } else {
        const at=key==="home"?0:key==="end"?ids.length-1:focused===undefined?0:
          ids.indexOf(focused)+(key==="arrowleft"?-1:1);
        select(ids[Math.min(ids.length-1,Math.max(0,at))],e);
      }
      scrollToFocus();
    }
  }
});

async function start() {
  $("status").textContent="TagExplorer…";
  $("refresh").disabled=true;
  $("settings").disabled=$("theme").disabled=true;
  document.querySelector(".workspace").inert=true;
  // WebView2 can dispatch the module before the native IPC transport is ready.
  for (let n=0;n<200 && !window.__TAURI__?.core?.invoke;n++)
    await new Promise(resolve=>setTimeout(resolve,25));
  try {
    initFrame();
    Object.assign(prefs,await request("startup"));
  } catch (reason) {
    $("status").textContent=t("Startup failed. Press F5 to retry.","Не удалось запустить. Повторите с помощью F5.");
    error(reason);
    return;
  } finally { $("refresh").disabled=false; }
  $("settings").disabled=$("theme").disabled=false;
  document.querySelector(".workspace").inert=false;
  prefs.quality=localStorage.getItem("quality") || "balanced";
  if (!prefs.total) prefs.metadata=localStorage.getItem("tagStorage")==="metadata";
  tiles=localStorage.getItem("view")==="tiles";
  pressed($("togglePreview"),true);
  if (innerWidth<1050) togglePreview();
  appearance();
  setPending({files:prefs.files||[],tags:prefs.tags||[],can_undo:prefs.can_undo,can_redo:prefs.can_redo});
  return openHome();
}

async function openHome() {
  $("notice").hidden=true;
  try {
    await navigate(prefs.path);
  } catch (reason) {
    $("status").textContent=t("Scan failed. Press F5 to retry.","Не удалось открыть папку. Повторите с помощью F5.");
    error(reason);
    return;
  }
  if (prefs.smoke) {
    let passed=false;
    try {
      const id=results.find(id=>scan.rows[id].kind==="image" && scan.rows[id].tags.length);
      const data=await request("preview",{id,size:"tile"});
      passed=!!view.querySelector("[data-id]") && data.url.startsWith("data:image/")
        && getComputedStyle($("sidebar")).borderRadius==="19px"
        && await smokeSorter(id) && await smokeMetadata() && smokeMigrationRecovery();
    } finally { await invoke("smoke_complete",{passed}); }
    return;
  }
  if (scan.pending_migration && !$("dialog").open) {
    showDialog(t("Interrupted rename or tag migration","Прерванное переименование или перенос тегов"),[
      node("p","",t("Check the files to continue or roll back. You can reopen this review from the footer.",
        "Проверьте файлы, чтобы продолжить перенос или откатить изменения. К проверке можно вернуться из нижней панели."))
    ],[button(t("Later","Позже"),()=>modal.close()),primary(t("Check files","Проверить файлы"),reviewMigration)]);
  }
  if (prefs.installed) setTimeout(() => {
    if (!checkedForUpdates && localStorage.getItem("autoUpdates") !== "off")
      checkUpdate().catch(() => {}); // Only manual checks surface network errors.
  },2000);
}

// Exercise both confirmations and a blocked batch without touching any files.
function smokeMigrationRecovery() {
  const ui={node,button,primary,showDialog,close:()=>modal.close(),t};
  const rows=[{folder:scan.path,source:"Тест [Фото].webp",target:"Тест.webp",
    current:"Тест.webp",tags:["Фото"],status:"partial"}];
  const selected=[];
  migrationDialog({rows,direction:"to_metadata"},goal=>selected.push(goal),()=>{},ui);
  if (!$("body").querySelector(".transfer-item")?.textContent.includes("Тест.webp")) return false;
  $("actions").firstElementChild.click();
  if (selected.length || $("actions").children.length!==2) return false;
  $("actions").firstElementChild.click();
  $("actions").lastElementChild.click();
  $("actions").firstElementChild.click();
  $("actions").lastElementChild.click();
  migrationDialog({rows:[{folder:scan.path,error:"conflict",count:2}],direction:"to_names",blocked:true},
    goal=>selected.push(goal),()=>selected.push("retry"),ui);
  if ($("actions").querySelector(".danger") || !$("body").querySelector(".transfer-item .danger")) return false;
  $("actions").lastElementChild.click();
  migrationDialog({rows,direction:"rename"},goal=>selected.push(goal),()=>{},ui);
  if ($("dialogTitle").textContent!==t("Interrupted rename","Прерванное переименование")) return false;
  $("actions").lastElementChild.click();
  modal.close();
  return selected.join(",")==="after,before,retry,after";
}

// Exercise both migration previews and the native metadata index without writes.
async function smokeMetadata() {
  const photo=scan.rows.find(row=>row.name==="Тест [Фото].webp");
  if (!photo || scan.rows.some(row=>row.name===".tagexplorer.json")) return false;
  select(photo.id);
  await review("to_metadata");
  if (!$("body").querySelector(".review-tags mark")?.textContent.includes("Фото") ||
      !$("body").textContent.includes(backupHint(t))) return false;
  modal.close();
  if ($("storage").textContent!==modeName(false,t)) return false;
  const option=key=>$("body").querySelector('[data-storage="'+key+'"]');
  const original=scan;
  $("storage").click();
  if (option("names")?.getAttribute("aria-pressed")!=="true" || !option("metadata").textContent.includes(backupHint(t)) ||
      !option("metadata").querySelector(".move-warning") || option("names").querySelector(".move-warning")) return false;
  option("names").click();
  if (scan!==original || busy || $("dialog").open) return false;
  include.add("Фото");
  exclude.add("other");
  types.add("image");
  $("search").value="Тест";
  await search();
  window.dispatchEvent(new KeyboardEvent("keydown",{key:"ь",code:"KeyM",ctrlKey:true}));
  await option("metadata").onclick();
  for (let i=0;scan.background && !scan.loaded && i<150;i++) await delay(50);
  if ($("storage").textContent!==modeName(true,t) || scan.tags.join("")!=="Тест" ||
      include.size || exclude.size || !types.has("image") || $("search").value!=="Тест" ||
      selection.size!==1 || !selection.has(focused) || scan.rows[focused].name!==photo.name ||
      results.length!==1 || localStorage.getItem("tagStorage")!=="metadata") return false;
  $("settings").click();
  if ($("tagStorage")?.value!=="metadata" || !$("body").querySelector(".move-warning") ||
      !$("body").textContent.includes(backupHint(t))) return false;
  $("tagStorage").value="names";
  $("tagStorage").onchange();
  if ($("body").querySelector(".move-warning")) return false;
  modal.close();
  $("search").value="";
  types.clear();
  include.add("Тест");
  await search();
  if (results.length!==1 || scan.rows[results[0]].name!=="Ярлык.txt") return false;
  select(results[0]);
  await review("to_names");
  if (!$("body").querySelector(".review-name mark") || !$("body").querySelector(".review-tags del")) return false;
  modal.close();
  await draft("add","example");
  $("storage").click();
  if (!option("names")?.disabled || !drafts.files.size) return false;
  await $("actions").lastElementChild.onclick();
  const valid=$("body").querySelector(".review-tags mark")?.textContent.includes("example");
  modal.close();
  await draft("discard");
  if ($("checkMetadata").hidden || scan.metadata_check.issues!==1) return false;
  await checkMetadata();
  if (!$("body").querySelector(".move-warning")) return false;
  const selectMatch=$("body").querySelector(".repair-row select");
  if (!selectMatch || selectMatch.value!=="" || !$("actions").lastElementChild.disabled) return false;
  const removeMissing=$("body").querySelector(".line .link");
  if (!removeMissing) return false;
  removeMissing.click();
  if (selectMatch.value!=="forget" || $("actions").lastElementChild.disabled) return false;
  selectMatch.value="";
  selectMatch.onchange();
  selectMatch.value="pick";
  selectMatch.onchange();
  const target=[...$("body").querySelectorAll(".repair-picker button")].find(b=>b.textContent==="Значок.png");
  if (!target) return false;
  target.click();
  await $("actions").lastElementChild.onclick();
  const repair=$("body").querySelector(".repair-confirm");
  if (!repair || !repair.textContent.includes("Значок.png") || !repair.textContent.includes("Архив")) return false;
  repair.querySelector("input").click();
  if (!$("actions").lastElementChild.disabled) return false;
  modal.close();
  $("storage").click();
  await option("names").onclick();
  return valid && $("storage").textContent===modeName(false,t) && $("checkMetadata").hidden &&
    scan.tags.join("")==="Фото" && localStorage.getItem("tagStorage")==="names" && !include.size;
}

// tools/smoke-desktop.py supplies two different images in a disposable profile.
// Exercise the real keyboard handler and worker without committing any changes.
async function smokeSorter(first) {
  const second=results.find(id=>scan.rows[id].kind==="image" && !scan.rows[id].tags.length);
  if (second===undefined) return false;
  async function until(test) {
    for (let i=0;i<100;i++) {
      if (test()) return;
      await delay(25);
    }
    throw new Error("Sorter smoke test timed out");
  }
  if ($("preview").hidden) togglePreview();
  select(first);
  await until(()=>$("details").querySelector("img"));
  const bounds = el => el.getBoundingClientRect();
  const aligned = () => {
    const main = bounds(document.querySelector("main"));
    return [$("sidebar"), $("preview")].every(p =>
      bounds(p).top === main.top && bounds(p).bottom === main.bottom);
  };
  // At high Windows scaling the normal launch size can exceed the desktop.
  // Allow a CSS pixel for rounding at fractional DPI.
  if (innerWidth>screen.availWidth+1 || innerHeight>screen.availHeight+1) return false;
  if ($("caption").hidden || !aligned() || $("reveal").hidden ||
      bounds($("reveal")).bottom > bounds($("preview")).bottom) return false;
  if (innerWidth >= 830) {
    const original = bounds($("sidebar")).width;
    $("toggleSidebar").click();
    if (bounds($("sidebar")).width >= original || !aligned()) return false;
    $("toggleSidebar").click();
    if (bounds($("sidebar")).width !== original || !aligned()) return false;
  }
  const previous=$("details").querySelector("img").src;
  togglePreview();
  const press=(key,code,ctrlKey=false)=>view.dispatchEvent(
    new KeyboardEvent("keydown",{key,code,ctrlKey,bubbles:true,cancelable:true}));
  // Global shortcuts must work after Ctrl+F. A menu opened on a previous
  // selection cannot stay actionable once the keyboard moves the focus.
  press("f","KeyF",true);
  if (document.activeElement!==$("search")) return false;
  $("search").dispatchEvent(new KeyboardEvent("keydown",{key:"е",code:"KeyT",ctrlKey:true,bubbles:true}));
  if (!sorter) return false;
  actions(10,10);
  if (menu.hidden) return false;
  window.dispatchEvent(new Event("resize"));
  if (!menu.hidden) return false;
  actions(10,10);
  press("ArrowDown","ArrowDown");
  if (!menu.hidden || selection.has(first)) return false;
  rename(scan.rows[first]);
  if ($("dialog").open) return false;
  select(first);
  const item=$("item-"+second);
  item.dispatchEvent(new PointerEvent("pointerdown",{bubbles:true,button:0,buttons:1}));
  press("Escape","Escape");
  window.dispatchEvent(new PointerEvent("pointermove",{clientX:50,buttons:1}));
  if (drag || !ring.hidden || !selection.has(second)) return false;
  press("е","KeyT");
  await until(()=>ring.querySelector("img"));
  const current=ring.querySelector("img");
  if (current.alt!==scan.rows[second].name || current.src===previous) return false;
  await pickTag(ringTags[0]);
  const checked=()=>ring.querySelector('[data-target="0"][aria-pressed=true]');
  if (!checked() || drafts.files.size!==1 || !changes.has(scan.rows[second].path)
      || ring.querySelector("img")!==current) return false;
  press("я","KeyZ",true);
  await until(()=>!drafts.files.size);
  if (ring.hidden || checked()) return false;
  press("н","KeyY",true);
  await until(()=>checked());
  press("1","Digit1");
  await until(()=>!drafts.files.size);
  press("Escape","Escape");
  if (document.activeElement!==view || !await smokeSequence(first,second,press,until)) return false;

  // A keyboard undo may not invalidate a plan while Apply is preparing it.
  await draft("add","smoke");
  const reviewJob=review("draft");
  press("z","KeyZ",true);
  await reviewJob;
  await draftQueue;
  if (!$("dialog").open || !drafts.files.size) return false;
  modal.close();
  await draft("undo");

  // Submit and undo in the same turn, before the first IPC reply.
  openRing();
  press("1","Digit1");
  press("Escape","Escape");
  press("z","KeyZ",true);
  await draftQueue;
  if (drafts.files.size || !tagMatches("ΟΣΑ","ΟΣ") || symbols.circle===tagIcon("").textContent) return false;

  // A late Shift+Enter response must not erase the next text.
  searchTags();
  const field=$("body").querySelector("input");
  field.value="red";
  field.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",shiftKey:true,bubbles:true}));
  if (field.value) return false;
  field.value="blue";
  field.dispatchEvent(new Event("input"));
  await draftQueue;
  if (field.value!=="blue" || !changes.get(scan.rows[second].path)?.tags.includes("red")) return false;
  modal.close();
  await draft("undo");
  select(first,{ctrlKey:true});
  openRing();
  $("search").value=scan.rows[first].name;
  await search();
  if (!ring.hidden || selection.size!==1 || !selection.has(first)) return false;

  // The search dialog can be open even when there was no ring to close.
  $("search").value="";
  await search();
  select(second,{ctrlKey:true});
  searchTags();
  $("search").value=scan.rows[first].name;
  await search();
  if ($("dialog").open || selection.size!==1 || !selection.has(first)) return false;

  // A pending filter must invalidate the regular editor too.
  $("search").value="";
  await search();
  select(second,{ctrlKey:true});
  editTags();
  $("search").value=scan.rows[second].name;
  await search();
  if ($("dialog").open || selection.size!==1 || !selection.has(second)) return false;
  editTags();
  const tag=$("body").querySelector(".chip button");
  tag.dispatchEvent(new MouseEvent("contextmenu",{bubbles:true,cancelable:true,
    clientX:bounds(tag).left,clientY:bounds(tag).top}));
  const dialog=$("dialog");
  if (menu.hidden || menu.parentElement!==dialog || menu.scrollHeight>menu.clientHeight ||
      bounds(menu.lastElementChild).bottom>bounds(dialog).bottom || dialog.scrollHeight>dialog.clientHeight) return false;
  press("Escape","Escape");
  if (!menu.hidden || !dialog.open) return false;
  tag.click();
  $("actions").lastElementChild.click();
  if (!$("body").querySelector(".chip button").disabled) return false;
  await until(()=>$("body").querySelector(".review"));
  modal.close();

  // Filter out the anchor, extend the range, then fold the other group.
  select(first);
  $("search").value=scan.rows[second].name;
  await search();
  select(second,{shiftKey:true});
  $("search").value="";
  await search();
  const plain=groups.find(group=>group.i===1).ids;
  const other=plain.find(id=>id!==second);
  if (other===undefined) return false;
  select(other,{shiftKey:true});
  if (selection.size!==2 || !selection.has(second)) return false;
  view.querySelector(".heading").click();
  if (selection.size!==2) return false;
  view.querySelector(".heading").click();
  setTiles(true);
  select(first);
  press("ArrowDown","ArrowDown");
  if (focused!==plain[0]) return false;
  setTiles(false);

  // An unaccepted scan must not replace the live index or selection.
  const scan_id=++scanSerial;
  const staged=await request("scan",{scan_id,path:scan.path,recursive:false,folders:true,refresh:false});
  if (!staged || staged.revision===scan.revision) return false;
  await request("finish_scan",{scan_id,accept:false});
  await search();
  if (focused!==plain[0] || !results.includes(first)) return false;
  await removeItems();
  if (!$("dialog").open || !$("body").textContent.includes(scan.rows[focused].path)) return false;
  modal.close();

  // Only the latest pending preview may survive a burst of selections.
  togglePreview();
  select(first);
  select(second);
  select(other);
  if (nextPreview) return false;
  await until(()=>!loadingPreview);
  if ($("details").querySelector("img")) return false;
  togglePreview();

  // A cancelled scan must leave the pending name query and original
  // selection coherent. Opening the old preview during that scan is unsafe.
  $("search").value=scan.rows[first].name;
  const filtering=search();
  const scanning=navigate(scan.path,{refresh:true});
  await openRow(scan.rows[first]);
  if ($("dialog").open || !$("details").inert || !$("reveal").inert) return false;
  $("refresh").click();
  await Promise.all([filtering,scanning]);
  if (results.length!==1 || results[0]!==first || $("details").inert || $("reveal").inert) return false;

  // A burst of viewer keys must end on the last requested image.
  $("search").value="";
  await search();
  openRow(scan.rows[first]);
  $("search").value=scan.rows[first].name;
  await search(); // Filtering the list must not shrink the open viewer's sequence.
  for (let i=0;i<11;i++) press("ArrowRight","ArrowRight");
  await until(()=>!loadingFrame && $("body").querySelector("img")?.complete);
  const last=$("body").querySelector("img");
  modal.close();
  return last.alt===scan.rows[second].name && last.naturalWidth>0;
}
// tools/smoke-desktop.py creates a fresh WebView profile, one tagged picture,
// one untagged picture and a text file. No step in this test writes a filename.
async function smokeSequence(first,second,press,until) {
  const tag=scan.rows[first].tags[0], path=scan.rows[second].path;
  const dialog=$("sequence");
  const displayed=()=>dialog.querySelector(".sequence-stage h2")?.textContent;
  const hasTag=()=>changes.get(path)?.tags.includes(tag);
  const third=visibleIds().find(id=>id!==first && id!==second);
  if (third===undefined) return false;
  select(first);
  select(second,{ctrlKey:true});
  openRing();
  if (ring.querySelector(".tag-slot").getAttribute("aria-pressed")!=="mixed") return false;
  press("Tab","Tab");
  if (document.activeElement.dataset.target!=="search") return false;
  press("Escape","Escape");
  press("ы","KeyS");
  if (displayed()!==scan.rows[first].name || dialog.querySelector("progress").max!==2) return false;
  dialog.querySelector(".sequence-finish").click();
  await until(()=>!dialog.childElementCount);
  select(first);
  press("ы","KeyS");
  if (!dialog.open || displayed()!==scan.rows[first].name) return false;
  dialog.querySelectorAll("input")[1].click();
  if (displayed()!==scan.rows[second].name) return false;
  await until(()=>dialog.querySelector("img")?.naturalWidth>0);
  press("/","Slash");
  const input=$("body").querySelector("input");
  input.value=tag.slice(0,2);
  input.dispatchEvent(new Event("input"));
  const pin=$("body").querySelector(".tag-option button[aria-pressed]");
  pin.click();
  if (palette.pins[0]!==tag) return false;
  input.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true,cancelable:true}));
  await until(()=>!$("dialog").open && hasTag());
  if (!dialog.open || changes.get(path).tags.length!==1 || dialog.querySelector(".sequence-count").textContent.slice(-1)!=="1") return false;
  dialog.querySelector(".badge.added button").click();
  await until(()=>!drafts.files.size);
  dialog.querySelectorAll("input")[0].click();
  press("1","Digit1");
  press("1","Digit1");
  await until(()=>displayed()===scan.rows[third].name);
  await draftQueue;
  if (!hasTag()) return false;
  press("ArrowLeft","ArrowLeft");
  if (displayed()!==scan.rows[second].name) return false;
  press(" ","Space");
  if (displayed()!==scan.rows[third].name) return false;
  dialog.querySelector(".sequence-finish").click();
  await until(()=>!dialog.childElementCount);
  if (focused!==third || !hasTag()) return false;
  select(second);
  editTags();
  if (!$("dialog").classList.contains("tag-search") || !$("body").querySelector(".badge.added")) return false;
  modal.close();
  await draft("add","sample",{ids:[third]});
  await review("draft");
  const checks=$("body").querySelectorAll(".review-line input");
  if (checks.length!==2 || !$("body").querySelector("mark")) return false;
  checks[0].click();
  $("body").querySelectorAll(".review-line button")[1].click();
  await until(()=>$("body").querySelectorAll(".review-line").length===1);
  if ($("body").querySelector(".review-line input").checked || !$("actions").lastChild.disabled) return false;
  modal.close();
  await draft("discard");
  palette.pin(tag);
  select(second);
  await draft("add","typo");
  openRing();
  if (!ring.querySelector('[data-tag="typo"]')) return false;
  await historyStep("undo");
  if (ring.querySelector('[data-tag="typo"]')) return false;
  press("Escape","Escape");
  await draft("discard");
  return !drafts.files.size && !pending.can_redo && !pending.can_undo;
}
for (const el of document.querySelectorAll("[data-icon]")) el.prepend(icon(el.dataset.icon));
start();
