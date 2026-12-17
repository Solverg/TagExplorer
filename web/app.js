import { createGlassModal, setAppearance } from "./vendor/glasskit/index.js";
import { icon } from "./icons.js";

const $ = id => document.getElementById(id);
const invoke = (cmd, args) => window.__TAURI__.core.invoke(cmd, args);
const request = (action, args = {}) => invoke("request", {request:{action, revision:scan.revision, ...args}});
const t = (en, ru) => prefs.language === "ru" ? ru : en;
const modal = createGlassModal($("dialog"), {dismissOnBackdrop:true});
const menu = $("menu");
const prefs = {theme:"dark", language:"en", front:false};
let scan = {revision:0, rows:[], tags:[], children:[], icons:{}, crumbs:[]};
let pending = {tags:[], files:[]}, changes = new Map();
let folders = false, recursive = false, tiles = false, sorter = false, all = false, showFilters = false;
let sort = "name", descending = false, busy = false, anchor, focused, searchId = 0;
// Use the page's start time so a reload cannot reuse an earlier scan's ID.
let scanSerial = Math.trunc(performance.timeOrigin * 1000);
let dialogVersion = 0, reviewing = false, writing = false;
let results = [], selection = new Set(), history = [], position = -1;
const include = new Set(), exclude = new Set(), types = new Set(), folded = new Set();
let noticeTimer, warnings = [], mediaId = 0;
const symbols = {heart:"♥", star:"★", circle:"●", diamond:"◆", square:"■", triangle:"▲", plus:"+", check:"✓"};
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
function error(reason) {
  const message = String(reason?.message || reason);
  if ($("dialog").open) {
    $("problem")?.remove();
    const problem = node("p","danger",message);
    problem.id = "problem";
    $("body").prepend(problem);
  } else notice(message);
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
function popup(x, y, controls) {
  const container = $("dialog").open ? $("dialog") : document.body;
  container.append(menu);
  menu.replaceChildren(...controls);
  menu.hidden = false;
  const rect = container.getBoundingClientRect();
  menu.style.left = Math.max(3, Math.min(x - rect.x, rect.width-menu.offsetWidth-5)) + "px";
  menu.style.top = Math.max(3, Math.min(y - rect.y, rect.height-menu.offsetHeight-5)) + "px";
  controls[0]?.focus();
}
menu.onclick = () => menu.hidden = true;
document.addEventListener("pointerdown", e => { if (!menu.contains(e.target)) menu.hidden = true; });
$("close").onclick = () => modal.close();
$("dialog").onclose = () => { menu.hidden = true; document.body.append(menu); $("body").replaceChildren(); };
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
  $("search").placeholder = folders ? t("Search folders","Поиск папок") : t("Search files","Поиск файлов");
}
async function save() {
  appearance();
  const result = await request("settings", {theme:prefs.theme, language:prefs.language, front:prefs.front});
  setPending(result);
  navigation();
  filters();
  layout();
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
    node("label","",t("Language","Язык")), language, node("label","",t("Glass quality","Качество стекла")), quality, row,
    version, onLaunch,
  ], [primary(t("Save","Сохранить"), async () => {
    Object.assign(prefs,{language:language.value, front:front.checked, quality:quality.value});
    localStorage.setItem("quality", quality.value);
    localStorage.setItem("autoUpdates", auto.checked ? "on" : "off");
    modal.close();
    await save();
  })]);
  openSettings();
};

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
  if (pending.files.length) {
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
      const b = button(t("Show more","Показать ещё"),more);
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
  const reset = scan.path !== path || nextFolders !== folders;
  busy = true;
  menu.hidden = true;
  const scan_id = ++scanSerial;
  ++searchId;
  ++mediaId;
  closeRing();
  navigation();
  $("status").textContent = t("Scanning…","Сканирование…");
  $("viewport").inert = true;
  status();
  try {
    const next = await request("scan", {scan_id, path, recursive:nextRecursive, folders:nextFolders, refresh:!!options.refresh});
    if (!next) return;
    folders = nextFolders;
    recursive = nextRecursive;
    if (folders) sorter = false;
    if (reset) {
      include.clear(); exclude.clear(); types.clear(); folded.clear();
      $("search").value = "";
    }
    selection.clear();
    anchor = focused = undefined;
    if (options.position !== undefined) position = options.position;
    else if (history[position] !== next.path) {
      history.splice(position+1);
      position = history.push(next.path)-1;
    }
    scan = next;
    warnings = [...prefs.warnings,...scan.warnings];
    $("warning").hidden = !warnings.length;
    if (warnings.length) notice(warnings.join("\n"));
    $("warning").textContent = "⚠ " + warnings.length;
    thumbnails.clear();
    results = [];
    appearance();
    filters();
    await search(reset);
  } finally {
    busy = false;
    $("viewport").inert = false;
    navigation();
    status();
    loadTiles();
  }
}
$("warning").onclick = () => notice(warnings.join("\n"));
$("open").onclick = async () => navigate(await invoke("pick_folder"));
$("back").onclick = () => navigate(history[position-1],{position:position-1});
$("forward").onclick = () => navigate(history[position+1],{position:position+1});
$("up").onclick = () => navigate(scan.crumbs.at(-2)?.path);
$("refresh").onclick = () => busy ? invoke("cancel_scan",{scanId:scanSerial}) : navigate(scan.path,{refresh:true});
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
  results = ids;
  const visible = new Set(ids);
  selection = new Set([...selection].filter(id => visible.has(id)));
  if (!visible.has(focused)) focused = undefined;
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
      filters(); render(); details();
      if (!$("ring").hidden) drawRing();
    })
  ));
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
    const found = tags.filter(tag=>tag.toLowerCase().includes(input.value.toLowerCase()));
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
new ResizeObserver(layout).observe(view);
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
      if (!folded.delete(i)) folded.add(i);
      selection.clear(); focused=undefined; status(); details(); layout();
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
function scrollToFocus() {
  for (const group of groups) {
    const index = group.ids.indexOf(focused);
    if (index < 0) continue;
    const y=group.top+36+Math.floor(index/cols)*rowHeight;
    if (y<view.scrollTop) view.scrollTop=y;
    else if (y+rowHeight>view.scrollTop+view.clientHeight) view.scrollTop=y+rowHeight-view.clientHeight;
  }
}
function status() {
  const count = selection.size;
  if (!busy) $("status").textContent = t("Showing ","Показано ") + results.length + t(" of "," из ") + scan.rows.length +
    (count ? t("   ·   Selected ","   ·   Выбрано ") + count : "");
  $("edit").disabled = $("more").disabled = !count || busy;
  $("pick").disabled = !count || busy;
  $("apply").disabled = $("undo").disabled = busy || writing || reviewing;
  for (const el of view.querySelectorAll("[data-id]"))
    el.setAttribute("aria-selected",selection.has(Number(el.dataset.id)));
  if (focused !== undefined) view.setAttribute("aria-activedescendant","item-"+focused);
  else view.removeAttribute("aria-activedescendant");
}
function select(id, e={}) {
  if (e.shiftKey && anchor!==undefined) {
    const order=visibleIds();
    const a=order.indexOf(anchor), b=order.indexOf(id);
    if (a>=0 && b>=0) selection=new Set(order.slice(Math.min(a,b),Math.max(a,b)+1));
    else selection=new Set([id]);
  } else {
    anchor=id;
    if (!e.ctrlKey && !e.metaKey) selection.clear();
    if (!selection.delete(id)) selection.add(id);
  }
  focused=id;
  status(); details();
}
async function details() {
  const target=$("details"), serial=++mediaId;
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
  const extra=changes.get(row.path);
  if (extra) target.append(node("p","pending",extra.name));
  target.append(info,button(t("Open location","Показать в папке"),()=>shell(row,true),"open","gk-button"));
  if (media(row)) {
    try {
      const result=await request("preview",{id:row.id,size:"preview"});
      if (serial!==mediaId) return;
      const img=picture(result.url,row.name);
      img.dataset.path=row.path;
      art.replaceChildren(img);
      if (result.duration) field(t("Duration","Длительность"),Math.round(result.duration)+t(" s"," с"));
    } catch (e) { if (serial===mediaId) art.title=String(e); }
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
let viewerId;
async function openRow(row) {
  if (row.kind==="folder") return navigate(row.path);
  if (row.kind!=="image") return shell(row);
  viewerId = row.id;
  const art=node("div","art",t("Loading…","Загрузка…"));
  const next = direction => () => stepViewer(direction);
  showDialog(row.name,[art],[
    button(t("Previous","Назад"),next(-1),"left"), button(t("Next","Далее"),next(1),"right"),
    button(t("Open externally","Открыть в приложении"),()=>shell(row),"open","gk-button"),
  ],"viewer");
  try {
    const data=await request("preview",{id:row.id,size:"full"});
    art.replaceChildren(picture(data.url,row.name));
  } catch (e) { art.textContent=String(e); }
}
function stepViewer(direction) {
  const ids=visibleIds().filter(id=>scan.rows[id].kind==="image");
  const id=ids[(ids.indexOf(viewerId)+direction+ids.length)%ids.length];
  if (id!==undefined && id!==viewerId) openRow(scan.rows[id]);
}
function actions(x,y) {
  if (!selection.size || busy) return;
  const rows=[...selection].map(id=>scan.rows[id]);
  const list=[button(t("Edit tags","Изменить теги"),editTags,"tag")];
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
  const input=textField(t("New name","Новое имя"),row.name);
  const submit=()=>review("rename",{name:input.value});
  input.onkeydown = e => { if (e.key==="Enter") submit(); };
  showDialog(t("Rename","Переименовать"),[input],[primary(t("Continue","Продолжить"),submit)]);
  input.select();
}
function removeItems() {
  if (!selection.size || folders || busy) return;
  const ids=[...selection], revision=scan.revision;
  showDialog(t("Move to Recycle Bin?","Переместить в корзину?"),[
    node("p","",ids.map(id=>scan.rows[id].path).join("\n")),
  ],[button(t("Cancel","Отмена"),()=>modal.close()),button(t("Delete","Удалить"),async e=>{
    e.currentTarget.disabled=true;
    await writeAndRefresh("delete",{ids,revision});
  },"trash","gk-button danger")]);
}
async function writeAndRefresh(action,args) {
  if (writing || busy) return;
  writing=true;
  let result;
  try {
    result=await request(action,args);
  } finally {
    writing=false;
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
      if (result) setPending(result);
      else details();
      filters();
      await navigate(scan.path);
      if (!scan.stale) view.scrollTop=scrollTop;
    }
  }
}
function editTags() {
  if (!selection.size || busy) return;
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
  showDialog(t("Edit tags","Изменить теги")+" · "+selection.size,[row,list],[
    primary(t("Review changes","Проверить изменения"),()=>{
      insert(); return review("tags",{add:[...add],remove:[...remove]});
    }),
  ]);
}
async function review(mode, options={}) {
  if (reviewing || writing || busy) return;
  const source=scan, version=dialogVersion, wasOpen=$("dialog").open;
  const controlsToLock=wasOpen ? [...$("dialog").querySelectorAll("#body input:enabled, #actions button:enabled")] : [];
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
  const {plan_id,rows:plan}=response;
  if (!plan.length) { modal.close(); notice(t("No changes","Нет изменений")); return; }
  const list=node("div","review");
  const checked=new Set();
  const confirm=primary("",async e=>{
    e.currentTarget.disabled=true;
    try {
      await writeAndRefresh("commit",{revision:source.revision,plan_id,checked:[...checked]});
    } finally { refresh(); }
  });
  const refresh=()=>{
    confirm.disabled=writing || !checked.size;
    confirm.textContent=t("Rename","Переименовать")+" ("+checked.size+")";
  };
  plan.forEach(({path,name,error},index)=>{
    const row=node("label");
    const check=node("input");
    check.type="checkbox"; check.checked=!error; check.disabled=!!error;
    if (!error) checked.add(index);
    check.onchange=()=>{ if(!checked.delete(index)) checked.add(index); refresh(); };
    const text=node("div",error?"danger":"",error||name);
    text.prepend(node("small","",path));
    row.append(check,text); list.append(row);
  });
  refresh();
  const controls=[button(t("Cancel","Отмена"),()=>modal.close()),confirm];
  if (mode==="draft") controls.unshift(button(t("Discard draft","Сбросить черновик"),()=>{
    showDialog(t("Discard all pending tags?","Сбросить все изменения тегов?"),[],[
      button(t("Cancel","Отмена"),()=>modal.close()),button(t("Discard","Сбросить"),async()=>{
        await draft("discard");modal.close();
      },"trash","gk-button danger"),
    ]);
  },null,"danger"));
  showDialog(t("Review changes","Проверка изменений"),[list],controls,"wide");
}

function draftBar() {
  const n=pending.files.length;
  $("draft").hidden=!sorter && !n;
  $("pick").hidden=!sorter;
  $("undo").hidden=$("apply").hidden=!n;
  $("apply").textContent=t("Apply","Применить")+" ("+n+")";
  $("hint").textContent=n ? t("Pending files: ","В черновике: ")+n : t("Drag files to tags or press T","Потяните файл к тегу или нажмите T");
}
function setPending(data) {
  pending=data;
  changes=new Map(pending.files.map(file=>[file.path,file]));
  draftBar(); render(); details();
}
async function draft(op,tag="") {
  setPending(await request("draft",{op,ids:[...selection],tag}));
}
$("undo").onclick=()=>draft("undo");
$("apply").onclick=()=>review("draft");
$("showFilters").onclick=()=>{showFilters=!showFilters;filters();};
$("sorter").onclick=()=>{
  if (folders || busy) return;
  sorter=!sorter; showFilters=false; closeRing(); filters(); status(); view.focus();
};
$("pick").onclick=()=>openRing();
const pages=new Map();
const ring=$("ring");
let drag=null, ringTags=[], page=0, center, hot;
function closeRing() {
  ring.hidden=true;
  drag=hot=null;
  ring.replaceChildren();
}
function openRing(x,y) {
  if (!sorter || !selection.size || busy) return;
  ringTags=[...new Set([...scan.tags,...pending.tags])];
  if (!ringTags.length) return searchTags();
  page=Math.min(pages.get(scan.path)||0,Math.ceil(ringTags.length/6)-1);
  const rect=view.getBoundingClientRect();
  center=[Math.max(268,Math.min(innerWidth-268,x??rect.left+rect.width/2)),
    Math.max(220,Math.min(innerHeight-220,y??rect.top+rect.height/2))];
  ring.hidden=false;
  drawRing();
}
function turnPage(step) {
  page=Math.max(0,Math.min(Math.ceil(ringTags.length/6)-1,page+step));
  pages.set(scan.path,page);
  drawRing();
}
function drawRing() {
  hot=null;
  ring.replaceChildren();
  const place=(el,x,y)=>{
    el.style.left=center[0]+x+"px"; el.style.top=center[1]+y+"px";
    ring.append(el);
  };
  const tags=ringTags.slice(page*6,page*6+6);
  tags.forEach((tag,i)=>{
    const angle=i*Math.PI/3;
    const b=button("",()=>pickTag(tag),null,"gk-glass");
    b.dataset.gkMaterial="dense";
    b.dataset.target=String(i);
    b.append(tagIcon(tag),node("span","ellipsis",tag));
    if ([...selection].every(id=>scan.rows[id].tags.includes(tag) || changes.get(scan.rows[id].path)?.tags.includes(tag)))
      b.append(icon("check"));
    b.oncontextmenu=e=>chooseIcon(tag,e);
    place(b,198*Math.sin(angle),-123*Math.cos(angle));
  });
  const art=node("div","art gk-glass");
  const row=scan.rows[[...selection][0]];
  art.append(fileIcon(row));
  if (selection.size>1) art.append(node("strong","",selection.size));
  else if (media(row)) {
    const preview=$("details").querySelector("img");
    const src=preview?.dataset.path===row.path ? preview.src : thumbnails.get(row.id);
    if (src) art.replaceChildren(picture(src,row.name));
    else if (!thumbnails.has(row.id)) loadThumbnail(row).then(url=>{
      if (url && art.isConnected && scan.rows[row.id]===row) art.replaceChildren(picture(url,row.name));
    });
  }
  place(art,0,0);
  const b=button(t("All tags","Все теги"),searchTags,"search","gk-glass");
  b.dataset.target="search";
  place(b,0,185);
  if (ringTags.length>6) {
    const nav=node("div","line gk-glass");
    nav.append(label(button("",()=>turnPage(-1),"left"),t("Previous","Назад")),node("span","",(page+1)+" / "+Math.ceil(ringTags.length/6)),
      label(button("",()=>turnPage(1),"right"),t("Next","Далее")));
    place(nav,0,-184);
  }
}
async function pickTag(tag) {
  if (!tag) return;
  await draft("add",tag);
  if (!ring.hidden) drawRing();
}
function searchTags() {
  closeRing();
  const input=textField(t("Find or create a tag","Найти или создать тег"));
  const list=node("div","chips");
  async function add(tag,stay=false) {
    if (!tag) return;
    await draft("add",tag);
    if (!stay) modal.close();
    else { input.value="";input.oninput();input.focus(); }
  }
  input.oninput=()=>{
    const tags=[...new Set([...scan.tags,...pending.tags])].filter(tag=>tag.toLowerCase().includes(input.value.toLowerCase()));
    list.replaceChildren(...tags.slice(0,200).map(tag=>chip(tag,"",e=>add(tag,e.shiftKey))));
  };
  input.oninput();
  input.onkeydown=e=>{ if(e.key==="Enter") add(input.value.trim(),e.shiftKey); };
  showDialog(t("Add tag","Добавить тег"),[input,list,node("small","",t("Shift+Enter to add another","Shift+Enter, чтобы добавить ещё"))],[
    primary(t("Add","Добавить"),()=>add(input.value.trim())),
  ]);
}
ring.onwheel=e=>{e.preventDefault();turnPage(Math.sign(e.deltaY));};
ring.onclick=e=>{if(e.target===ring)closeRing();};
function itemAt(e) { return e.target.closest("[data-id]"); }
view.onpointerdown=e=>{
  const el=itemAt(e);
  if (!el || e.button!==0 || busy) return;
  const id=Number(el.dataset.id);
  if (!selection.has(id) || e.ctrlKey || e.shiftKey) select(id,e);
  else if (!sorter) select(id);
  if (sorter && selection.has(id)) drag={x:e.clientX,y:e.clientY,id};
};
window.addEventListener("pointermove",e=>{
  if (drag && ring.hidden && Math.hypot(e.clientX-drag.x,e.clientY-drag.y)>6) openRing(drag.x,drag.y);
  if (ring.hidden) return;
  hot?.classList.remove("hot");
  hot=document.elementFromPoint(e.clientX,e.clientY)?.closest("#ring [data-target]");
  hot?.classList.add("hot");
});
window.addEventListener("pointerup",e=>{
  if (!drag || e.button!==0) return;
  if (ring.hidden) {
    if (!e.ctrlKey && !e.shiftKey) select(drag.id);
    drag=null;
    return;
  }
  const target=hot?.dataset.target;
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
  const key=e.key.toLowerCase();
  if (key==="escape" && !menu.hidden) { e.preventDefault();menu.hidden=true;return; }
  if ($("dialog").open) {
    if ($("dialog").classList.contains("viewer")) {
      if (["arrowleft","a"].includes(key)) stepViewer(-1);
      if (["arrowright","d"].includes(key)) stepViewer(1);
    }
    return;
  }
  if (e.ctrlKey && key==="z" && !drag && !busy && !writing && e.target.tagName!=="INPUT" && pending.files.length) {
    e.preventDefault();
    draft("undo").then(()=>{ if (!ring.hidden) drawRing(); });
    return;
  }
  if (!ring.hidden) {
    e.preventDefault();
    if (key==="escape") closeRing();
    else if (!drag && key==="/") searchTags();
    else if (key==="arrowleft" || key==="arrowright") turnPage(key==="arrowright"?1:-1);
    else if (!drag && !e.repeat && /^[1-6]$/.test(key)) pickTag(ringTags[page*6+Number(key)-1]);
    return;
  }
  if (key==="f5" || (e.ctrlKey && key==="r")) { e.preventDefault(); if(!busy) $("refresh").click(); return; }
  if (key==="escape" && busy) return $("refresh").click();
  if (busy) return;
  if (e.ctrlKey && key==="f") { e.preventDefault();$("search").select();return; }
  if (e.target.tagName==="INPUT") return;
  if (e.ctrlKey && key==="o") { e.preventDefault();$("open").click(); }
  else if (e.ctrlKey && key==="t") { e.preventDefault();$("sorter").click(); }
  else if (e.altKey && key==="arrowleft") $("back").click();
  else if (e.altKey && key==="arrowright") $("forward").click();
  else if (key==="t" && !e.repeat) openRing();
  else if (key==="f2" && selection.size===1) rename(scan.rows[[...selection][0]]);
  else if (key==="delete" && view.contains(e.target)) removeItems();
  else if (view.contains(e.target) && e.target.tagName!=="BUTTON") {
    if (e.ctrlKey && key==="a") {
      e.preventDefault(); selection=new Set(visibleIds());status();details();
    } else if (key==="enter" && selection.size===1) openRow(scan.rows[[...selection][0]]);
    else if (key.startsWith("arrow") || key==="home" || key==="end") {
      e.preventDefault();
      const ids=visibleIds();
      if (!ids.length) return;
      const delta={arrowup:-cols,arrowdown:cols,arrowleft:-1,arrowright:1};
      const at=key==="home"?0:key==="end"?ids.length-1:focused===undefined?0:ids.indexOf(focused)+delta[key];
      select(ids[Math.min(ids.length-1,Math.max(0,at))],e);
      scrollToFocus();
    }
  }
});

async function start() {
  for (const el of document.querySelectorAll("[data-icon]")) el.prepend(icon(el.dataset.icon));
  $("status").textContent="TagExplorer…";
  // WebView2 can dispatch the module before the native IPC transport is ready.
  for (let n=0;n<200 && !window.__TAURI__?.core?.invoke;n++)
    await new Promise(resolve=>setTimeout(resolve,25));
  Object.assign(prefs,await request("startup"));
  prefs.quality=localStorage.getItem("quality") || "balanced";
  tiles=localStorage.getItem("view")==="tiles";
  pressed($("togglePreview"),true);
  if (innerWidth<1050) togglePreview();
  appearance();
  setPending({files:prefs.files||[],tags:prefs.tags||[]});
  await navigate(prefs.path);
  if (prefs.smoke) {
    let passed=false;
    try {
      const id=results.find(id=>scan.rows[id].kind==="image" && scan.rows[id].tags.length);
      const data=await request("preview",{id,size:"tile"});
      passed=!!view.querySelector("[data-id]") && data.url.startsWith("data:image/")
        && getComputedStyle($("sidebar")).borderRadius==="19px"
        && await smokeSorter(id);
    } finally { await invoke("smoke_complete",{passed}); }
    return;
  }
  if (prefs.installed) setTimeout(() => {
    if (!checkedForUpdates && localStorage.getItem("autoUpdates") !== "off")
      checkUpdate().catch(() => {}); // Only manual checks surface network errors.
  },2000);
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
  const previous=$("details").querySelector("img").src;
  togglePreview();
  $("sorter").click();
  select(second);
  openRing();
  await until(()=>ring.querySelector("img"));
  const current=ring.querySelector("img");
  if (current.alt!==scan.rows[second].name || current.src===previous) return false;
  await pickTag(ringTags[0]);
  const checked=()=>ring.querySelector('[data-target="0"] svg');
  if (!checked() || pending.files.length!==1 || pending.files[0].path!==scan.rows[second].path) return false;
  window.dispatchEvent(new KeyboardEvent("keydown",{key:"z",ctrlKey:true}));
  await until(()=>!pending.files.length);
  return !ring.hidden && !checked();
}
start();
