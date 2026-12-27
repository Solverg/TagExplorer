import { parentPath } from "./sorter.js";
import { backupHint } from "./storage.js";

function highlightedName(element,name,added) {
  let start=0;
  for (const match of name.matchAll(/\[([^\[\]]+)\]/g)) {
    if (!added?.includes(match[1])) continue;
    const mark=document.createElement("mark");
    mark.textContent=match[0];
    element.append(name.slice(start,match.index),mark);
    start=match.index+match[0].length;
  }
  element.append(name.slice(start));
}

// Row indices belong to the worker's plan, independent of visual grouping.
export function reviewList({plan,folder,files,checked,selectedPaths,confirm,drop,operation="rename",ui}) {
  const {node,button,label,t}=ui;
  const migrate=operation==="to_metadata" || operation==="to_names";
  const action=migrate ? t("Move","Перенести") : operation==="metadata" ?
    t("Save","Сохранить") : t("Rename","Переименовать");
  const list=node("div","review");
  const summary=node("div","review-summary");
  summary.role="status";
  const toolbar=node("div","review-tools line");
  const groups=new Map(), checks=new Map(), conflicts=[];
  const refresh=()=>{
    confirm.disabled=!checked.size;
    confirm.textContent=action+" ("+checked.size+")";
    summary.textContent=t("Selected ","Выбрано ")+checked.size+" / "+plan.length+
      (files ? t("  ·  Left in draft ","  ·  Останется в черновике ")+(plan.length-checked.size) : "");
    for (const {toggle,ids} of groups.values()) {
      const n=ids.filter(i=>checked.has(i)).length;
      toggle.checked=!!n && n===ids.length;
      toggle.indeterminate=!!n && n!==ids.length;
      toggle.disabled=!ids.length;
    }
    if (remove) remove.disabled=!checked.size;
  };
  const set=(ids,on)=>{
    for (const id of ids) {
      if (on) checked.add(id); else checked.delete(id);
      checks.get(id).checked=on;
    }
    refresh();
  };
  const remove=files && button(t("Remove selected from draft","Убрать выбранные из черновика"),
    ()=>drop([...checked]),null,"link");
  for (const [index,{path,name,error,before,after}] of plan.entries()) {
    const folderName=parentPath(path);
    if (!groups.has(folderName)) {
      const group=node("section","review-folder");
      const head=node("label","review-heading");
      const toggle=node("input"), ids=[];
      toggle.type="checkbox";
      toggle.onchange=()=>set(ids,toggle.checked);
      head.append(toggle,node("span","",folderName));
      group.append(head);
      groups.set(folderName,{group,toggle,ids});
      if (folderName===folder) list.prepend(group); else list.append(group);
    }
    const {group,ids}=groups.get(folderName);
    const line=node("div","review-line");
    const row=node("label");
    const check=node("input");
    check.type="checkbox";
    check.checked=!error && (!selectedPaths || selectedPaths.has(path));
    check.disabled=!!error;
    if (error) conflicts.push(index);
    else {
      if (check.checked) checked.add(index);
      checks.set(index,check);
      ids.push(index);
    }
    check.onchange=()=>set([index],check.checked);
    const text=node("div",error?"danger":"");
    const oldName=path.slice(Math.max(path.lastIndexOf("/"),path.lastIndexOf("\\"))+1);
    text.append(node("small","",oldName));
    text.title=path;
    if (error) text.append(error);
    else if (after) {
      if (name!==oldName) {
        const destination=node("div","review-name","→ ");
        highlightedName(destination,name,before);
        text.append(destination);
      }
      const tags=node("div","review-tags");
      tags.append(node("span","",t("Metadata","Метаданные")));
      const saved=new Set(before), next=new Set(after);
      for (const tag of before) if (!next.has(tag)) tags.append(node("del","","− "+tag));
      for (const tag of after) tags.append(saved.has(tag) ? node("span","",tag) : node("mark","","+ "+tag));
      if (!after.length) tags.append(node("span","",t("→ empty","→ пусто")));
      text.append(tags);
    }
    else highlightedName(text,name,files?.get(path)?.tags);
    row.append(check,text);
    line.append(row);
    if (files) line.append(label(button("",()=>drop([index]),"close"),
      t("Remove from draft","Убрать из черновика")+" · "+oldName));
    group.append(line);
  }
  toolbar.append(button(t("Select all","Выбрать всё"),()=>set(checks.keys(),true),null,"link"),
    button(t("Clear selection","Снять выбор"),()=>set(checks.keys(),false),null,"link"));
  if (groups.size>1 && groups.has(folder)) toolbar.append(button(t("This folder only","Только эта папка"),()=>{
    set(checks.keys(),false);
    set(groups.get(folder).ids,true);
  },null,"link"));
  if (remove) toolbar.append(remove);
  if (files && conflicts.length>1) toolbar.append(button(
    t("Remove conflicts from draft","Убрать конфликты из черновика")+" ("+conflicts.length+")",
    ()=>drop(conflicts),null,"link"));
  refresh();
  const body=[toolbar,list,summary];
  if (migrate) body.unshift(node("div","storage-help",operation==="to_metadata" ?
    t("Remove tags from names and merge them with tags in each folder’s .tagexplorer.json.",
      "Теги исчезнут из имён и добавятся к уже сохранённым тегам в .tagexplorer.json каждой папки.")+" "+backupHint(t) :
    t("Merge metadata into names, then clear the corresponding entries in .tagexplorer.json.",
      "Теги из метаданных добавятся к тегам в именах. Затем соответствующие записи в .tagexplorer.json удалятся.")));
  return {body,refresh};
}
