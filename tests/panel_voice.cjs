// Local, synthetic preview only. No connection to fnOS or the audio devices.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const path = require("node:path");

async function exercise(browser, width, height, colorScheme) {
  const child = spawn(process.env.PYTHON || ".venv/bin/python", ["-Bu", "-m", "tests.preview_panel"],
                      {stdio: ["ignore","pipe","inherit"]});
  const mobile = width < 700;
  const page = await browser.newPage({viewport: {width,height}, isMobile:mobile, hasTouch:mobile,
    colorScheme, locale:"zh-CN", serviceWorkers:"block", reducedMotion:"reduce"});
  page.setDefaultTimeout(7000);
  try {
    const link = (await once(child.stdout, "data"))[0].toString().trim();
    const errors = [], writes = [];
    let missing = false;
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== new URL(link).origin) {
        errors.push("Unexpected origin");
        return route.abort();
      }
      if (req.method() === "POST") writes.push(url.pathname.split("/").at(-1));
      if (missing && url.pathname.endsWith("/settings")) {
        const res = await route.fetch();
        const data = await res.json();
        return route.fulfill({response:res, json:{...data, mili_available:false}});
      }
      return route.continue();
    });
    const el = s => page.locator(s);
    const tap = s => mobile ? el(s).tap() : el(s).click();
    const open = async () => {
      await el("#fields:enabled").waitFor();
      await tap('[data-sheet="voiceSheet"]');
      await el("#voiceSheet[open]").waitFor();
    };
    const wait = (s,t) => el(s).filter({hasText:t}).waitFor();
    const voice = el('[name="local_voice"]');
    const apply = async () => {
      await tap("#voiceSheet .commit");
      await el("#voiceSheet").waitFor({state:"hidden"});
    };
    await page.goto(link);
    await open();
    assert.equal(await voice.inputValue(),"vits");
    await voice.selectOption("luchuan");
    await wait("#voiceFallback","本机合成");
    await tap('[name="aec"]');
    await wait("#voiceFallback","当前使用原声");
    await tap('[name="duplex"]');
    await wait("#voiceFallback","本机合成");
    await tap('[name="duplex"]');
    await tap('[name="aec"]');
    await tap('[name="local_tts"]');
    assert.ok(await voice.isHidden());
    await wait("#voicePrivacy","合成服务会收到");
    assert.doesNotMatch(await el("#voicePrivacy").innerText(),/识别服务/);
    await tap('[name="local_tts"]');
    assert.ok(await el("#voicePrivacy").isHidden());
    assert.equal(await voice.inputValue(),"luchuan");
    await tap("#voiceCheck");
    await wait("#voiceSheet .feedback", "陆川 · 24 kHz");
    await wait("#voiceSheet .feedback", "未播放，未保存设置");
    assert.deepEqual(writes, ["voice-check"]);
    await el("#voiceCheck").scrollIntoViewIfNeeded();
    assert.ok(await el("#voiceCheck").evaluate(button => {
      const rect = button.getBoundingClientRect();
      const bounds = button.closest(".editor").getBoundingClientRect();
      return rect.bottom <= bounds.bottom + 1 && rect.top >= bounds.top - 1;
    }));
    await page.waitForTimeout(400); // Let the browser clear its native tap highlight before screenshots.
    assert.deepEqual(await page.locator("#voiceSheet, #voiceSheet .editor, #voiceSheet .dialog-actions")
      .evaluateAll(nodes => nodes.filter(n => n.scrollWidth>n.clientWidth+1).map(n => n.className)), []);
    if (process.env.SCREENSHOTS) await page.screenshot({
      path:path.join(process.env.SCREENSHOTS, [width,height,colorScheme,"voice.png"].join("-")),animations:"disabled"});
    await apply();
    await page.reload();
    await wait("#voiceSheetValue","陆川");
    await tap("#openSound");
    await wait("#voiceHint","陆川试听");
    await tap("#soundSheet .discard.dismiss");
    missing = true;
    await page.reload();
    await open();
    await wait("#voiceFallback","缺少");
    assert.ok(await el("#voiceCheck").isDisabled());
    await voice.selectOption("vits");
    await apply();
    await page.reload();
    await open();
    assert.ok(await voice.isHidden());
    assert.deepEqual(writes,["voice-check","save","sound-info","save"]);
    assert.deepEqual(errors,[]);
    console.log("OK",width,height,colorScheme);
  } finally {
    await page.close();
    child.kill();
  }
}

(async () => {
  const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL, headless:true});
  try {
    for (const size of [[1040,760,"light"],[390,844,"dark"],[320,568,"light"],[820,430,"dark"]])
      await exercise(browser,...size);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
