// A tag keeps its position through a rescan, including when a session tag
// first becomes a saved tag. Only explicit pin changes reorder the front.
export class Palette {
  constructor() {
    this.orders = new Map();
    this.pages = new Map();
    this.pins = [];
    try {
      const pins = JSON.parse(localStorage.getItem("sorterPins") || "[]");
      this.pins = [...new Set(pins.filter(s => typeof s === "string" && s.trim()))].slice(0,6);
    } catch { /* Ignore corrupt preferences. */ }
  }
  pin(tag) {
    const next = this.pins.includes(tag) ? this.pins.filter(s => s!==tag) : [...this.pins,tag];
    if (next.length>6) return false;
    localStorage.setItem("sorterPins",JSON.stringify(next));
    this.pins = next;
    this.pages.clear();
    return true;
  }
  order(path,tags,session) {
    const available = new Set([...tags,...session]);
    for (const tag of this.pins) available.delete(tag);
    const rest = (this.orders.get(path)||[]).filter(tag=>available.delete(tag));
    const list = [...this.pins,...rest,...available];
    this.orders.delete(path);
    this.orders.set(path,list);
    if (this.orders.size>64) this.orders.delete(this.orders.keys().next().value);
    return list;
  }
}

const key = text => text.toLowerCase().replaceAll("ς","σ");
export const tagMatches = (tag,text) => key(tag).includes(key(text));

export function suggestions(tags,query) {
  const trimmed = query.trim(), needle = key(trimmed);
  const exact = [], prefix = [], other = [];
  for (const tag of tags) {
    const normalized = key(tag);
    if (tag===trimmed) exact.push(tag);
    else if (normalized.startsWith(needle)) prefix.push(tag);
    else if (normalized.includes(needle)) other.push(tag);
  }
  const matches = [...exact,...prefix,...other];
  return {matches, create:trimmed && !exact.length ? trimmed : ""};
}

export function parentPath(path) {
  const end=Math.max(path.lastIndexOf("\\"),path.lastIndexOf("/"));
  return end===2 && path[1]===":" || end===0 ? path.slice(0,end+1) : path.slice(0,end);
}

// Keep conflicts in review without painting their tags on a replacement file.
export class DraftIndex {
  files = new Map();
  visible = new Map();
  folders = new Map();
  stale = new Set();

  rescan(stale) {
    this.stale = new Set(stale);
    this.visible = new Map(this.files);
    for (const path of this.stale) this.visible.delete(path);
  }
  update(data) {
    if (!data.delta) {
      this.files.clear();
      this.visible.clear();
      this.folders.clear();
    }
    for (const file of data.delta || data.files) {
      const {path,tags} = file;
      const folder = parentPath(path);
      const count = (this.folders.get(folder)||0) - Number(this.files.has(path)) + Number(!!tags.length);
      if (count) this.folders.set(folder,count);
      else this.folders.delete(folder);
      if (tags.length) {
        this.files.set(path,file);
        if (!this.stale.has(path)) this.visible.set(path,file);
      } else {
        this.files.delete(path);
        this.visible.delete(path);
      }
    }
    for (const path of this.stale) if (!this.files.has(path)) this.stale.delete(path);
  }
}

export function tagStates(rows,changes) {
  const byTag = new Map();
  const add = (tag,kind) => {
    if (!byTag.has(tag)) byTag.set(tag,{saved:0,added:0});
    byTag.get(tag)[kind]++;
  };
  for (const row of rows) {
    for (const tag of new Set(row.tags)) add(tag,"saved");
    for (const tag of changes.get(row.path)?.tags || []) add(tag,"added");
  }
  return byTag;
}
