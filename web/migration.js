// Both directions use the original confirmed selection, including entries
// whose tags were already in the name and never needed a rename.
export function migrationCounts(rows) {
  const counts={done:0,partial:0,pending:0,conflict:0};
  for (const row of rows) {
    if (row.error) counts.conflict+=row.count || 1;
    else counts[row.status || "partial"]++;
  }
  return counts;
}

export function migrationDialog(report,resolve,refresh,ui) {
  const {node,button,primary,showDialog,close,t}=ui;
  const rename=report.direction==="rename";
  const title=rename ? t("Interrupted rename","Прерванное переименование") :
    t("Interrupted tag migration","Прерванный перенос тегов");
  const labels={
    done:t("Completed","Завершено"),partial:t("In progress","Частично"),
    pending:t("Not started","Не начато"),conflict:t("Conflicts","Конфликты"),
  };
  const direction=rename ? t("Rename with metadata tags","Переименование с сохранением метаданных") :
    report.direction==="to_names" ?
    t("Metadata → Names","Метаданные → Имена") : t("Names → Metadata","Имена → Метаданные");
  const counts=migrationCounts(report.rows);
  const summary=node("div","transfer-summary");
  for (const [key,n] of Object.entries(counts)) {
    if (n) summary.append(node(key==="conflict"?"b":"span",key==="conflict"?"danger":"",labels[key]+" · "+n));
  }
  const list=node("div","review");
  for (const row of report.rows) {
    const item=node("section","transfer-item");
    item.append(node("small","",row.folder));
    if (row.source) {
      item.append(node("strong","",row.source));
      if (row.target!==row.source) item.append(node("div","transfer-result","→ "+row.target));
      else item.append(node("div","transfer-result",t("Metadata only","Только метаданные")));
      if (row.tags?.length) item.append(node("div","storage-help",row.tags.map(tag=>"["+tag+"]").join(" ")));
    }
    if (row.error) item.append(node("div","danger",row.error));
    else item.append(node("div","storage-help",labels[row.status || "partial"]+" · "+
      t("Now ","Сейчас ")+row.current));
    list.append(item);
  }
  const help=node("div","storage-help",report.blocked ? t(
    "Reconnect the original drive or restore the affected items, then check again. The journal is retained.",
    "Подключите исходный диск или восстановите изменённые объекты и повторите проверку. Журнал сохранится.") :
    t("Continue finishes the operation. Roll back restores previous names and metadata.",
      "Продолжение завершит операцию. Откат вернёт прежние имена и метаданные."));
  const body=[node("strong","",direction),summary,list,help];
  const open=()=>showDialog(title,body,actions,"wide review-dialog");
  const actions=[button(t("Later","Позже"),close)];
  if (report.blocked) actions.push(primary(t("Check again","Проверить снова"),refresh));
  else {
    actions.unshift(button(t("Roll back…","Откатить…"),()=>{
      showDialog(rename ? t("Roll back this rename?","Откатить переименование?") : t("Roll back this migration?","Откатить перенос?"),[
        node("p","",t("Restore the original names and tags for the entire batch, including completed items.",
          "Вернуть исходные имена и теги для всей выборки, включая уже перенесённые объекты.")),summary,list
      ],[button(t("Back","Назад"),open),button(t("Roll back","Откатить"),()=>resolve("before"),null,"gk-button danger")],
      "wide review-dialog");
    },null,"danger"));
    actions.push(primary(t("Continue","Продолжить"),()=>resolve("after")));
  }
  open();
}
