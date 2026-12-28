// Run from the repository root with Playwright installed. Local preview only.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const assert = require("node:assert/strict");
const path = require("node:path");

async function exercise(browser, width, height, scheme) {
  const mock = spawn(process.env.PYTHON || ".venv/bin/python", ["-Bu","-m","tests.preview_panel"],
                     {stdio:["ignore","pipe","inherit"]});
  const label = width + "x" + height + "-" + scheme;
  let page;
  try {
    const link = (await once(mock.stdout, "data"))[0].toString().trim();
    const mobile = width < 700;
    page = await browser.newPage({viewport:{width,height}, isMobile:mobile, hasTouch:mobile,
      colorScheme:scheme, locale:"zh-CN", serviceWorkers:"block", reducedMotion:"reduce"});
    page.setDefaultTimeout(7000);
    const errors = [], writes = [];
    let response = null;
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== new URL(link).origin) {
        errors.push("External request");
        return route.abort();
      }
      const name = url.pathname.split("/").at(-1);
      if (req.method() === "POST") writes.push([name, req.postDataJSON()]);
      if (name === "mic-check" && response) {
        return route.fulfill({status:response.error ? 400 : 200, json:response});
      }
      return route.continue();
    });
    const el = s => page.locator(s);
    const click = s => mobile ? el(s).tap() : el(s).click();
    const shot = async name => {
      if (process.env.SCREENSHOTS) await page.screenshot({
        path:path.join(process.env.SCREENSHOTS,label + "-" + name + ".png"), animations:"disabled"});
      const overflow = await page.evaluate(() => [document.documentElement,
        ...document.querySelectorAll("dialog[open],dialog[open] .editor,dialog[open] .dialog-actions")]
        .filter(x => x.scrollWidth > x.clientWidth + 1).map(x => x.className || x.tagName));
      assert.deepEqual(overflow,[]);
    };
    const feedback = "#soundSheet .feedback", close = "#soundSheet .discard.dismiss";
    const wait = (selector, text) => el(selector).filter({hasText:text}).waitFor();
    await page.goto(link);
    await el("#fields:enabled").waitFor();
    await wait("#helptext","先开启麦克风");
    await shot("home");
    await click("#openSound");
    await wait("#inputMixer","65%");
    await wait("#outputMixer","30%");
    await shot("before");
    assert.deepEqual(writes.map(x => x[0]),["sound-info"]);
    await click("#micTest");
    await wait("#micStage","请说唤醒词");
    assert.ok(await el("#speakerCheck").isDisabled());
    await click("#micStop");
    await wait(feedback,"已停止");
    assert.deepEqual(writes.map(x => x[0]),["sound-info","mic-check","mic-cancel"]);
    await click("#micTest");
    await click("#micStop");
    await wait(feedback,"已停止");
    assert.equal(writes.filter(x => x[0] === "mic-cancel").length,2);
    await click("#micTest");
    await wait("#micStage","请说唤醒词");
    await shot("running");
    await wait(feedback,"当前档已命中");
    await wait("#micCompare","你好小飞");
    await shot("after");
    assert.ok(await el("#micTest").isEnabled());
    assert.equal(await el("#voiceLimit").inputValue(),"15");
    await el("#voiceLimit").selectOption("50");
    await wait("#voiceHint","35%");
    await click("#speakerCheck");
    await wait(feedback,"声卡播放指针已前进");
    const voice = writes.filter(x => x[0] === "speaker-check");
    assert.equal(voice.length,1);
    assert.deepEqual(Object.keys(voice[0][1]).sort(),["revision","volume"]);
    assert.equal(voice[0][1].volume,50);
    await click(close);
    assert.ok(await el("#save").isHidden());
    await click("#openSound");
    assert.equal(await el("#voiceLimit").inputValue(),"15");
    assert.ok(await el("#micCompare").isHidden());
    const silent = {peak:0, level:0, ms:8000, rms:0, speech_ms:0, clipped_ms:0, hits:0, boosted_hits:0};
    for (const [patch,text] of [
      [{},"输入全为零"], [{peak:160,rms:4},"输入很弱"], [{peak:1700,rms:220},"明显人声"],
      [{peak:8192,speech_ms:460},"两档均未命中"],
      [{peak:8192,speech_ms:460,boosted_hits:2},"只有增强档命中"],
      [{peak:32768,speech_ms:460,clipped_ms:80,hits:1},"削波"],
      [{error:"麦克风被占用"},"被占用"]]) {
      response = {...silent,...patch};
      await click("#micTest");
      await wait(feedback,text);
      assert.ok(await el("#micTest").isEnabled());
    }
    await click(close);
    await click('[data-sheet="wakeSheet"]');
    await click('[name="wake_boost"]');
    await click("#wakeSheet .commit");
    await wait("#wakeSheetValue","增强");
    await click("#openSound");
    await wait("#micWords","当前使用增强档");
    response = {...silent,peak:16000,boosted_hits:1};
    await click("#micTest");
    await wait(feedback,"当前档已命中");
    await click(close);
    await el("#mic").selectOption("");
    await click("#openSound");
    assert.ok(await el("#micTest").isDisabled());
    await click(close);
    await click("#save");
    await el("#save").waitFor({state:"hidden"});
    await click("#openSound");
    await el("#usePair").waitFor();
    assert.ok(await el("#micTest").isDisabled());
    await click("#usePair");
    assert.ok((await el("#mic").inputValue()).includes("[USB:0]"));
    assert.equal(await el("#mic").inputValue(),await el("#speaker").inputValue());
    assert.ok(await el("#save").isVisible());
    assert.equal(writes.filter(x => x[0] === "save").length,2);
    assert.ok(!writes.some(x => ["start","audio-check","music-check","music-bind"].includes(x[0])));
    await click("#undo");
    await click(mobile ? "#mobileToggle" : "#toggle");
    await wait("#active","等待唤醒");
    await page.request.post(link + "/preview",{headers:{"X-HeyBox":"1"},data:{mode:"woken"}});
    await wait("#status","唤醒 2 次");
    await wait("#deviceInfo","已释放音箱");
    await page.evaluate(() => window.scrollTo(0,0));
    await shot("woken");
    await click("#help");
    await wait("#examples","播放音乐");
    assert.equal(await el("#planned").count(),1);
    assert.ok(await el("#planned").isDisabled());
    assert.equal(await el("#planned").getAttribute("data-sheet"),null);
    await el("#planned").evaluate(node => node.click());
    assert.ok(await el("#guide").isVisible());
    assert.equal(await el("dialog[open]").count(),1);
    await click("#guide .turns summary");
    await wait("#turnList","随机点歌");
    await wait("#turnList","280 ms");
    await wait("#turnList","未收到语音");
    await shot("turns");
    await click("#guide .dismiss");
    await click("#openSound");
    assert.ok(await el("#micTest").isDisabled());
    assert.ok(await el("#speakerCheck").isDisabled());
    await click(close);
    await click(mobile ? "#mobileToggle" : "#toggle");
    await wait("#status","麦克风已关闭");
    assert.equal(await el("#turnList li").count(),0);
    assert.doesNotMatch(await el("#deviceInfo").innerText(),/已释放/);
    assert.doesNotMatch(await el("#status").innerText(),/唤醒/);
    assert.deepEqual(errors,[]);
    console.log("OK",label);
  } finally {
    mock.kill();
    if (page) await page.close();
  }
}
(async () => {
  const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL || undefined,headless:true});
  try {
    for (const size of [[1040,760,"light"],[390,844,"dark"],[320,568,"light"],[820,430,"dark"]])
      await exercise(browser,...size);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
