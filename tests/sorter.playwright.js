// Run against web/ with playwright-cli run-code --filename tests/sorter.playwright.js
async page => {
  const app=await page.context().browser().newPage({viewport:{width:1320,height:820}});
  app.setDefaultTimeout(5000);
  const check=(ok,message)=>{ if (!ok) throw new Error(message); };
  const press=key=>app.keyboard.press(key);
  // Only Windows can translate the physical keys using its active layout.
  // Exercise the browser handlers with the resulting Russian key/code pairs.
  const russian=(key,code)=>app.locator(":focus").dispatchEvent("keydown",{key,code,bubbles:true,cancelable:true});
  const focused=selector=>app.locator(selector).evaluate(el=>el.contains(document.activeElement));
  const visible=async selector=>{
    check(await app.locator(selector).count(),"Missing controls: "+selector);
    const clipped=await app.locator(selector).evaluateAll(elements=>elements.filter(el=>{
      const r=el.getBoundingClientRect();
      return !r.width || r.left<0 || r.top<0 || r.right>innerWidth || r.bottom>innerHeight ||
        !el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
    }).map(el=>el.title || el.textContent));
    check(!clipped.length,"Clipped controls: "+clipped.join(", "));
  };
  const settled=()=>app.evaluate(async()=>{
    await Promise.all(document.getAnimations().filter(a=>a.animationName==="gk-enter").map(a=>a.finished));
  });
  try {
    await app.addInitScript(()=>{
      const path="C:\\Example";
      const tags=location.search ? Array.from({length:7},(_,i)=>i+"Щ".repeat(210)) : [];
      const rows=Array.from({length:12},(_,id)=>({id,name:id+".txt",path:path+"\\"+id+".txt",
        kind:"document",tags:[],size:1,modified:0}));
      const files=tags.length ? rows.map(row=>({path:row.path,tags:["тест","длинное имя ".repeat(6),"альбом","цвет","море"],
        name:row.id+" [тест].txt"})) : [];
      window.drops=[];
      localStorage.setItem("clickThrough","on");
      window.__TAURI__={
        window:{getCurrentWindow:()=>({isMaximized:async()=>false})},
        core:{invoke:async(cmd,args)=>{
          if (cmd==="sync_panels") { window.layout=args.layout;return false; }
          if (cmd==="search") return rows.map(row=>row.id);
          const req=args.request;
          switch(req.action) {
            case "startup": return {path,places:[],warnings:[],language:"ru",theme:"dark",files,can_undo:!!files.length};
            case "scan": return {path,rows,tags,revision:1,children:[],crumbs:[],warnings:[],icons:{}};
            case "finish_scan": return;
            case "review": return {plan_id:1,rows:files};
            case "draft":
              window.drops.push(req.tag);
              return {files,can_undo:true,affected:1};
            default: throw new Error("Unexpected request: "+req.action);
          }
        }},
      };
    });
    const start=async url=>{
      await app.goto(url);
      await app.locator("#item-0").click();
      await press("Control+t");
      await app.locator("#draft").waitFor();
    };
    await start(page.url());
    await press("t");
    const field=app.locator(".tag-search input");
    check(await field.inputValue()==="","T typed into the new-tag input");
    await app.keyboard.type("ts/[] 123456");
    check(await field.inputValue()==="ts/[] 123456","Shortcuts consumed typed text");
    await press("Escape");
    await start(page.url()+"?tags");
    const cdp=await app.context().newCDPSession(app);
    for (const deviceScaleFactor of [1,1.25,1.5,2]) {
      await cdp.send("Emulation.setDeviceMetricsOverride",{width:640,height:540,deviceScaleFactor,mobile:false});
      await app.waitForFunction(dpr=>innerWidth===640 && devicePixelRatio===dpr &&
        window.layout?.through && window.layout.panels[0][2]===Math.round(document.querySelector("header").getBoundingClientRect().right*dpr),
        deviceScaleFactor);
      await visible("#draft button:not([hidden]),.toolbar button");
      await russian("е","KeyT");
      await visible("#ring button");
      const first=app.locator('#ring [data-target="0"]');
      await first.click({button:"right"});
      await visible("#menu button");
      await press("Escape");
      check(await focused('#ring [data-target="0"]'),"Escape lost the ring button");
      await press("Escape");
      await russian("ы","KeyS");
      await settled();
      // The list of draft chips scrolls independently of the fixed controls.
      await visible("#sequence button:not(.badge button),#sequence input");
      check(await app.locator(".sequence-side").evaluate(el=>el.scrollHeight<=el.clientHeight),
        "Long names pushed search and options off screen");
      await press("Tab");
      await russian("ъ","BracketRight");
      check(await app.locator(".sequence-slots button").count()===1,"Russian ] did not change page");
      check(await focused(".sequence-stage .added:first-child button"),"Tag paging lost the focused chip");
      await visible(".sequence-stage .added:first-child button");
      await russian("х","BracketLeft");
      check(await app.locator(".sequence-slots button").count()===6,"Russian [ did not change page");
      const slots=app.locator(".sequence-slots button");
      await slots.last().focus();
      await press("]");
      check(await focused(".sequence-slots button"),"Short final page lost keyboard focus");
      await press("[");
      await slots.first().click({button:"right"});
      await press("Escape");
      check(await focused(".sequence-slots button:first-child"),"Escape lost the sequence button");
      await russian(".","Slash");
      await settled();
      await visible("#actions button,#body input");
      await press("ArrowDown");
      await press("Shift+Enter");
      await app.waitForFunction(()=>document.querySelector(".tag-feedback")?.textContent);
      await visible("#actions button,#body input");
      check(await focused(".tag-search input"),"Draft refresh stole the search focus");
      await press("Escape");
      await app.waitForFunction(()=>document.querySelector("#sequence").contains(document.activeElement));
      await press("Escape");
      await app.waitForFunction(()=>document.activeElement.id==="viewport");
      await app.locator("#apply").click();
      await app.locator(".review-dialog").waitFor();
      await settled();
      await visible("#actions button,.review-tools button");
      await press("Escape");
      await app.waitForFunction(()=>document.activeElement.matches("#viewport,#apply"));
    }
    // Simulate a release without a final pointermove, then use the browser mouse.
    const drag=async()=>{
      const item=await app.locator("#item-0").boundingBox();
      await app.mouse.move(item.x+20,item.y+12);
      await app.mouse.down();
      await app.mouse.move(item.x+35,item.y+12);
      await app.locator('#ring [data-target="1"]').hover();
    };
    await app.evaluate(()=>{ window.drops=[]; });
    await drag();
    await app.evaluate(()=>window.dispatchEvent(new PointerEvent("pointerup",{clientX:1,clientY:1,button:0})));
    await app.mouse.up();
    check(await app.evaluate(()=>!window.drops.length),"Release outside used a stale hover target");
    await drag();
    const expected=await app.locator("#ring .hot").getAttribute("data-tag");
    await app.mouse.up();
    await app.waitForFunction(tag=>window.drops.length===1 && window.drops[0]===tag,expected);
    return "Sorter focus, long names, dialogs and drag targets passed";
  } finally {
    await app.close();
  }
}
