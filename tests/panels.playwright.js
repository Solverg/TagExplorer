// Serve web/ on localhost, open its URL in a fresh Chromium playwright-cli
// session, then run: playwright-cli run-code --filename tests/panels.playwright.js
async page => {
  const app = await page.context().browser().newPage({viewport:{width:1320,height:820}});
  const check = (ok, message) => { if (!ok) throw new Error(message); };
  const waitForGeometry = ratio => app.waitForFunction(expected => {
    const scale = devicePixelRatio;
    const elements = [...document.querySelectorAll("header,.workspace > .gk-glass")];
    const actual = [...window.layout.panels];
    if (window.layout.maximize) {
      elements.push(document.querySelector("#maximize"));
      actual.push(window.layout.maximize);
    }
    return (!expected || scale===expected) && elements.every((el,i) => {
      const r = el.getBoundingClientRect();
      const radius = parseFloat(getComputedStyle(el).borderTopLeftRadius);
      return [r.left,r.top,r.right,r.bottom,radius].every((v,j) => actual[i][j]===Math.round(v*scale));
    });
  }, ratio, {timeout:3000});
  const resize = async (width,height) => {
    await app.setViewportSize({width,height});
    await waitForGeometry();
  };
  const waitForFrame = through => app.waitForFunction(expected => {
    const last = window.layout;
    return last?.through === expected && !!last.maximize === expected;
  }, through, {timeout:3000});
  try {
    // Let startup time out before the transport becomes available.
    await app.goto(page.url());
    await app.getByText("Startup failed.", {exact:false}).waitFor({timeout:12000});
    await app.evaluate(() => {
      localStorage.setItem("clickThrough","on");
      const path = "C:\\Example";
      const tags = ["One","Two","Three","Four","Five","Six","Seven"];
      const rows = [{id:0,name:"example.txt",path:path+"\\example.txt",kind:"document",tags,size:1,modified:0}];
      window.__TAURI__ = {
        window:{getCurrentWindow:()=>({isMaximized:async()=>false})},
        core:{invoke:async (cmd,args) => {
          if (cmd==="sync_panels") {
            window.layout = args.layout;
            return args.layout.blur;
          }
          if (cmd==="search") return [0];
          switch (args.request.action) {
            case "startup": return {path,places:[],warnings:[],language:"en",theme:"dark"};
            case "scan": return {path,rows,tags,revision:1,children:[],crumbs:[],warnings:[],icons:{}};
            case "finish_scan": return;
            default: throw new Error("Unexpected request: "+args.request.action);
          }
        }},
      };
    });
    await app.keyboard.press("F5");
    await app.locator(".item").waitFor({timeout:3000});
    check(await app.locator("#caption").isVisible(), "F5 did not restore the caption");
    await waitForFrame(true);

    // Change only the pixel ratio, including a return to the original monitor.
    const cdp = await app.context().newCDPSession(app);
    for (const deviceScaleFactor of [1.25,1.5,1.75,1]) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {width:1320,height:820,deviceScaleFactor,mobile:false});
      await waitForGeometry(deviceScaleFactor);
    }
    await cdp.send("Emulation.clearDeviceMetricsOverride");
    await resize(1320,820);

    await app.locator(".item").click({button:"right",position:{x:680,y:18}});
    await waitForFrame(false);
    await resize(640,560);
    await waitForFrame(true);
    check(await app.locator("#menu").isHidden(), "Menu still open after resize");
    await resize(1320,820);
    await app.locator("#sorter").click();
    await app.locator("#pick").click();
    await waitForFrame(false);
    const ringCenter = () => app.locator("#ring .art").evaluate(el => {
      const r = el.getBoundingClientRect();
      return [Math.round(r.x+r.width/2),Math.round(r.y+r.height/2)];
    });
    for (const [width,height] of [[640,560],[1536,920]]) {
      await resize(width,height);
      await app.waitForFunction(() => {
        const controls = [...document.querySelectorAll("#ring > *")];
        return controls.length===9 && controls.every(el => {
          const r = el.getBoundingClientRect();
          return r.width && r.left>=0 && r.top>=0 && r.right<=innerWidth && r.bottom<=innerHeight;
        });
      }, null, {timeout:3000});
      const [x,y] = await ringCenter();
      await app.keyboard.press("Escape");
      await app.locator("#pick").click();
      const [openedX,openedY] = await ringCenter();
      check(x===openedX && y===openedY, "Ring used the old list bounds after resize");
    }
    await app.keyboard.press("Escape");
    await waitForFrame(true);
    await resize(640,560);
    await app.locator("#edit").click();
    await app.locator("#body .chip").first().click({button:"right"});
    await waitForFrame(false);
    check(await app.locator("#dialog").evaluate(dialog => {
      const buttons = [...dialog.querySelectorAll("#menu button")];
      return dialog.scrollHeight===dialog.clientHeight && buttons.length===9 && buttons.every(el => {
        const r = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
      });
    }), "Some tag icons are clipped");
    await app.keyboard.press("Escape");
    check(await app.locator("#dialog").isVisible(), "Escape dismissed the editor");
    await app.keyboard.press("Escape");
    await waitForFrame(true);
    return "Frame retry, DPI transitions, menu, sorter and tag icons passed";
  } finally {
    await app.close();
  }
}
