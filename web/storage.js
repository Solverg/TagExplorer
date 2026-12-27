import { icon } from "./icons.js";

export const modeName = (metadata,t) => metadata ? t("In metadata","В метаданных") : t("In names","В именах");

export const backupHint = t => t(
  "When moving or backing up a collection, include the hidden .tagexplorer.json file from each folder.",
  "При переносе или резервном копировании коллекции сохраняйте скрытый файл .tagexplorer.json из каждой папки.");

export const modeDescription = (metadata,t) => metadata ?
  t("Names stay unchanged. Tags are stored as plain text. ",
    "Имена не меняются. Теги хранятся открытым текстом. ")+backupHint(t) :
  t("Editing tags renames files and folders.", "При редактировании тегов меняются имена файлов и папок.");

export const switchHint = t => t("Switching modes does not move tags.","Переключение режима не переносит теги.");
export const draftHint = t => t("Apply or discard the draft to switch modes.",
  "Чтобы сменить режим, примените или сбросьте черновик.");

export function moveWarning(node,t) {
  const warning=node("span","move-warning",t(
    "Moving a file to another folder leaves its tags in the original folder. Searching by those tags won’t find the file.",
    "Если переместить файл в другую папку, его теги останутся в исходной. Поиск по этим тегам больше не найдёт файл."));
  warning.prepend(icon("warning"));
  return warning;
}

// Only a successfully accepted scan can supply the new row IDs. Keep the
// user's selection order, even when the sort order or grouping changes.
export function restoreSelection(retained,selection,anchor,focused) {
  const kept=new Set();
  for (const id of selection) {
    const next=retained?.[id];
    if (next!==undefined) kept.add(next);
  }
  return {selection:kept,anchor:retained?.[anchor],focused:retained?.[focused]};
}

export function storageDialog({metadata,front,draftCount,filtered,choose,reviewDraft},{node,button,showDialog,t}) {
  const intro=node("p","",t("Choose which tags to show and edit across all folders.",
    "Выберите, какие теги показывать и редактировать во всех папках."));
  const modes=node("div","storage-options");
  const name=t("Report","Отчёт"), tag=t("[Work]","[Работа]");
  for (const value of [false,true]) {
    const active=metadata===value;
    const option=button("",()=>choose(value),value?"document":"file","storage-option");
    option.dataset.storage=value?"metadata":"names";
    option.setAttribute("aria-pressed",active);
    option.disabled=!active && !!draftCount;
    const content=node("span","storage-text");
    const heading=node("strong","",modeName(value,t));
    if (active) heading.append(node("small","",t("Active","Выбрано")));
    const example=node("span","storage-example");
    if (value) example.append(name+".pdf  ·  ",node("span","",t("Tag “Work”","Тег «Работа»")));
    else if (front) example.append(node("span","",tag)," "+name+".pdf");
    else example.append(name+" ",node("span","",tag),".pdf");
    content.append(heading,node("span","storage-help",modeDescription(value,t)),example);
    if (value) content.append(moveWarning(node,t));
    option.append(content,icon(active?"check":"right"));
    modes.append(option);
  }
  modes.onkeydown=event=>{
    if (!["ArrowUp","ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    (event.key==="ArrowUp" ? modes.firstElementChild : modes.lastElementChild).focus();
  };
  const help=node("div","storage-group");
  help.append(node("b","",switchHint(t)));
  if (filtered && !draftCount) help.append(node("span","storage-help",
    t("Tag filters will reset. Search and file types stay the same.",
      "Фильтры по тегам сбросятся. Поиск и типы файлов сохранятся.")));
  help.append(node("span","storage-help",draftCount ? draftHint(t) :
    t("To move tags, select items and open Actions (…).",
      "Для переноса выделите элементы и откройте «Действия» (…).")));
  const actions=draftCount ? [button(t("Review draft","Проверить черновик")+" ("+draftCount+")",
    reviewDraft,"list","gk-button")] : [];
  showDialog(t("Tag storage","Хранение тегов"),[intro,modes,help],actions,"storage-dialog");
  modes.querySelector('[aria-pressed="true"]').focus({preventScroll:true});
}
