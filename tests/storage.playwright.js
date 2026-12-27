// Run against web/ with playwright-cli run-code --filename tests/storage.playwright.js
async page => {
  const app=await page.context().browser().newPage({viewport:{width:1320,height:820}});
  app.setDefaultTimeout(6000);
  const check=(value,reason)=>{ if (!value) throw new Error(reason); };
  const click=selector=>app.locator(selector).click();
  const choose=key=>click('[data-storage="'+key+'"]');
  const ready=()=>app.waitForSelector("#storage:enabled");
  const mode=async key=>{
    await ready();
    check(await app.locator("#storage").innerText()===(key==="names"?"В именах":"В метаданных"),"Wrong footer mode");
    check(await app.evaluate(()=>localStorage.getItem("tagStorage"))===key,"Wrong saved mode");
  };
  const capture=async name=>{
    await app.evaluate(()=>Promise.all(document.getAnimations().map(a=>a.finished)));
    await app.screenshot({path:"output/playwright/storage-"+name+".png"});
  };
  try {
    await app.addInitScript(()=>{
      const path="C:\\Example";
      const live=location.search==="?live";
      if (live) localStorage.setItem("tagStorage","metadata");
      let revision=0, moved=false;
      const original="Отчёт [Работа].pdf", clean="Отчёт.pdf";
      window.requests=[];
      window.__TAURI__={
        window:{getCurrentWindow:()=>({isMaximized:async()=>false})},
        core:{invoke:async(cmd,args)=>{
          if (cmd==="sync_panels") return false;
          if (cmd==="search") return [0];
          if (cmd==="cancel_scan") { window.release(); return; }
          const req=args.request;
          window.requests.push(req);
          switch (req.action) {
            case "startup": return location.search==="?draft" ? {
              path,places:[],version:"Test",warnings:[],language:"en",theme:"light",front:true,
              total:1,metadata:true,files:[{path:path+"\\"+original,tags:["New"]}],
            } : {path,places:[],version:"Test",warnings:[],language:"ru",theme:"dark"};
            case "settings": return {files:[]};
            case "scan": {
              if (window.hold) await new Promise(resolve=>window.release=resolve);
              if (window.offline) return {unavailable:true};
              const tags=req.metadata===moved ? ["Работа"] : [];
              const name=req.live ? "После.txt" : moved ? clean : original;
              return {path,revision:++revision,tags,children:[],crumbs:[],icons:{},background:live && req.background,
                rows:[{id:0,name,path:path+"\\"+name,kind:"document",tags,size:1,modified:0}],
                retained:req.retain.includes(0)?{0:0}:{},pending_migration:!!window.pending,
                warnings:window.pending ? ["test"] : [],
                metadata_check:req.metadata?{issues:1,unavailable:0}:null};
            }
            case "metadata_step": {
              if (window.externalChange) {
                window.externalChange=false;
                return {refresh:true};
              }
              return {updates:[{id:0,tags:[revision===1 ? "До" : "После"]}],icons:{},warnings:[],
                loaded:true,delay:120,metadata_check:{issues:0,unavailable:0}};
            }
            case "finish_scan": return;
            case "review_migration": return {direction:"to_metadata",plan_id:1,rows:[
              {folder:path,source:original,target:clean,current:original,status:"pending",tags:["Работа"]}
            ]};
            case "resolve_migration":
              window.pending=false;
              moved=req.goal==="after";
              return {revision:++revision,files:[]};
            case "review": return {operation:req.mode,plan_id:2,rows:[
              {path:path+"\\"+clean,name:original,before:["Работа"],after:[]}
            ]};
            case "commit":
              moved=false;
              return {revision:++revision,files:[]};
            default: throw new Error("Unexpected request "+req.action);
          }
        }},
      };
    });
    await app.goto(page.url());
    await click("#item-0");
    await click("#storage");
    check(await app.locator('[data-storage="metadata"] .move-warning').isVisible(),"Missing move warning");
    check((await app.locator('[data-storage="metadata"]').innerText()).includes("резервном копировании"),"Missing backup hint");
    check(await app.locator('[data-storage="names"] .move-warning').count()===0,"Move warning in name mode");
    await capture("names");
    await app.keyboard.press("Escape");
    await ready();
    check(await app.evaluate(()=>localStorage.getItem("tagStorage")===null && requests.length===3),"Opening changed storage");
    await app.evaluate(()=>window.hold=true);
    await app.keyboard.press("Control+m");
    await app.keyboard.press("ArrowDown");
    await app.keyboard.press("Enter");
    await app.waitForFunction(()=>window.release && document.querySelector("#storage").disabled);
    await app.keyboard.press("Escape");
    await ready();
    check(await app.evaluate(()=>requests.at(-1).accept===false && !localStorage.getItem("tagStorage")),"Cancelled switch persisted");
    await app.evaluate(()=>{window.hold=false;window.offline=true;});
    await click("#storage");
    await choose("metadata");
    await app.waitForSelector("#notice");
    await ready();
    check(await app.locator("#item-0").getAttribute("aria-selected")==="true","Failed scan lost selection");
    check(await app.evaluate(()=>!localStorage.getItem("tagStorage")),"Failed switch persisted");
    await click("#notice");
    await app.evaluate(()=>window.offline=false);
    await click("#storage");
    await choose("metadata");
    await mode("metadata");
    await click("#notice button");
    await mode("names");
    check(await app.evaluate(()=>requests.every(r=>["startup","scan","finish_scan"].includes(r.action))),
      "Switching requested a write or migration");
    await click("#settings");
    check(await app.locator("#body .move-warning").count()===0,"Unexpected warning in name settings");
    await app.selectOption("#tagStorage","metadata");
    check(await app.locator("#body .move-warning").isVisible(),"Missing warning in metadata settings");
    await click("#actions button");
    await mode("metadata");
    await app.reload();
    await mode("metadata");
    check(await app.evaluate(()=>requests[1].metadata),"Saved mode not used at startup");
    await app.evaluate(()=>window.pending=true);
    await click("#refresh");
    await ready();
    await click("#notice");
    await click("#warning");
    check(await app.locator(".scan-warnings #body").innerText()==="test","Warnings could not be reopened");
    await click("#actions button");
    for (const width of [1320,1100,940,830,720,640]) {
      await app.setViewportSize({width,height:540});
      const fits=await app.locator("footer").evaluate(el=>{
        const buttons=[...el.querySelectorAll("button:not([hidden])")];
        return buttons.every(b=>b.getBoundingClientRect().right<=el.getBoundingClientRect().right &&
          b.scrollWidth<=b.clientWidth+1) && !!el.querySelector("#storage span").offsetWidth;
      });
      check(fits,"Clipped footer at "+width);
    }
    await capture("small");
    await click("#storage");
    await capture("metadata");
    await choose("names");
    await mode("names");
    check(await app.locator("#resumeMigration").isVisible(),"Pending migration lost");
    await click("#notice");
    await click("#resumeMigration");
    await click("#actions button:last-child");
    await app.waitForSelector("#notice button");
    await mode("names");
    await click("#notice button");
    await mode("metadata");
    await click("#item-0");
    await click("#more");
    await app.getByText("Перенести теги в имена…",{exact:true}).click();
    await app.waitForSelector(".review");
    check(await app.evaluate(()=>requests.at(-1).action==="review"),"Migration skipped review");
    await click("#actions button:last-child");
    await app.waitForSelector("#notice button");
    await mode("metadata");
    await click("#notice button");
    await mode("names");
    check(await app.evaluate(()=>requests.filter(r=>["commit","resolve_migration"].includes(r.action)).length===2),
      "Viewing a migration result issued another write");
    await app.goto(page.url()+"?draft");
    await click("#storage");
    check(await app.locator('[data-storage="names"]').isDisabled(),"Draft allowed switching");
    check((await app.locator('[data-storage="metadata"]').innerText()).includes("backing up"),"Missing English backup hint");
    check(await app.locator('[data-storage="names"] .storage-example').innerText()==="[Work] Report.pdf","Incorrect prefix");
    check(await app.locator("#storage").innerText()==="In metadata","Stored preference overrode draft");
    await capture("draft");
    check(await app.locator("#dialog").evaluate(el=>el.scrollHeight<=el.clientHeight+1),"Warning pushes draft action off screen");
    await app.keyboard.press("Escape");
    await click("#settings");
    check(await app.locator("#tagStorage").isDisabled(),"Settings allowed switching with draft");
    await app.goto(page.url()+"?live");
    await app.waitForFunction(()=>document.querySelector("#tags").textContent.includes("До"));
    await app.evaluate(()=>window.externalChange=true);
    await app.waitForFunction(()=>document.querySelector("#item-0")?.textContent.includes("После.txt")
      && document.querySelector("#tags").textContent.includes("После"));
    check(await app.evaluate(()=>requests.filter(r=>r.action==="scan" && r.live).length===1),
      "External change refreshed the wrong number of times");
    await click("#storage");
    await choose("names");
    await mode("names");
    await app.waitForTimeout(350);
    check(await app.evaluate(()=>!requests.some(r=>r.action==="metadata_step" && r.revision>2)),
      "Background polling continued in name mode");
    return "Mode switching, cancellation, unavailable folder, saved setting, compact footer, migration shortcuts, draft and live metadata passed";
  } finally { await app.close(); }
}
