// The queue is a snapshot of the visible order. A new filter or scan closes
// the sequence before row IDs can be reused by another folder.
export function createSequence(dialog,ui,app) {
  const {node,button,label,t}=ui;
  let rows=[], at=0, generation=0, advancing=null, auto, skip, art, position, progress, title, chips,
      slots, prev, next, backPage, forwardPage, pageInfo, undo, redo, status, filename, draftCount;
  const active=()=>dialog.open;
  const row=()=>rows[at];
  const eligible=r=>!skip.checked || (!r.tags.length && !app.additions(r).length);
  function target(step) {
    for (let i=at+step;i>=0 && i<rows.length;i+=step)
      if (step<0 || eligible(rows[i])) return i;
    return -1;
  }
  function feedback(message) {
    status.textContent=message;
  }
  function move(step) {
    const i=target(step);
    if (i>=0) show(i);
    else if (step>0) {
      feedback(t("End of queue. Close to review your draft.","Конец очереди. Закройте просмотр, чтобы проверить черновик."));
    }
  }
  function afterAdd(ticket) {
    if (!active() || ticket!==generation) return;
    if (auto.checked && !app.searchOpen()) {
      const message=status.textContent;
      move(1);
      if (ticket!==generation) feedback(message);
    }
  }
  async function assign(tag) {
    if (!tag || !active() || advancing===generation) return;
    const ticket=generation;
    // A second key during the IPC round trip must not tag the previous file.
    if (auto.checked) advancing=ticket;
    try {
      const result=await app.toggle(tag);
      if (result.affected && !result.removed) afterAdd(ticket);
    } finally {
      if (advancing===ticket) advancing=null;
    }
  }
  function turn(step) {
    app.turn(step);
    refresh();
  }
  function restoreFocus() {
    if (active() && !app.searchOpen() && !dialog.contains(document.activeElement))
      title.focus({preventScroll:true});
  }
  function refresh() {
    if (!active()) return;
    const {tags,page,total}=app.page();
    const focused=document.activeElement;
    const index=slots.contains(focused) ? Number(focused.dataset.index) : -1;
    const chip=chips.contains(focused) ? focused.closest(".added")?.dataset.tag : null;
    slots.replaceChildren();
    for (const [i,tag] of tags.entries()) {
      const slot=app.slot(tag,i,()=>assign(tag));
      slot.dataset.index=String(i);
      slots.append(slot);
    }
    if (!tags.length) slots.append(node("p","sequence-empty",
      t("Create a tag to start. Pin up to six for quick access.","Создайте первый тег. Для быстрого доступа можно закрепить до шести.")));
    pageInfo.textContent=(page+1)+" / "+total;
    backPage.disabled=page===0;
    forwardPage.disabled=page+1>=total;
    chips.replaceChildren(...app.chips(row()));
    if (!chips.childElementCount) chips.append(node("span","",t("Untagged","Без тегов")));
    undo.disabled=!app.canUndo();
    redo.disabled=!app.canRedo();
    prev.disabled=at===0;
    next.disabled=target(1)<0;
    filename.textContent=app.future(row()) || "";
    filename.hidden=!filename.textContent;
    filename.title=filename.textContent;
    draftCount.textContent=t("In draft · ","В черновике · ")+app.count();
    // Rebuilding slots or chips, and disabling the last navigation button,
    // can leave focus on the document. Never disturb a nested search.
    if (app.searchOpen()) return;
    if (index>=0 && tags.length) slots.children[Math.min(index,tags.length-1)].focus();
    if (chip) [...chips.querySelectorAll(".added")].find(el=>el.dataset.tag===chip)?.querySelector("button")?.focus();
    restoreFocus();
  }
  function show(i) {
    at=i;
    generation++;
    if (document.activeElement?.tagName==="INPUT") title.focus({preventScroll:true});
    const current=row();
    app.select(current);
    position.textContent=(at+1)+" / "+rows.length;
    progress.max=rows.length;
    progress.value=at+1;
    title.textContent=current.name;
    title.title=current.path;
    const content=node("div","sequence-image");
    art.replaceChildren(content);
    app.preview(current,content);
    feedback("");
    refresh();
  }
  function option(text,pref) {
    const input=node("input");
    input.type="checkbox";
    input.checked=localStorage.getItem(pref)==="on";
    const wrapper=node("label","line");
    wrapper.append(input,text);
    input.onchange=()=>{
      localStorage.setItem(pref,input.checked?"on":"off");
      title.focus({preventScroll:true});
    };
    return {input,wrapper};
  }
  function open(queue,initial) {
    if (active() || !queue.length) return;
    rows=queue;
    const header=node("div","line sequence-head");
    const name=node("strong","",t("One by one","По одному"));
    name.id="sequenceTitle";
    position=node("span","sequence-position");
    progress=node("progress");
    label(progress,t("Queue progress","Прогресс очереди"));
    header.append(name,position,progress,label(button("",()=>dialog.close(),"close"),t("Close (Esc)","Закрыть (Esc)")));
    const grid=node("div","sequence-grid"), stage=node("div","sequence-stage"), side=node("div","sequence-side");
    title=node("h2","ellipsis");
    title.tabIndex=-1;
    title.setAttribute("aria-live","polite");
    filename=node("p","sequence-future ellipsis");
    art=node("div","sequence-art");
    chips=node("div","chips");
    const nav=node("div","line");
    prev=button(t("Back","Назад"),()=>move(-1),"left","gk-button");
    next=button(t("Next · Space","Далее · Пробел"),()=>move(1),"right","gk-button");
    nav.append(prev,next);
    stage.append(art,title,filename,chips,nav);
    const paging=node("div","line");
    backPage=label(button("",()=>turn(-1),"left"),t("Previous tags","Предыдущие теги"));
    forwardPage=label(button("",()=>turn(1),"right"),t("Next tags","Следующие теги"));
    pageInfo=node("span");
    paging.append(node("strong","",t("Tags","Теги")),node("div","spacer"),backPage,pageInfo,forwardPage);
    slots=node("div","sequence-slots");
    const autoOption=option(t("Advance after adding","Автопереход после добавления"),"sorterAuto");
    const skipOption=option(t("Skip tagged files","Пропускать файлы с тегами"),"sorterSkip");
    auto=autoOption.input; skip=skipOption.input;
    const change=skip.onchange;
    skip.onchange=()=>{
      change();
      if (!eligible(row())) move(1); else refresh();
    };
    side.append(paging,slots,button(t("Find or create","Найти или создать")+"  /",app.search,"search","gk-button"),
      autoOption.wrapper,skipOption.wrapper);
    grid.append(stage,side);
    const bottom=node("div","line sequence-bottom");
    undo=label(button("",()=>app.history("undo"),"undo"),t("Undo (Ctrl+Z)","Отменить (Ctrl+Z)"));
    redo=label(button("",()=>app.history("redo"),"redo"),t("Redo (Ctrl+Y)","Повторить (Ctrl+Y)"));
    status=node("span","sequence-status");
    status.role="status";
    draftCount=node("span","sequence-count");
    const finish=button(t("Done","Готово"),()=>dialog.close(),null,"gk-button sequence-finish");
    finish.dataset.gkVariant="primary";
    bottom.append(undo,redo,status,draftCount,finish);
    dialog.replaceChildren(header,grid,bottom);
    dialog.showModal();
    title.focus({preventScroll:true});
    let start=Math.max(0,rows.indexOf(initial));
    if (!eligible(rows[start])) {
      const index=rows.findIndex((r,i)=>i>=start && eligible(r));
      start=index>=0 ? index : rows.findIndex(eligible);
    }
    show(Math.max(0,start));
    if (start<0) feedback(t("All files have tags.","Все файлы уже с тегами."));
  }
  dialog.onclose=()=>{
    if (active()) return;
    generation++;
    app.restore();
    dialog.replaceChildren();
    rows=[];
  };
  function keydown(e,key) {
    if (key==="escape" || key==="tab") return;
    if (e.ctrlKey && ["z","y"].includes(key)) {
      e.preventDefault();
      app.history(key==="z"?"undo":"redo");
    } else if (!e.altKey && !e.ctrlKey) {
      if (/^[1-6]$/.test(key)) {
        e.preventDefault();
        if (!e.repeat) assign(app.page().tags[Number(key)-1]);
      } else if (key==="/") { e.preventDefault();app.search(); }
      else if (key==="[" || key==="]") { e.preventDefault();turn(key==="["?-1:1); }
      else if (key==="arrowright" || key==="arrowleft" || key===" ") {
        if (key===" " && e.target.tagName==="INPUT") return;
        e.preventDefault();
        move(key==="arrowleft"?-1:1);
      }
    }
  }
  return {open,active,refresh,restoreFocus,feedback,keydown,afterAdd,ticket:()=>generation,
    close:()=>{ if (active()) dialog.close(); }};
}
