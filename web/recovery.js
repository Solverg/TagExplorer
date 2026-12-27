import { moveWarning } from "./storage.js";

// A match is a suggestion. Only an explicit choice crosses the worker boundary.
export function repairChoices(values) {
  const choices = [], used = new Set();
  let duplicate = false;
  values.forEach((value,row)=>{
    if (!value) return;
    if (value==="keep" || value==="forget") choices.push({row,action:value});
    else {
      const target=Number(value);
      if (used.has(target)) duplicate=true;
      used.add(target);
      choices.push({row,action:"bind",target});
    }
  });
  return {choices,duplicate};
}

function entry(ui,name,tags,detail) {
  const {node,t}=ui;
  const text=node("div","repair-entry");
  const labels=node("div","review-tags");
  labels.append(node("span","",t("Tags","Теги")));
  for (const tag of tags) labels.append(node("span","",tag));
  text.append(node("small","",detail),node("strong","",name),labels);
  return text;
}

export function inspectionDialog(report,folder,prepare,ui) {
  const {node,button,primary,label,t,showDialog,close}=ui;
  const {rows,candidates}=report;
  const title=t("Check metadata","Проверка метаданных");
  const list=node("div","review");
  const summary=node("div","review-summary");
  summary.role="status";
  const controls=[];
  const values=()=>repairChoices(controls.map(el=>el.value));
  const next=primary("",()=>prepare(values().choices));
  const refresh=()=>{
    const {choices,duplicate}=values();
    next.disabled=duplicate || !choices.length;
    next.textContent=t("Review","Проверить изменения")+" ("+choices.length+")";
    summary.classList.toggle("danger",duplicate);
    summary.textContent=duplicate ?
      t("Choose a different destination for each entry.","Выберите отдельный объект для каждой записи.") :
      t("Skipped","Пропущено")+" · "+(rows.length-choices.length);
  };
  const help=node("div","storage-help",t(
    "Only this folder is checked. Choose where each set of tags belongs. Removing an entry only removes its tags.",
    "Проверяется только эта папка. Выберите объект для каждой записи. Удаление записи затронет только её теги."));
  const body=[node("strong","repair-path",folder),help,list,summary];
  const missing=row=>row.status==="missing" || row.status==="archived";
  if (rows.some(row=>row.kind==="file" && missing(row))) help.append(moveWarning(node,t));
  if (report.incomplete) body.splice(2,0,node("div","danger",t(
    "Some items could not be checked.","Часть объектов проверить не удалось.")));
  const open=()=>showDialog(title,body,[button(t("Cancel","Отмена"),close),next],"wide review-dialog");
  const status={
    legacy:t("Older record · name only","Старая запись · только имя"),
    copy:t("Copied collection · confirm here","Копия коллекции · подтвердите привязку"),
    kind:t("File and folder types differ","Изменился тип объекта"),
    missing:t("Not found","Объект не найден"),
    archived:t("Not found · tags saved for recovery","Нет в папке · теги сохранены для восстановления"),
    replaced:t("Changed or replaced","Изменён или заменён"),
    unavailable:t("Cannot verify","Не удалось проверить"),
  };
  const kind=k=>k==="folder" ? t("Folder","Папка") : t("File","Файл");

  function pick(row,select) {
    const search=node("input","gk-input");
    search.placeholder=t("Filter by name","Поиск по имени");
    const result=node("div","review repair-picker");
    const render=()=>{
      const query=search.value.toLowerCase();
      result.replaceChildren();
      for (let i=0;i<candidates.length;i++) {
        const child=candidates[i];
        if (child.kind!==row.kind || !child.name.toLowerCase().includes(query)) continue;
        if (result.childElementCount===100) {
          result.append(node("small","",t("Type more to narrow the list.","Уточните поиск по имени.")));
          break;
        }
        result.append(button(child.name,()=>{
          if (![...select.options].some(option=>option.value===String(i)))
            select.add(new Option("→ "+child.name,String(i)));
          select.value=String(i);
          select.onchange();
          open();
          select.focus();
        },child.kind));
      }
      if (!result.childElementCount) result.append(node("small","",t(
        "No untagged items of this type found.","Нет подходящих объектов без записи в метаданных.")));
    };
    search.oninput=render;
    render();
    showDialog(t("Choose a new match","Выбор новой привязки"),
      [node("strong","repair-path",row.name),search,result],
      [button(t("Back","Назад"),open)],"wide review-dialog");
  }

  for (const row of rows) {
    const line=node("section","repair-row");
    const text=entry(ui,row.name,row.tags,kind(row.kind)+" · "+status[row.status]);
    const select=label(node("select","gk-input"),row.name);
    controls.push(select);
    select.add(new Option(t("Skip","Пропустить"),""));
    if (["legacy","copy","replaced"].includes(row.status))
      select.add(new Option(t("Keep tags here","Оставить теги здесь"),"keep"));
    if (row.status!=="unavailable") {
      if (row.matches.length) {
        const reason=row.reason==="id" ? t("Same file ID","Совпадает ID") :
          t("Same size and content sample","Совпадают размер и фрагменты файла");
        const links=row.matches.some(i=>row.kind==="file" && candidates[i].links>1);
        const count=row.match_count>row.matches.length ?
          t("First 10 of ","Первые 10 из ")+row.match_count : row.match_count;
        text.append(node("div","repair-hint",reason+" · "+count));
        if (links) text.append(node("small","",t("Multiple hard links. Verify the name.",
          "Несколько жёстких ссылок. Проверьте имя.")));
        for (const id of row.matches)
          select.add(new Option("→ "+candidates[id].name,String(id)));
      }
      select.add(new Option(t("Choose in this folder…","Выбрать в этой папке…"),"pick"));
      select.add(new Option(t("Remove tag entry","Удалить запись о тегах"),"forget"));
    }
    select.disabled=row.status==="unavailable";
    select.onchange=()=>{
      if (select.value==="pick") {
        select.value=select.dataset.previous || "";
        return pick(row,select);
      }
      select.dataset.previous=select.value;
      select.classList.toggle("danger",select.value==="forget");
      refresh();
    };
    line.append(text,select);
    list.append(line);
  }
  const tools=node("div","line");
  if (rows.some(missing) && !report.incomplete) {
    tools.append(button(t("Mark missing entries for removal","Отметить отсутствующие для удаления"),()=>{
      rows.forEach((row,i)=>{
        if (!controls[i].value && missing(row)) {
          controls[i].value="forget";
          controls[i].dataset.previous="forget";
          controls[i].classList.add("danger");
        }
      });
      refresh();
    },null,"link"));
  }
  if (rows.some(row=>row.status==="copy" || row.status==="legacy")) {
    const bind=button(t("Confirm copied and older entries","Подтвердить копии и старые записи"),()=>{
      rows.forEach((row,i)=>{
        if (!controls[i].value && (row.status==="copy" || row.status==="legacy")) {
          controls[i].value=controls[i].dataset.previous="keep";
        }
      });
      refresh();
    },null,"link");
    tools.append(bind);
  }
  if (tools.childElementCount) body.splice(body.indexOf(list),0,tools);
  refresh();
  open();
}

export function confirmRepairs(plan,commit,ui) {
  const {node,t,button,primary,showDialog,close}=ui;
  const checked=new Set();
  const list=node("div","review");
  const confirm=primary("",()=>commit([...checked]));
  const refresh=()=>{
    confirm.disabled=!checked.size;
    confirm.textContent=t("Apply","Применить")+" ("+checked.size+")";
  };
  plan.rows.forEach(({name,tags,target},i)=>{
    const row=node("label","repair-confirm");
    const check=node("input");
    check.type="checkbox";
    check.checked=true;
    checked.add(i);
    check.onchange=()=>{
      if (check.checked) checked.add(i); else checked.delete(i);
      refresh();
    };
    const text=entry(ui,name,tags,target===null ? t("Remove tag entry","Удалить запись о тегах") :
      target===name ? t("Keep tags here","Оставить теги здесь") : t("Reassign tags","Перенести привязку"));
    if (target===null) text.querySelector("small").classList.add("danger");
    else if (target!==name) text.append(node("div","repair-hint","→ "+target));
    row.append(check,text);
    list.append(row);
  });
  refresh();
  showDialog(t("Review metadata changes","Проверка изменений метаданных"),[
    node("div","storage-help",t("Only .tagexplorer.json will change. Files and folders stay in place.",
      "Изменится только .tagexplorer.json. Файлы и папки останутся на месте.")),list
  ],[button(t("Cancel","Отмена"),close),confirm],"wide review-dialog");
}
