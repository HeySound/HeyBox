// Run with Node and Playwright. All actions go to the in-memory loopback fixture.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const assert = require("node:assert/strict");
const path = require("node:path");

async function exercise(browser, width, height, touch, colorScheme, networkChecks) {
  const mock = spawn(process.env.PYTHON || ".venv/bin/python", ["-Bu", "-m", "tests.preview_panel"],
    {stdio:["ignore","pipe","inherit"]});
  const label = [width,height,touch ? "touch" : "mouse",colorScheme].join("-");
  let page;
  try {
    const link = (await once(mock.stdout, "data"))[0].toString().trim();
    assert.equal(new URL(link).hostname, "127.0.0.1");
    page = await browser.newPage({viewport:{width,height},isMobile:touch,hasTouch:touch,colorScheme,
      reducedMotion:"reduce",locale:"zh-CN",serviceWorkers:"block"});
    page.setDefaultTimeout(7000);
    const mobile = width <= 720 || (touch && width <= 980 && height <= 500);
    const power = mobile ? "#mobileToggle" : "#toggle";
    const el = selector => page.locator(selector);
    const wait = (selector, text) => el(selector).filter({hasText:text}).waitFor();
    const click = selector => touch ? el(selector).tap() : el(selector).click();
    const shot = async name => {
      const wrong = await page.evaluate(() => [document.documentElement,
        ...document.querySelectorAll("dialog[open],dialog[open] .editor,#applybar")]
        .filter(x => x.scrollWidth > x.clientWidth + 1).map(x => x.id || x.className || x.tagName));
      assert.deepEqual(wrong,[],name);
      if (process.env.SCREENSHOTS) await page.screenshot({path:path.join(process.env.SCREENSHOTS,
        label + "-" + name + ".png"),animations:"disabled",caret:"hide"});
    };
    const write = async (route,data) => {
      const r = await page.request.post(link + "/" + route, {headers:{"X-HeyBox":"1"}, data});
      assert.ok(r.ok(), "Fixture " + route);
      return r.json();
    };
    const errors = [], writes = [];
    let offline = networkChecks, settingsOffline = false, failedTurn = false;
    let devices = "ok", loseStart = false, stateReads = 0, audioReads = 0;
    let releaseRefresh;
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== new URL(link).origin) {
        errors.push("unwanted external request");
        return route.abort();
      }
      const name = url.pathname.split("/").at(-1);
      if (req.method() === "POST") writes.push([name,req.postDataJSON()]);
      if (name === "state") {
        stateReads++;
        if (offline) return route.fulfill({contentType:"text/html",body:"<h1>重新登录</h1>"});
        if (releaseRefresh) await releaseRefresh;
        if (failedTurn) {
          const response = await route.fetch();
          const state = await response.json();
          state.turns = [{number:12,route:"随机点歌",result:"音乐处理失败",prefix_ms:480,
            capture_ms:8400,finish_ms:20,total_ms:103600}];
          return route.fulfill({json:state});
        }
      }
      if (name === "settings" && settingsOffline) return route.abort();
      if (name === "devices") {
        audioReads++;
        if (devices === "error") return route.abort();
        if (devices === "missing") return route.fulfill({json:{mic:["其他麦克风"],speaker:["其他音箱"]}});
      }
      if (name === "start" && loseStart) {
        await route.fetch();
        offline = true;
        return route.abort();
      }
      if (name === "music-check") return route.fulfill({json:{found:true, searched:true, decoded:true,
        seconds:3,played:false,retried:true,retry_stage:"list",
        timings_ms:{session:10,list:8100,search:51,download:101,decode:3}}});
      return route.continue();
    });
    const refresh = async () => {
      await click("#refresh");
      await el("#refresh:enabled").waitFor();
    };
    await page.goto(link);
    if (networkChecks) {
      await wait("#status","状态未知");
      assert.ok(await el(power).isDisabled());
      assert.equal(audioReads,0);
      // A second panel may have started recording. Settings can be unreachable
      // while the independent state and stop routes are still responsive.
      await write("preview", {mode:"idle"});
      settingsOffline = true;
      offline = false;
      await wait(power,"请求关麦");
      assert.equal(audioReads,0);
      await click(power);
      await wait("#status","麦克风已关闭");
      assert.deepEqual(writes.map(w => w[0]), ["stop"]);
      writes.length = 0;
      settingsOffline = false;
      await refresh();
    }
    await el("#fields:enabled").waitFor();
    await wait("#micValue","USB 会议麦克风");
    await el("#speaker:enabled").waitFor();
    assert.ok(audioReads > 0);
    assert.ok(!(await el("#micValue").innerText()).includes("未检测到"));
    if (networkChecks) {
      devices = "error";
      await refresh();
      assert.ok(await el("#mic").isDisabled());
      await wait("#deviceInfo","读取失败");
      assert.equal(await el("#micValue").innerText(),"USB 会议麦克风");
      assert.ok(await el("#network").isEnabled());
      devices = "missing";
      await refresh();
      await wait("#micValue","未检测到");
      await wait("#deviceInfo","未连接");
      assert.equal(await el("#mic").inputValue(),"USB 会议麦克风");
      devices = "ok";
      await refresh();
      assert.equal(await el("#micValue").innerText(),"USB 会议麦克风");
      assert.ok(await el("#deviceInfo.warning").count() === 0);
      assert.deepEqual(writes,[]);
    }
    // A start response can disappear after the server started the microphone.
    // The only permitted follow-up from an uncertain state is stop, never a retry.
    if (networkChecks) {
      loseStart = true;
      await click(power);
      await wait(power,"请求关麦");
      await click(power);
      await wait("#status","麦克风已关闭");
      assert.deepEqual(writes.map(w => w[0]),["start","stop"]);
      loseStart = false;
      offline = false;
      await refresh();
    }
    await click(power);
    await wait("#active","等待唤醒");
    const start = writes.findLast(w => w[0] === "start")[1];
    assert.equal(typeof start.revision,"string");
    assert.ok(Number.isInteger(start.stops));
    await shot("idle");
    failedTurn = true;
    await refresh();
    await click("#help");
    await click("#guide .turns summary");
    await wait("#turnList","曲库检查");
    assert.equal(await el("#turnList .turn-result.attention").count(),1);
    assert.equal(await el("#turnList dd").count(),4);
    await shot("diagnosis");
    await click("#guide .dismiss");
    failedTurn = false;
    assert.equal(await el("#volume").getAttribute("aria-valuetext"), "35%");
    await el("#volume").press("ArrowRight");
    await wait("#level","36%");
    assert.ok(await el(power).isEnabled());
    assert.ok(await el(power).isVisible());
    await shot("draft");
    if (mobile) {
      const bar = await el("#applybar").boundingBox();
      assert.ok(bar.y > 0 && bar.y+bar.height <= height, "floating toolbar in viewport");
      assert.ok(bar.height <= 118,"mobile toolbar wraps excessively: " + bar.height);
    }
    if (networkChecks) {
      // Explicit stop must stay available even while a stale refresh is in flight.
      let done;
      releaseRefresh = new Promise(resolve => {done = resolve;});
      await click("#refresh");
      await el("#refresh:disabled").waitFor();
      try {
        await click(power);
        await wait("#status","麦克风已关闭");
      } finally {
        done();
        releaseRefresh = null;
      }
      await el("#refresh:enabled").waitFor();
    } else {
      await click(power);
      await wait("#status","麦克风已关闭");
    }
    await wait("#level","36%");
    assert.equal(writes.filter(w => w[0] === "save").length,0);
    await click("#undo");
    await wait("#level","35%");
    // Reading how the acoustic test works never starts a recording.
    for (let i=0; i<2; i++) {
      await click("#aiTab");
      await el("#audioProbe summary").waitFor();
      assert.ok(await el("#audioCheck").isHidden());
      await click("#audioProbe summary");
      assert.ok(await el("#audioCheck").isVisible());
      assert.ok(await el("#audioCheck").isDisabled());
      await click("#modelSheet .discard.dismiss");
    }
    await write("preview",{mode:"library"});
    await click('[data-sheet="musicSheet"]');
    await wait("#musicStatus",/^已绑定$/);
    await shot("account");
    await el("#accountTab").press("ArrowRight");
    await el("#libraryTab[aria-selected=true]").waitFor();
    await click("#musicCheck");
    await wait("#libraryStages","取列表 · 已重试");
    await wait("#libraryTotal","8.27 秒");
    await wait("#musicSheet .feedback","未播放声音");
    await shot("library");
    await click("#previewTab");
    await el("#previewSpeaker").selectOption("USB 音箱");
    assert.ok(await el("#musicPreview").isEnabled());
    assert.ok(await el("#musicSheet .commit").isHidden());
    await shot("preview");
    await el("#previewTab").press("Home");
    await el("#accountTab[aria-selected=true]").waitFor();
    await click("#musicSheet .discard.dismiss");
    assert.deepEqual(writes.filter(w=>w[0]==="music-check"),[["music-check",{}]]);
    assert.ok(!writes.some(w=>["mic-check","music-tone","music-bind","audio-check","speaker-check"].includes(w[0])));
    if (networkChecks) {
      await el("#volume").press("ArrowLeft");
      await wait("#level","34%");
      await write("save",{volume:56});
      await wait("#undo","重新载入");
      assert.ok(await el("#save").isDisabled());
      assert.equal(await el("#volume").inputValue(),"34");
      await click("#undo");
      await wait("#level","56%");
      assert.ok(await el("#save").isHidden());
      await click('[data-sheet="wakeSheet"]');
      await write("save",{volume:29});
      await wait("#wakeSheet .feedback","其他窗口");
      await click("#wakeSheet .discard.dismiss");
      await wait("#level","29%");
      assert.equal(writes.filter(w => w[0] === "save").length,0);
      assert.ok(stateReads >= 4);
    }
    assert.deepEqual(errors,[]);
    console.log("OK",label,networkChecks ? "recovery + races" : "toolbar + tabs");
  } finally {
    if (page) await page.close();
    mock.kill();
  }
}
(async () => {
  const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL || undefined,headless:true});
  try {
    for (const spec of [[320,568,true,"dark",true],[375,812,true,"light",false],
      [844,390,true,"dark",false],[721,640,false,"light",false],
      [1040,760,false,"light",true],[1024,768,true,"dark",false]]) await exercise(browser,...spec);
  } finally { await browser.close(); }
})().catch(e => {console.error(e);process.exitCode = 1;});
