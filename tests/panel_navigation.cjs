// Keyboard and viewport checks for the packaged interface. No device actions.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const assert = require("node:assert/strict");

const viewports = [
  [320,568,true], [360,780,true], [375,667,true], [390,844,true], [430,932,true], [520,804,true],
  [568,320,true], [667,375,true], [720,920,false], [721,524,false], [768,1024,true], [812,375,true],
  [844,390,true], [915,412,true], [980,500,true], [1024,768,true], [1200,675,false], [1440,900,false]
];

function inspect() {
  const failures = [];
  const check = (ok, what) => { if (!ok) failures.push(what); };
  const modal = document.querySelector("dialog[open]");
  const ids = Array.from(document.querySelectorAll("[id]"), el => el.id);
  check(new Set(ids).size === ids.length,"duplicate id");
  for (const el of (modal || document).querySelectorAll("button,input,select,summary,a[href],textarea")) {
    if (!el.checkVisibility()) continue;
    const rect = el.getBoundingClientRect();
    const key = el.id || el.name || el.className;
    check(rect.left >= -1 && rect.right <= innerWidth + 1, "clipped " + key);
    if (el.matches("button")) check(el.ariaLabel || el.innerText.trim() || el.title, "unnamed " + key);
    if (el.matches("input,select,textarea"))
      check(el.ariaLabel || el.labels.length || el.hasAttribute("aria-labelledby"),"unlabelled " + key);
    for (const attribute of ["aria-controls","aria-describedby","aria-labelledby"]) {
      const value = el.getAttribute(attribute);
      if (value) check(value.split(/\s+/).every(id => document.getElementById(id)),attribute + " " + key);
    }
  }
  if (modal) {
    const bounds = modal.getBoundingClientRect();
    check(bounds.top >= -1 && bounds.bottom <= innerHeight + 1,"dialog outside viewport");
    check(modal.contains(document.activeElement),"focus outside modal");
  }
  for (const el of [document.documentElement, ...document.querySelectorAll(
    "dialog[open], dialog[open] :is(.editor,.dialog-actions,[role=tabpanel])")]) {
    if (el.checkVisibility()) check(el.scrollWidth <= el.clientWidth + 1, "overflow " + (el.id || el.className));
  }
  return failures;
}

async function exercise(page, url, label) {
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(6000);
  await page.route("**/*", route => {
    const req = route.request(), target = new URL(req.url());
    const info = req.method() === "POST" &&
      ["/app/heybox/sound-info","/app/heybox/music-status"].includes(target.pathname);
    if (target.origin === url.origin && (req.method() === "GET" || info)) return route.continue();
    errors.push("unexpected request " + target.pathname);
    return route.abort();
  });
  const verify = async state => assert.deepEqual(await page.evaluate(inspect), [], label + " " + state);
  await page.goto(url.href);
  await page.locator("#refresh:enabled").waitFor();
  await verify("home");
  for (const name of ["help","soundSheet","weatherSheet","wakeSheet","voiceSheet","musicSheet","modelSheet","aiTab"]) {
    const opener = page.locator(name.endsWith("Sheet") ? '[data-sheet="' + name + '"]' : "#" + name);
    await opener.focus();
    await opener.press("Enter");
    await page.locator("dialog[open]").waitFor();
    await verify(name);
    if (name === "musicSheet") {
      await page.locator("#accountTab").press("ArrowRight");
      await verify("library");
      await page.locator("#libraryTab").press("ArrowRight");
      await verify("preview");
    }
    if (name === "aiTab") {
      assert.ok(await page.locator("#audioCheck").isHidden());
      await page.locator("#modelSheet summary").press("Enter");
      assert.equal(await page.getByRole("button",{name:"开始录放和问答自检"}).count(),1);
      await verify("probe");
    }
    await page.keyboard.press("Escape");
    await page.locator("dialog[open]").waitFor({state:"hidden"});
    assert.ok(await opener.evaluate(el => el === document.activeElement), "lost focus at " + name);
  }
  assert.deepEqual(errors,[]);
  console.log("OK",label);
}

(async () => {
  const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL || undefined,headless:true});
  const mock = spawn(process.env.PYTHON || ".venv/bin/python", ["-Bu","-m","tests.preview_panel"],
    {stdio:["ignore","pipe","inherit"]});
  try {
    const url = new URL((await once(mock.stdout,"data"))[0].toString().trim());
    assert.equal(url.hostname,"127.0.0.1");
    for (const [i,[width,height,touch]] of viewports.entries()) {
      const page = await browser.newPage({viewport:{width,height},isMobile:touch,hasTouch:touch,
        colorScheme:i%2 ? "light" : "dark",reducedMotion:"reduce",locale:"zh-CN",serviceWorkers:"block",
        forcedColors:i%7===3 ? "active" : "none",contrast:i%5===2 ? "more" : "no-preference"});
      try { await exercise(page,url,width+"x"+height); }
      finally { await page.close(); }
    }
  } finally {
    mock.kill();
    await browser.close();
  }
})().catch(e => {console.error(e);process.exitCode = 1;});
