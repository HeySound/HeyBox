// Capture the shipped interface. The same loopback fixtures drive the UI tests.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {mkdir} = require("node:fs/promises");
const path = require("node:path");
const assert = require("node:assert/strict");

async function capture(browser, directory, device) {
  const mock = spawn(process.env.PYTHON || ".venv/bin/python", ["-Bu", "-m", "tests.preview_panel"],
    {stdio:["ignore","pipe","inherit"]});
  try {
    const link = (await once(mock.stdout, "data"))[0].toString().trim();
    assert.equal(new URL(link).hostname,"127.0.0.1");
    const errors = [];
    const [w,h,scale] = device || [1040,760,1];
    const phone = w < 720;
    const page = await browser.newPage({viewport:{width:w,height:h}, colorScheme:"light",
      reducedMotion:"reduce", locale:"zh-CN", serviceWorkers:"block", isMobile:phone,
      hasTouch:phone, deviceScaleFactor:scale});
    page.setDefaultTimeout(9000);
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === new URL(link).origin) return route.continue();
      errors.push("unexpected external request");
      return route.abort();
    });
    const el = s => page.locator(s);
    const wait = (selector, text) => el(selector).filter({hasText:text}).waitFor();
    const click = s => el(s).click();
    async function state(mode, title) {
      const r = await page.request.post(link + "/preview", {headers:{"X-HeyBox":"1"},data:{mode}});
      assert.ok(r.ok());
      await click("#refresh");
      await wait("#active",title);
      await el("#refresh:enabled").waitFor();
    }
    async function shot(name) {
      await page.mouse.move(0,0);
      await el("#notice").waitFor({state:"hidden"});
      await page.evaluate(async () => { await document.fonts.ready; window.scrollTo(0,0); });
      assert.ok(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll("dialog[open]")]
        .every(node => node.scrollWidth <= node.clientWidth + 1)));
      const order = ["","music",phone ? "mobile" : "ai","wake","voice","mic","lan","guide"];
      if (device && !order.includes(name)) return;
      const file = device ? "0" + (order.indexOf(name)+1) + "-" + (name || "home") + ".png"
                          : name ? "panel-" + name + ".png" : "panel.png";
      const png = await page.screenshot({path:path.join(directory,file), animations:"disabled",caret:"hide"});
      if (device) {
        assert.equal(png.readUInt32BE(16),w*scale);
        assert.equal(png.readUInt32BE(20),h*scale);
        assert.ok(png.length < 5000000);
      }
      console.log(file);
    }
    await page.goto(link);
    await el("#fields:enabled").waitFor();
    await state("idle","等待唤醒");
    await wait("#deviceInfo","已释放音箱");
    await shot("");
    await click('[data-sheet="wakeSheet"]');
    await shot("wake");
    await click("#wakeSheet .discard.dismiss");
    await click('[data-sheet="voiceSheet"]');
    await el('[name="local_voice"]').selectOption("luchuan");
    await wait("#voiceFallback","陆川在本机合成");
    await shot("voice");
    await click("#voiceSheet .discard.dismiss");
    await state("woken","等待唤醒");
    await click("#help");
    await click("#guide .turns summary");
    await wait("#turnList","随机点歌");
    await shot("guide");
    await click("#guide .dismiss");
    await state("error","启动异常");
    await shot("error");
    await state("idle","等待唤醒");
    await click(phone ? "#mobileToggle" : "#toggle");
    await wait("#status","麦克风已关闭");
    await el("#notice").waitFor({state:"hidden"});
    await page.request.post(link + "/preview",{headers:{"X-HeyBox":"1"},data:{mode:"library"}});
    await click('[data-sheet="musicSheet"]');
    await wait("#musicStatus",/^已绑定$/);
    await click("#libraryTab");
    await click("#musicCheck");
    await wait("#musicSheet .feedback","已解码");
    await shot("music");
    await click("#musicSheet .discard.dismiss");
    if (!device) await page.setViewportSize({width:390,height:844});
    await click("#openSound");
    await wait("#inputMixer","65%");
    await click("#micTest");
    await wait("#soundSheet .feedback","当前档已命中");
    await wait("#micCompare","你好小飞");
    await shot("mic");
    await click("#soundSheet .discard.dismiss");
    await state("idle","等待唤醒");
    await shot("basic-mobile");
    await state("playing","正在播放音乐");
    await shot("mobile");
    await page.emulateMedia({colorScheme:"dark"});
    await state("paused","音乐已暂停");
    await shot("dark");
    if (!device) await page.setViewportSize({width:w,height:h});
    await state("idle","等待唤醒");
    await click("#aiTab");
    await el("[name=chat_url]").fill("http://192.168.1.20:11434/v1");
    await click("#modelSheetTitle");
    await shot("lan");
    await click("#modelSheet .commit");
    await el("#modelSheet").waitFor({state:"hidden"});
    await el('#aiTab[aria-pressed="true"]').waitFor();
    await state("speaking","正在回答");
    await shot("ai");
    assert.deepEqual(errors,[]);
    await page.close();
  } finally {
    mock.kill();
  }
}

(async () => {
  const directory = process.env.SCREENSHOTS || "dist/gallery";
  await mkdir(directory,{recursive:true});
  const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL || undefined,headless:true});
  try {
    if (process.argv.includes("--store")) {
      for (const [layout,size] of Object.entries({
        desktop:[1280,720,1.5], phone:[375,812,2], tablet:[1024,768,1.5625]
      })) await capture(browser,path.join(directory,layout),size);
    } else await capture(browser,directory);
  }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
