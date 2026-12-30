"use strict";
const $ = id => document.getElementById(id);
const form = $("settings");
const field = key => form.elements.namedItem(key);
const secretKeys = new Set(["music_password"]);
let running = false, busy = false, ready = false, dirty = false, stopping = false;
let saved, revision, current, snapshot, conflict = false;
const available = {mic: [], speaker: [], network: {}};
const discovery = {audio:"pending", network:"pending", retryAt:0};
const disconnected = () => current?.state === "连接中断";
const unavailable = key => discovery[key === "network" ? "network" : "audio"] !== "ready";
const main = document.querySelector("main");
const hero = document.querySelector(".hero");
const editors = Array.from(form.querySelectorAll("dialog"));
const inputs = () => Array.from(form.querySelectorAll("input, select"));
const modal = () => editors.find(sheet => sheet.open);
const binding = $("musicBinding");  // One-shot login outside the settings form and its snapshots.
let musicBound = null, musicStatusRequest = 0, certificate = null;
let soundRequest = 0, soundPair = "", micSession = null;
const powers = [$("toggle"), $("mobileToggle")];
let generation = 0, clearNotice, previousTurns;
const removed = new Set();

function addField(parent, title, name, secret = false) {
  const label = document.createElement("label");
  label.textContent = title;
  const input = document.createElement("input");
  input.name = name;
  input.spellcheck = false;
  input.maxLength = 2048;
  if (secret) {
    input.type = "password";
    input.autocomplete = "new-password";
    secretKeys.add(name);
    parent.className = "secret";
    const clear = document.createElement("button");
    clear.className = "quiet";
    clear.type = "button";
    clear.id = "clear-" + name;
    clear.textContent = "移除";
    clear.onclick = () => {
      input.value = "";
      input.placeholder = "保存后移除";
      removed.add(name);
      clear.hidden = true;
      markDirty();
    };
    input.oninput = () => removed.delete(name);
    parent.append(clear);
  }
  label.append(input);
  parent.prepend(label);
}
function updateModes() {
  const duplex = field("duplex").checked;
  $("aecChoice").hidden = !duplex;
  $("compatHint").hidden = duplex;
  for (const key of ["asr","tts","chat"]) $("stream-" + key).hidden = !duplex;
  const online = /^wss?:\/\//i.test(field("asr_url").value.trim());
  if (online) $("stream-asr").hidden = true;
  field("asr_model").closest("label").hidden = online;
  for (const key of Object.keys(services)) updateAddress(key);
  const mode = field("dialog").value;
  $("group-chat").hidden = mode !== "model";
  $("gateway").hidden = mode !== "openclaw";
  $("modelCheckGroup").hidden = mode !== "model";
  $("basicHint").hidden = mode !== "off";
  $("chatHint").hidden = mode === "off";
  $("basicTab").setAttribute("aria-pressed", String(mode === "off"));
  $("aiTab").setAttribute("aria-pressed", String(mode !== "off"));

  $("example").textContent = mode === "off" ? "试试“现在几点了”“今天星期几”或“你会做什么”。基础模式不需要大语言模型。" :
    mode === "openclaw" ? "说“问助手，为什么天空是蓝色的？”。每轮重新唤醒并以“问助手”开头。" :
    "例如“为什么天空是蓝色的？”。再次唤醒可追问，说“新对话”可清除本机上下文。";
  const disclosed = [];
  if (!field("local_asr").checked) disclosed.push("识别服务会收到唤醒后的指令录音。");
  if (!field("local_tts").checked) disclosed.push("合成服务会收到待朗读文本。");
  $("voicePrivacy").hidden = !disclosed.length;
  $("voicePrivacy").textContent = disclosed.join("") + "更换地址请重填密钥。";
  for (const key of ["asr","tts"]) {
    const local = field("local_" + key).checked;
    $("api-" + key).hidden = local;
    if (key === "tts") {
      $("voiceField").hidden = local;
      const alternate = field("local_voice").value === "luchuan";
      $("localVoice").hidden = !local || !(saved?.mili_available || alternate);
      $("localTtsLabel").textContent = saved?.mili_available ? "使用内置中文合成" : "使用内置中文合成 · VITS";
      $("voiceFallback").textContent = !alternate ?
        "原声在本机合成。可在「麦克风自检」中试听已保存的音色。" :
        !saved?.mili_available ? "本机缺少陆川音色，当前使用原声。" :
        duplex && !field("aec").checked ? "当前使用原声。全双工播报陆川需开启回声消除，以便再次唤醒。" :
        "陆川在本机合成。合成失败或全双工回声消除不可用时改用原声。";
    }
  }
}
field("dialog").onchange = updateModes;
for (const [key, title] of [["chat","对话"],["asr","语音识别"],["tts","语音合成"]]) {
  const group = document.createElement("div");
  group.id = "group-" + key;
  group.className = "provider";
  const pair = document.createElement("div");
  pair.className = "pair";
  const secret = document.createElement("div");
  const name = document.createElement("h3");
  name.textContent = title;
  const apiFields = document.createElement("div");
  apiFields.id = "api-" + key;
  addField(apiFields, "服务地址", key + "_url");
  addField(pair, "模型名称", key + "_model");
  addField(secret, "API Key", key + "_key", true);
  pair.append(secret);
  group.append(name);
  if (key !== "chat") {
    const label = document.createElement("label");
    label.className = "check";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = "local_" + key;
    checkbox.onchange = updateModes;
    label.append(checkbox);
    if (key === "asr") label.append("使用内置中文识别 · Zipformer");
    else {
      const title = document.createElement("span");
      title.id = "localTtsLabel";
      title.textContent = "使用内置中文合成 · VITS";
      label.append(title);
    }
    group.append(label);
  }
  apiFields.append(pair);
  const option = document.createElement("label");
  option.id = "stream-" + key;
  option.className = "check";
  const stream = document.createElement("input");
  stream.type = "checkbox";
  stream.name = "stream_" + key;
  option.append(stream, {
    chat:"流式回答 · 需支持 SSE",
    asr:"整句上传，分段返回转写 · SSE",
    tts:"流式语音 · 24 kHz 单声道 PCM16"
  }[key]);
  apiFields.append(option);
  if (key === "asr") {
    const tip = document.createElement("p");
    tip.textContent = "实时识别可填写 sherpa-onnx 在线服务的 ws:// 或 wss:// 地址。此时由服务端选择模型，唤醒后边录边传。";
    apiFields.append(tip);
  }
  group.append(apiFields);
  $(key === "chat" ? "providers" : "voiceProviders").append(group);
}
addField($("musicSecret"), "密码", "music_password", true);
addField($("agentSecret"), "独立网关凭据", "agent_key", true);

const services = {asr:"8000/v1", tts:"8091/v1", chat:"11434/v1", agent:"18789/v1", music:"14040"};
for (const [key, example] of Object.entries(services)) {
  const input = field(key + "_url");
  input.inputMode = "url";
  input.autocapitalize = "none";
  input.placeholder = "http://127.0.0.1:" + example;
  const hint = document.createElement("p");
  hint.className = "address-hint";
  hint.id = key + "-hint";
  input.setAttribute("aria-describedby", hint.id);
  input.closest("label").after(hint);
}

function updateAddress(key) {
  const name = key + "_url", value = field(name).value.trim();
  const hint = $(key + "-hint");
  const local = /^(?:http|ws):\/\/(?:localhost\.?|127(?:\.\d{1,3}){3}|\[::1\])(?=[:/]|$)/i.test(value);
  const plain = /^(?:http|ws):\/\//i.test(value) && !local;
  hint.classList.toggle("plain", plain);
  hint.textContent = key === "asr" && /^wss?:\/\//i.test(value) ?
    (!field("duplex").checked ? "请先开启全双工语音对话。" :
     plain ? "WS 不加密。仅在可信局域网使用，带密钥时建议用 WSS。" : "实时识别 · sherpa-onnx WebSocket") :
    plain ? "HTTP 不加密。仅在可信局域网使用，带密钥时建议用 HTTPS。" :
    local ? "当前指向 NAS 本机。局域网示例 http://192.168.1.20:" + services[key] :
    "可填 NAS 本机、局域网或云端地址。公网须用 HTTPS。";
  const secret = key === "music" ? "music_password" : key + "_key";
  if (!saved?.saved.includes(secret) || removed.has(secret)) return;
  const identity = key === "music" ? "music_username" : key === "agent" ? "agent_model" : null;
  const changed = value !== saved.settings[name] ||
    (identity && field(identity).value.trim() !== saved.settings[identity]);
  field(secret).placeholder = changed ? "旧凭据不会沿用" : "已保存，留空保留";
}

async function api(route, data) {
  const options = data === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json","X-HeyBox":"1"}, body:JSON.stringify(data)
  };
  const timeout = route === "save" ? 160000 : route === "model-dialogue" ? 130000 :
    route === "audio-check" ? 103000 : route === "music-check" ? 70000 :
    route === "music-bind" ? 45000 : ["mic-check", "speaker-check", "voice-check"].includes(route) ? 25000 : 15000;
  if (route === "music-bind") options.redirect = "error";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  let response, result;
  try {
    response = await fetch("/app/heybox/" + route, {...options, signal:controller.signal});
    result = await response.json();
  } catch {
    if (controller.signal.aborted) throw new Error("请求超时，请先刷新确认当前状态。");
    throw new Error(response ? "飞牛网关没有返回有效数据，请检查登录状态。" : "无法连接 HeyBox，请检查网络。");
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) throw new Error(typeof result?.error === "string" ? result.error : "操作失败，请刷新重试。");
  return result;
}
function note(message = "", error = false) {
  const target = (binding.open ? binding : modal())?.querySelector(".feedback") || $("notice");
  // Keep the last row of output controls visible as the status footer grows.
  const editor = target.closest("#musicSheet,#voiceSheet")?.querySelector(".editor");
  const atEnd = editor && editor.scrollHeight - editor.clientHeight - editor.scrollTop <= 2;
  target.textContent = message;
  target.hidden = !message;
  target.classList.toggle("error", error);
  if (atEnd) editor.scrollTop = editor.scrollHeight;
  if (target === $("notice")) {
    clearTimeout(clearNotice);
    if (message && !error && !message.endsWith("…")) {
      clearNotice = setTimeout(() => { target.hidden = true; }, 3200);
    }
  }
}
function describe(key, text, placeholder = false) {
  const line = $(key + "Value");
  line.textContent = text;
  line.classList.toggle("placeholder", placeholder);
}
function wakeList() {
  const words = Array.from($("wake").querySelectorAll("input:checked"), el => el.value);
  const custom = $("customWake").value.trim();
  if (custom && !words.includes(custom)) words.push(custom);
  return words;
}
function readForm() {
  const data = {wake:wakeList()};
  const builtin = field("music_mode").value === "builtin";
  for (const key of Object.keys(saved.settings)) {
    if (key === "wake") continue;
    if (builtin && (key === "music_url" || key === "music_username")) continue;
    const el = field(key);
    data[key] = el.type === "checkbox" ? el.checked : el.type === "range" ? +el.value : el.value.trim();
  }
  for (const key of secretKeys) {
    if (builtin && key === "music_password") continue;
    if (field(key).value || removed.has(key)) data[key] = field(key).value;
  }
  return data;
}
function changes() {
  return Object.entries(readForm()).filter(([k,v]) =>
    JSON.stringify(v) !== JSON.stringify(saved.settings[k])).map(([k]) => k);
}
function controls() {
  $("fields").disabled = !ready || busy;
  $("refresh").disabled = busy;
  $("help").disabled = !ready;
  const edit = modal();
  for (const sheet of editors) {
    for (const el of sheet.querySelectorAll("input,select,button")) el.disabled = busy;
    const commit = sheet.querySelector(".commit");
    if (commit) commit.disabled = busy || !dirty || conflict || disconnected();
  }
  const disabled = !ready || dirty || busy || conflict || disconnected();
  if (edit === $("soundSheet")) soundControls(disabled);
  musicControls(disabled);
  $("forecast").disabled = disabled || !saved?.settings.weather_city;
  $("probe").disabled = $("modelCheck").disabled = $("dialogueTest").disabled = disabled;
  $("audioCheck").disabled = disabled || running;
  const missing = field("local_voice").value === "luchuan" && !saved?.mili_available;
  $("voiceCheck").disabled = !ready || busy || conflict || disconnected() || running || missing;
  $("voiceCheck").textContent = running ? "关麦后可静音检查" : "静音检查所选音色";
  $("audioCancel").disabled = false;
  $("aiTab").disabled = $("basicTab").disabled = !ready || busy || conflict;
  $("undo").disabled = busy;
  $("undo").hidden = $("save").hidden = !dirty;
  $("undo").textContent = conflict ? "重新载入" : "取消";
  $("save").disabled = busy || conflict || disconnected();
  $("applybar").classList.toggle("draft", dirty);
  $("applybar").classList.toggle("in-use", running);
  $("mobileToggle").hidden = dirty && !running;
  for (const btn of powers) {
    btn.disabled = stopping || (!running && disabled);
    btn.classList.toggle("stop", running);
    btn.classList.toggle("glass", running);
    btn.classList.toggle("primary", !running);
    btn.querySelector("span").textContent = stopping ? "正在关闭…" : current?.testing ? "停止自检" :
      running ? (disconnected() ? "请求关麦" : "关闭麦克风") : "开启麦克风";
  }
  const keys = dirty ? changes() : [];
  const restart = keys.some(k => k === "mic" || k === "speaker");
  const auto = keys.length === 1 && keys[0] === "autorun";
  const hint = disconnected() ? "连接中断，已保留更改" : conflict ? "设置已在其他窗口更改" : busy ? "正在应用更改…" :
    running && restart ? "切换设备会短暂停顿" :
    running && keys.includes("volume") ? "会调整播报和音乐音量，并解除音乐静音" :
    running && auto ? "不会中断播放" :
    running ? "本轮指令后生效" : "有未应用的更改";
  $("changes").textContent = dirty ? hint : $("active").textContent;
  if (edit && conflict) note("设置已在其他窗口更改，请关闭并重新载入。", true);
}
function summaries() {
  const c = readForm();
  describe("wakeSheet", c.wake.length ? c.wake.join(" · ") + (c.wake_boost ? " · 增强" : "") : "选择唤醒词");
  const useLuchuan = c.local_voice === "luchuan" && saved?.mili_available && (!c.duplex || c.aec);
  describe("voiceSheet", (c.duplex ? "全双工 · " : "") + (c.local_asr ? "本地识别" : "外部识别") + " · " +
    (c.local_tts ? useLuchuan ? "陆川" : "本地合成" : "外部合成"));
  describe("modelSheet", c.dialog === "off" ? "基础模式 · 本地指令" :
    c.dialog === "openclaw" ? "OpenClaw · " + c.agent_model : "直连模型 · " + c.chat_model);
  describe("musicSheet", c.music_mode === "builtin" ?
    "内置音桥 · " + (musicBound === null ? "本机曲库" : musicBound ? "已绑定" : "未绑定") :
    c.music_username ? "独立音桥 · OpenSubsonic" : "独立音桥 · 未配置");
  describe("weatherSheet", c.weather_city || "");
  for (const key of ["mic","speaker","network"]) {
    const select = field(key);
    const missing = !!select.selectedOptions[0]?.dataset.missing;
    const label = select.selectedOptions[0]?.text || "系统默认";
    describe(key, label);
    $(key + "Value").classList.toggle("missing", missing);
    select.title = label;
  }
  $("level").textContent = c.volume + "%";
  $("volume").style.setProperty("--fill", (c.volume - 1) / 99 * 100 + "%");
  $("volume").setAttribute("aria-valuetext", c.volume + "%");
}
function markDirty(event) {
  if (event?.target === $("voiceLimit")) return;
  if (event?.target === $("previewSpeaker")) { note(); return controls(); }
  if (!ready) return;
  if (event && $("musicSheet").open) $("libraryReport").hidden = true;
  dirty = changes().length > 0;
  updateModes();
  summaries();
  if (current) describeDevices(current.state.split(" · ")[2]);
  note(modal() && snapshot?.prior ? "应用时也会保存主页上尚未应用的更改。" : "");
  if (!dirty && conflict && !modal()) return reloadSettings();
  controls();
}
form.addEventListener("input", markDirty);
form.addEventListener("change", markDirty);

function paintTurns(turns) {
  const signature = JSON.stringify(turns);
  if (signature === previousTurns) return;
  previousTurns = signature;
  $("turnCount").textContent = turns.length ? "· " + turns.length + " 轮" : "· 暂无";
  const advice = {
    "未收到语音":"可等提示音结束再说指令。仍无反应时，关麦后做麦克风自检。",
    "识别未完成":"已收到声音。请靠近麦克风重试，或检查「识别与合成」里的服务。",
    "已提示重说":"没匹配到本地指令。试试「查询时间」或「播放音乐」。",
    "音乐处理失败":"请到「飞牛音乐 → 曲库检查」静音检查连接和解码。",
    "音频异常":"请检查已选麦克风和音箱的连接，确认音箱没有被其他应用占用。",
  };
  $("turnList").replaceChildren(...turns.map((row, index) => {
    const line = document.createElement("li");
    const result = row.route === "未匹配" && row.result === "已处理" ? "已提示重说" : row.result;
    const heading = document.createElement("div");
    heading.className = "turn-heading";
    heading.textContent = "第 " + row.number + " 次" + (row.route === "待识别" ? "" : " · " + row.route);
    const badge = document.createElement("span");
    badge.className = "turn-result";
    badge.classList.toggle("attention", !["已处理","已打断"].includes(result));
    badge.textContent = result;
    heading.append(badge);
    const timing = document.createElement("dl");
    timing.className = "turn-timing";
    const stats = [["补回开头", row.prefix_ms], ["收音", row.capture_ms],
      ["收音后识别", row.route === "待识别" ? null : row.finish_ms], ["全程", row.total_ms]];
    for (const [label, ms] of stats) {
      const metric = document.createElement("div");
      const name = document.createElement("dt");
      name.textContent = label;
      const value = document.createElement("dd");
      value.textContent = ms === null ? "—" : ms + " ms";
      metric.append(name, value);
      timing.append(metric);
    }
    line.append(heading, timing);
    if (!index && advice[result]) {
      const hint = document.createElement("p");
      hint.textContent = advice[result];
      line.append(hint);
    }
    return line;
  }));
}

function wakeHint(words) {
  if (!words.length) {
    $("helptext").textContent = "正在读取唤醒词…";
    return;
  }
  const source = document.createDocumentFragment();
  source.append("说");
  words.forEach((text, n) => {
    const word = document.createElement("span");
    word.className = "wake-word";
    word.textContent = text;
    if (n) source.append("或");
    source.append(word);
  });
  const hint = document.createElement("span");
  hint.className = "wake-instruction";
  hint.textContent = saved?.settings.local_asr ? "可连说指令" : "提示音后说指令";
  source.append(hint);
  $("helptext").replaceChildren(source);
}

function paint() {
  if (!current) return;
  const [phase, gain, output] = current.state.split(" · ");
  describeDevices(output);
  running = current.running;
  const failed = !!current.detail || ["未启动","运行中断","连接中断"].includes(phase);
  const listening = phase === "等待唤醒";
  const playing = phase === "正在播放音乐";
  const starting = phase === "正在打开设备";
  const words = saved?.settings.wake || [];
  const spoken = words.map(w => "「" + w + "」").join("或");
  const mode = failed ? "error" : starting ? "pending" : running ? "on" : "off";
  main.dataset.mode = mode;
  hero.classList.toggle("playing", !failed && (playing || phase === "正在回答"));
  $("status").textContent = disconnected() ? "麦克风状态未知" : failed && running ? "麦克风已开启 · 请检查" : failed ? "需要检查" :
    current.testing ? "临时自检中" : starting ? "正在准备" : running ? "麦克风已开启" : "麦克风已关闭";
  if (running && current.wake_count) $("status").textContent += " · 唤醒 " + current.wake_count + " 次";
  const title = phase === "连接中断" ? phase : !running ?
    (failed ? "启动异常" : "开启语音助手") : phase === "请在提示音后说话" ? "正在聆听" : phase;
  if ($("active").textContent !== title) $("active").textContent = title;
  if (listening && running && !failed) wakeHint(words);
  else $("helptext").textContent = failed ? (running ? "请查看下方提示" : "检查连接后重试") :
    !running ? "先开启麦克风，等显示「等待唤醒」再说话" :
    current.mic_check ? "临时收音，结束后自动关麦" :
    gain ? (gain === "音乐已静音" ? gain : gain.replace("音乐", "音量 ")) + " · 可唤醒" :
    phase === "请在提示音后说话" ? "听到提示音后，请说出指令" :
    phase === "正在聆听" ? "请说指令，说完稍停即可" :
    starting ? "正在连接麦克风" : current.testing ? "低音量录放和固定问题测试" :
    saved?.settings.duplex ? "再说唤醒词即可打断" : "完成后将恢复监听";
  $("examples").textContent = "先开启麦克风，显示「等待唤醒」后说" + spoken +
    (saved?.settings.local_asr && words.length ? "。可以连说「" + words[0] + "播放音乐」，也可以等提示音后再说。连说时可能省略提示音。" :
      "。外接识别请等提示音结束再说指令。") + "没有反应时，关麦后到「设备与连接」做麦克风自检。";
  paintTurns(current.turns || []);
  $("detail").textContent = current.detail || "";
  $("detail").hidden = !current.detail;
  controls();
}
function devices(selection) {
  for (const key of ["mic","speaker","network"]) {
    const select = field(key);
    const net = key === "network";
    const names = net ? Object.keys(available.network) : available[key];
    select.replaceChildren(new Option(net ? "自动 · 系统路由" : "系统默认", ""));
    for (const name of names) select.add(new Option(net ? name + " · " + available.network[name] : name, name));
    if (selection[key] && !names.includes(selection[key])) {
      const missing = !unavailable(key);
      const extra = new Option((missing ? "未检测到 · " : "") + selection[key], selection[key]);
      if (missing) extra.dataset.missing = "1";
      select.add(extra);
    }
    select.value = selection[key];
    select.disabled = unavailable(key);
  }
}
function apply(result) {
  saved = result;
  revision = result.revision;
  conflict = dirty = false;
  const stored = saved.settings;
  $("cities").replaceChildren(...result.cities.map(city => new Option(city, city)));
  $("wake").replaceChildren(...result.words.map(word => {
    const label = document.createElement("label");
    label.className = "check";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.setAttribute("role","switch");
    input.name = "wake";
    input.value = word;
    input.checked = stored.wake.includes(word);
    label.append(word, input);
    return label;
  }));
  $("customWake").value = stored.wake.find(word => !result.words.includes(word)) || "";
  devices(stored);
  for (const [key, value] of Object.entries(stored)) {
    if (key === "wake") continue;
    if (field(key).type === "checkbox") field(key).checked = value;
    else field(key).value = value;
  }
  for (const key of secretKeys) {
    const exists = saved.saved.includes(key);
    field(key).value = "";
    field(key).placeholder = exists ? "已保存，留空保留" : "未设置";
    $("clear-" + key).hidden = !exists;
  }
  removed.clear();
  ready = true;
  updateModes();
  summaries();
  paint();
}
function describeDevices(output) {
  const warnings = [];
  if (discovery.audio === "error") warnings.push("声卡列表读取失败");
  else if (discovery.audio === "ready") {
    if (!available.mic.length || !available.speaker.length) warnings.push("未检测到完整音频设备，请检查连接或声卡权限");
    else if (["mic","speaker"].some(key => field(key).selectedOptions[0]?.dataset.missing))
      warnings.push("已选音频设备未连接");
  }
  if (discovery.network === "error") warnings.push("网卡列表读取失败");
  else if (field("network").selectedOptions[0]?.dataset.missing) warnings.push("已选网卡不可用");
  const info = $("deviceInfo");
  info.classList.toggle("warning", !!warnings.length);
  info.textContent = warnings.length ? warnings.join("，") + "，请刷新" :
    discovery.audio === "pending" ? "正在读取设备" :
    current?.running && output === "已释放音箱" ? "本机唤醒 · 已释放音箱" : "唤醒词在本机识别";
}
async function refreshDevices(request) {
  const [audio, network] = await Promise.allSettled([api("devices"),api("network")]);
  if (request !== generation || !ready || modal()) return;
  const names = list => Array.isArray(list) && list.every(v => typeof v === "string");
  const audioOK = names(audio.value?.mic) && names(audio.value?.speaker);
  const net = network.value;
  const netOK = net && typeof net === "object" && !Array.isArray(net) && names(Object.values(net));
  discovery.audio = audioOK ? "ready" : "error";
  discovery.network = netOK ? "ready" : "error";
  discovery.retryAt = audioOK && netOK ? Infinity : Date.now() + 15000;
  available.mic = audioOK ? audio.value.mic : [];
  available.speaker = audioOK ? audio.value.speaker : [];
  available.network = netOK ? net : {};
  devices(readForm());
  summaries();
  paint();
}
async function task(action) {
  if (busy) return;
  generation++;
  busy = true;
  controls();
  try { await action(); }
  catch (e) { note(e.message || "操作失败，请刷新重试", true); }
  finally { busy = false; controls(); }
}
function openSheet(sheet) {
  snapshot = {
    prior:dirty,
    fields: inputs().map(el => [el, el.value, el.checked, el.placeholder]),
    removed:new Set(removed), hidden:[...secretKeys].map(k => [k,$("clear-" + k).hidden])
  };
  if (sheet === $("modelSheet")) $("audioProbe").open = false;
  sheet.showModal();
  sheet.querySelector(".editor").scrollTop = 0;
  if (sheet === $("musicSheet")) {
    $("libraryReport").hidden = true;
    switchMusicTab($("accountTab"));
    confirmRemoval(false);
    const output = $("previewSpeaker");
    output.replaceChildren(new Option("请选择音箱", ""));
    for (const name of available.speaker) output.add(new Option(name, name));
    output.value = saved.settings.speaker || "";
    if (field("music_mode").value === "builtin") refreshMusicStatus();
  }
  note(dirty ? "应用时也会保存主页上尚未应用的更改。" : "");
  if (sheet === $("soundSheet")) openSound();
  controls();
}
function editMode(ai) {
  openSheet($("modelSheet"));
  const dialog = field("dialog");
  if (ai === (dialog.value === "off")) {
    dialog.value = ai ? "model" : "off";
    markDirty();
  }
}
$("aiTab").onclick = () => editMode(true);
$("basicTab").onclick = () => editMode(false);
function cancelSheet(sheet) {
  if (sheet === $("soundSheet") && micSession) return stopMicCheck();
  if (busy) return;
  if (sheet === $("soundSheet")) soundRequest++;
  if (sheet === $("musicSheet")) musicStatusRequest++;
  for (const [el, value, checked, placeholder] of snapshot.fields) {
    if (el.type === "checkbox") el.checked = checked;
    else el.value = value;
    if (el.type === "password") el.placeholder = placeholder;
  }
  removed.clear();
  for (const k of snapshot.removed) removed.add(k);
  for (const [k, hidden] of snapshot.hidden) $("clear-" + k).hidden = hidden;
  snapshot = null;
  sheet.close();
  markDirty();
}
for (const button of form.querySelectorAll("[data-sheet]")) {
  button.onclick = () => openSheet($(button.dataset.sheet));
}
for (const sheet of editors) {
  sheet.oncancel = e => { e.preventDefault(); cancelSheet(sheet); };
  for (const btn of sheet.querySelectorAll(".dismiss")) btn.onclick = () => cancelSheet(sheet);
}
$("help").onclick = () => $("guide").showModal();
$("guide").querySelector(".dismiss").onclick = () => $("guide").close();
function reloadSettings() {
  return task(async () => {
    apply(await api("settings"));
    note("已载入最新设置");
  });
}
$("undo").onclick = () => {
  if (conflict) return reloadSettings();
  apply(saved);
  note();
};
form.onsubmit = event => {
  event.preventDefault();
  if (!dirty || !ready || busy || conflict || disconnected() || $("soundSheet").open) return;
  const data = readForm();
  if (data.weather_city && !saved.cities.includes(data.weather_city.replace(/市$/, ""))) {
    note("请从列表选择城市，暂不支持的地区可选择邻近城市。", true);
    field("weather_city").focus();
    return;
  }
  const custom = $("customWake").value.trim();
  if (!data.wake.length || (custom && !/^[\u4e00-\u9fff]{2,8}$/u.test(custom))) {
    note(!data.wake.length ? "请至少启用一个唤醒词。" : "自定义唤醒词须为 2～8 个汉字。", true);
    $("customWake").focus();
    return;
  }
  task(async () => {
    note("正在应用更改…");
    const result = await api("save", {...data, revision});
    modal()?.close();
    snapshot = null;
    apply(result);
    note("设置已应用");
    await sync();
  });
};
function lostConnection(message) {
  discovery.retryAt = 0;
  current = {state:"连接中断", running, detail:message};
  paint();
}
async function stopCapture() {
  if (stopping) return;
  stopping = true;
  generation++;
  controls();
  try {
    current = await api("stop", {});
    paint();
  } catch {
    lostConnection("未收到关麦确认，请刷新核对麦克风状态。");
  } finally {
    stopping = false;
    controls();
  }
}
for (const toggle of powers) {
  toggle.onclick = () => running ? stopCapture() : task(async () => {
    note();
    try {
      current = await api("start", {revision, stops:current.stops});
      paint();
    } catch (e) {
      // A response may have been lost after opening the device. Offer stop
      // until the actual state is known. Never automatically replay a start.
      running = true;
      await sync();
      if (!disconnected()) note(e.message, true);
    }
  });
}
function soundControls(disabled) {
  const locked = disabled || running || current?.state === "连接中断";
  $("micTest").disabled = locked || !saved.settings.mic;
  $("speakerCheck").disabled = $("voiceLimit").disabled = locked || !saved.settings.speaker;
  $("usePair").disabled = locked || !soundPair;
  $("micTest").hidden = !!micSession;
  $("micStop").hidden = !micSession;
  $("micStop").disabled = !micSession || micSession.stopping || micSession.stopRequested;
}
function mixerLabel(id, device, info, input) {
  const el = $(id);
  const parts = [];
  if (!device) parts.push("请在主页选择具体设备并应用");
  else if (info) {
    if (info.muted !== null) parts.push(info.muted ? "声卡已静音" : "声卡开关已开");
    if (info.percent !== null) parts.push((input ? "输入 " : "输出 ") + info.percent + "%");
    if (info.db !== null) parts.push(info.db + " dB");
  }
  el.textContent = parts.join(" · ") || "声卡音量未知";
  el.classList.toggle("caution", !device || !!info?.muted || info?.percent === 0);
}
function voiceHint() {
  const level = Math.min(saved.settings.volume, +$("voiceLimit").value);
  const phrase = saved.settings.local_voice === "luchuan" ? "陆川试听" : "本地短句";
  $("voiceHint").textContent = saved.settings.speaker ?
    "提示音和" + phrase + " · 本次 " + level + "%。不收音，不改日常音量。请先摘下耳机。" : "选择输出设备后可单独试听，不收音。";
}
$("voiceLimit").onchange = voiceHint;
async function openSound() {
  const request = ++soundRequest;
  const cfg = saved.settings;
  soundPair = "";
  $("usePair").hidden = true;
  $("voiceLimit").value = "15";
  voiceHint();
  $("soundMic").textContent = cfg.mic || "麦克风 · 系统默认";
  $("soundSpeaker").textContent = cfg.speaker || "音箱 · 系统默认";
  $("inputMixer").textContent = $("outputMixer").textContent = "正在读取声卡…";
  $("micWords").textContent = "说" + cfg.wake.map(w => "「" + w + "」").join("或") +
    "。当前使用" + (cfg.wake_boost ? "增强" : "标准") + "档。";
  drawMic(null);
  if (dirty) note("只测试已保存的设备。请先关闭自检，应用或取消主页更改。");
  else if (running) note("请先关闭语音助手或结束正在运行的自检。");
  else if (!cfg.mic) note("请先在主页选择具体的麦克风并应用更改。");
  // Mixer queries read metadata only. A device may work without a readable mixer.
  const info = await api("sound-info", {revision}).catch(() => null);
  if (request !== soundRequest || !$("soundSheet").open) return;
  mixerLabel("inputMixer", cfg.mic, info?.mic, true);
  mixerLabel("outputMixer", cfg.speaker, info?.speaker, false);
  if (info?.pair && (!cfg.mic || !cfg.speaker) &&
      available.mic.includes(info.pair) && available.speaker.includes(info.pair)) {
    soundPair = info.pair;
    $("usePair").textContent = "输入和输出都选用 " + soundPair;
    $("usePair").hidden = false;
  }
  controls();
}
$("usePair").onclick = () => {
  if (!soundPair || busy || dirty || conflict || running) return;
  field("mic").value = field("speaker").value = soundPair;
  $("soundSheet").close();
  snapshot = null;
  markDirty();
  note("已选中同一台 USB 设备。请核对后应用更改。");
};
function drawMic(r, finished = false) {
  const db = n => n ? 20 * Math.log10(n / 32768) : -Infinity;
  const peak = r?.peak || 0;
  const level = Math.max(-66, db(finished ? peak : r?.level));
  const meter = $("micMeter");
  meter.firstElementChild.style.width = ((level + 66) * 100 / 66) + "%";
  meter.setAttribute("aria-valuenow", Math.round(level));
  meter.setAttribute("aria-valuetext", level <= -66 ? "低于量程" : Math.round(level) + " dBFS");
  meter.classList.toggle("hot", level > -1);
  $("micPeak").textContent = "峰值 " + (peak ? db(peak).toFixed(1) + " dBFS" : r ? "无信号" : "—");
  $("micVoice").textContent = "疑似人声 " + (r ? (r.speech_ms / 1000).toFixed(1) + " 秒" : "—");
  $("micStage").textContent = finished ? "收音结束" : r ? "请说唤醒词" : "准备收音";
  $("micTime").textContent = !r ? "8 秒" : finished ? "已收音 " + (r.ms / 1000).toFixed(1) + " 秒" :
    "剩余 " + Math.ceil((8000 - r.ms) / 1000) + " 秒";
  const matches = mask => saved.settings.wake.filter((w,i) => mask & (1 << i)).join("、") || "未命中";
  $("micCompare").hidden = !r;
  $("micCompare").textContent = r ? "标准档　" + matches(r.hits) + "\n增强档　" + matches(r.boosted_hits) : "";
}
function micResult(r) {
  const boost = saved.settings.wake_boost;
  const hit = boost ? r.boosted_hits : r.hits;
  const alternative = boost ? r.hits : r.boosted_hits;
  const feedback = hit ? "当前档已命中唤醒词。日常使用请关闭自检，再开启麦克风。" :
    alternative ? "只有" + (boost ? "标准" : "增强") + "档命中，可到「唤醒词」切换后重试。" :
    !r.peak ? "输入全为零。请检查实体麦克风开关、插头和声卡静音。" :
    r.peak < 328 && r.rms < 64 ? "输入很弱。请确认麦克风已打开，靠近后再试。" :
    r.speech_ms < 160 ? "收到了信号，未检测到明显人声。请确认所选输入并靠近说话。" :
    "检测到疑似人声，两档均未命中。请在安静处完整说出上面的唤醒词。";
  const warning = r.ms < 7500 ? "收音时间不足，请检查连接。" : r.clipped_ms >= 60 ? "输入可能削波，请稍远一些。" : "";
  note(warning + feedback, !hit || !!warning);
}
async function followMic(session) {
  if (session !== micSession) return;
  try {
    const state = await api("state");
    if (session !== micSession) return;
    if (state.mic_check && state.revision === revision && (!session.id || session.id === state.mic_id)) {
      session.id = state.mic_id;
      if (session.stopRequested) {
        session.stopRequested = false;
        await stopMicCheck();
      }
      if (session !== micSession) return;
      $("micStop").disabled = session.stopping;
      if (Number.isInteger(state.mic_check.ms) && !session.stopping) {
        drawMic(state.mic_check);
        note();
      }
    }
  } catch { /* The bounded POST still delivers the final result. */ }
  if (session === micSession) session.timer = setTimeout(() => followMic(session), 300);
}
async function stopMicCheck() {
  const session = micSession;
  if (!session || session.stopping) return;
  if (!session.id) {
    session.stopRequested = true;
    $("micStop").disabled = true;
    return note("正在请求停止，等待设备响应…");
  }
  session.stopping = true;
  $("micStop").disabled = true;
  note("正在停止收音…");
  try {
    await api("mic-cancel", {revision, mic_id:session.id});
  } catch {
    if (session !== micSession) return;
    session.stopping = false;
    $("micStop").disabled = false;
    note("未收到停止确认，请检查设备状态。", true);
  }
}
$("micStop").onclick = stopMicCheck;
window.addEventListener("pagehide", () => {
  if (micSession?.id && !micSession.stopping) {
    // Best effort only. The server must still release the device on its own.
    fetch("/app/heybox/mic-cancel", {method:"POST", keepalive:true,
      headers:{"Content-Type":"application/json","X-HeyBox":"1"},
      body:JSON.stringify({revision, mic_id:micSession.id})}).catch(() => {});
  }
});
$("micTest").onclick = () => task(async () => {
  const session = micSession = {id:null, stopping:false, stopRequested:false};
  soundControls(true);
  drawMic(null);
  $("soundSheet").querySelector(".editor").scrollTop = 0;
  note("正在打开已保存的麦克风，显示「请说唤醒词」后再说话…");
  try {
    session.timer = setTimeout(() => followMic(session), 150);
    const r = await api("mic-check", {revision});
    drawMic(r, true);
    micResult(r);
  } catch (e) {
    drawMic(null);
    if (e.message === "麦克风自检已停止") {
      $("micStage").textContent = "已停止";
      note("自检已停止，麦克风已释放。");
    } else if (e.name === "TimeoutError" || e.name === "TypeError" || e.name === "SyntaxError") {
      await stopMicCheck();
      note("连接中断，未收到自检结果。请刷新确认状态。", true);
    } else throw e;
  } finally {
    clearTimeout(session.timer);
    micSession = null;
  }
});
$("voiceCheck").onclick = () => task(async () => {
  const voice = field("local_voice").value;
  note("正在本机合成固定短句，不播放、不保存设置…");
  const info = await api("voice-check", {revision, local_voice:voice});
  const name = voice === "luchuan" ? "陆川" : "原声";
  note(name + " · " + info.rate / 1000 + " kHz · " + (info.duration_ms / 1000).toFixed(1) +
    " 秒语音 · 合成 " + info.elapsed_ms + " ms。未播放，未保存设置。");
});
$("speakerCheck").onclick = () => task(async () => {
  const volume = +$("voiceLimit").value;
  note("正在合成并播放测试短句…");
  const r = await api("speaker-check", {revision, volume});
  const state = r.mixer_mute ? "声卡已静音。" : r.mixer_percent === 0 ? "声卡输出为零。" :
    r.hw_moved ? "声卡播放指针已前进。" : "未确认声卡播放进度。";
  note((r.played ? "已送出人声。" : "未能完整播放。") + state +
    "若没听到，请检查音箱的 USB 输入模式、耳机插孔和实体音量。", !r.played || r.mixer_mute || r.mixer_percent === 0);
});

const musicTabs = Array.from($("musicTabs").querySelectorAll("[role=tab]"));
function switchMusicTab(tab) {
  for (const item of musicTabs) {
    const selected = tab === item;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    $(item.getAttribute("aria-controls")).hidden = !selected;
  }
  $("musicSheet").querySelector(".editor").scrollTop = 0;
  confirmRemoval(false);
  note();
}
for (const [i, tab] of musicTabs.entries()) {
  tab.onclick = () => switchMusicTab(tab);
  tab.onkeydown = e => {
    const movement = {ArrowRight:i+1, ArrowLeft:i-1, Home:0, End:musicTabs.length-1};
    if (!Object.hasOwn(movement, e.key) || busy) return;
    e.preventDefault();
    const next = musicTabs[(movement[e.key] + musicTabs.length) % musicTabs.length];
    switchMusicTab(next);
    next.focus();
  };
}
function musicControls(disabled) {
  const builtin = field("music_mode").value === "builtin";
  $("builtinMusic").hidden = !builtin;
  $("externalMusic").hidden = builtin;
  const locked = !ready || busy || running || conflict || current?.state === "连接中断";
  $("musicLock").textContent = running ? "请先在主页关闭麦克风，再绑定或解绑。" :
    "绑定、换绑或解绑前，请先关闭麦克风。";
  $("bindMusic").textContent = musicBound ? "重新绑定" : "绑定账号";
  $("bindMusic").disabled = locked || musicBound === null;
  $("unbindMusic").hidden = !musicBound;
  $("unbindMusic").disabled = $("confirmUnbind").disabled = locked;
  const linked = builtin ? musicBound : !!saved?.settings.music_username;
  const unlinked = builtin && musicBound === null ? "请在「账号设置」确认绑定状态。" :
    "请先在「账号设置」" + (builtin ? "绑定飞牛音乐。" : "配置独立音桥。");
  $("ping").disabled = $("musicCheck").disabled = disabled || !linked;
  $("musicPreview").disabled = disabled || !linked || locked || !$("previewSpeaker").value;
  $("speakerTone").disabled = locked || dirty || !$("previewSpeaker").value;
  $("previewSpeaker").disabled = locked;
  $("librarySource").textContent = builtin ? "内置音桥 · 飞牛音乐" : "独立音桥 · OpenSubsonic";
  $("musicTestHint").textContent = dirty ? "先应用更改，再打开本页测试已保存的连接。" :
    !linked ? unlinked : "随机选曲、搜索曲名并解码前 3 秒，不会出声。";
  const hint = running ? "请先在主页关麦，再试听音箱。" : dirty ? "请先应用更改，再试听音箱。" :
    !available.speaker.length ? "没有可用音箱，请返回主页刷新设备。" :
    !linked ? "音乐试听需要先绑定曲库，仍可测试提示音。" : "";
  $("previewHint").textContent = hint;
  $("previewHint").hidden = !hint;
  $("musicSheet").querySelector(".discard.dismiss").textContent = dirty ? "取消" : "关闭";
  $("musicSheet").querySelector(".commit").hidden = !dirty;
  if (!binding.open) return;
  const verified = certificate?.port === $("musicPort").value && $("musicVerified").checked;
  for (const el of binding.querySelectorAll("input,button")) el.disabled = busy;
  $("musicCertificate").disabled = locked;
  $("musicBind").disabled = locked || !verified || !$("musicAccount").value.trim() || !$("musicPassword").value;
  if (running) note("请先关闭麦克风，再绑定账号。", true);
}

function showBindingStatus(result) {
  if (typeof result?.bound !== "boolean") throw new Error("未能确认音乐账号状态");
  musicBound = result.bound;
  $("libraryReport").hidden = true;
  $("musicStatus").textContent = musicBound ? "已绑定" : "未绑定";
  $("musicStatus").classList.toggle("bound", musicBound);
  summaries();
}
async function refreshMusicStatus() {
  const request = ++musicStatusRequest;
  musicBound = null;
  $("musicStatus").classList.remove("bound");
  $("musicStatus").textContent = "正在查询";
  $("retryMusic").hidden = true;
  controls();
  try {
    const result = await api("music-status", {});
    if (request === musicStatusRequest) showBindingStatus(result);
  } catch {
    if (request !== musicStatusRequest) return;
    $("musicStatus").textContent = "查询失败";
    $("retryMusic").hidden = false;
  } finally {
    controls();
  }
}
field("music_mode").onchange = () => {
  musicStatusRequest++;
  confirmRemoval(false);
  if (field("music_mode").value === "builtin") refreshMusicStatus();
};
$("retryMusic").onclick = refreshMusicStatus;

function clearLogin() {
  for (const id of ["musicAccount","musicPassword","musicAccess"]) $(id).value = "";
}
function resetCertificate() {
  certificate = null;
  $("musicBind").disabled = $("musicLogin").disabled = true;
  $("musicProof").hidden = $("musicLogin").hidden = true;
  $("musicFingerprint").textContent = "";
  $("musicVerified").checked = false;
  clearLogin();
}
function closeBinding() {
  resetCertificate();
  binding.close();
}
$("bindMusic").onclick = () => {
  confirmRemoval(false);
  resetCertificate();
  $("musicPort").value = $("musicPort").defaultValue;
  binding.showModal();
  binding.querySelector(".editor").scrollTop = 0;
  note();
  controls();
};
binding.oncancel = e => { e.preventDefault(); if (!busy) closeBinding(); };
for (const btn of binding.querySelectorAll(".dismiss")) btn.onclick = closeBinding;
window.addEventListener("pagehide", resetCertificate);
$("musicPort").oninput = () => { resetCertificate(); note(); };
binding.oninput = controls;
$("musicCertificate").onclick = () => task(async () => {
  resetCertificate();
  const port = $("musicPort").value;
  if (!/^[1-9]\d{0,4}$/.test(port) || +port > 65535) return note("请输入 1 到 65535 的端口号。", true);
  note("正在读取本机证书…");
  const {spki} = await api("music-certificate", {port});
  if (port !== $("musicPort").value || !binding.open) return;
  if (typeof spki !== "string" || !/^[a-f0-9]{64}$/.test(spki)) throw new Error("证书指纹格式不正确");
  certificate = {port, spki};
  $("musicFingerprint").textContent = spki;
  $("musicProof").hidden = false;
  note();
});
$("musicVerified").onchange = () => {
  $("musicLogin").hidden = $("musicLogin").disabled = !certificate || !$("musicVerified").checked;
  if ($("musicLogin").hidden) clearLogin();
  controls();
  if (!$("musicLogin").hidden) $("musicAccount").focus();
};
$("musicBind").onclick = () => {
  if ($("musicBind").disabled || certificate?.port !== $("musicPort").value || !$("musicVerified").checked) return;
  task(async () => {
    note("正在验证账号…");
    const request = api("music-bind", {...certificate, username:$("musicAccount").value.trim(),
      password:$("musicPassword").value, accessCode:$("musicAccess").value});
    clearLogin();
    showBindingStatus(await request);
    if (!musicBound) return note("绑定未完成，请核对账号和访问码。", true);
    closeBinding();
    note(saved.settings.music_mode === "builtin" ? "已绑定本机音乐账号。可检查曲库与解码。" :
      "账号已绑定。请点「应用更改」启用内置音桥。");
  });
};
function confirmRemoval(show) {
  $("unbindPrompt").hidden = !show;
  $("unbindMusic").setAttribute("aria-expanded", String(show));
  if (show) $("keepMusic").focus();
}
$("unbindMusic").onclick = () => confirmRemoval(true);
$("keepMusic").onclick = () => confirmRemoval(false);
$("confirmUnbind").onclick = () => task(async () => {
  confirmRemoval(false);
  showBindingStatus(await api("music-unbind", {}));
  note(musicBound ? "未能解除绑定，请重试。" : "已解除绑定，本机音乐会话已移除。", musicBound);
});
$("ping").onclick = () => task(async () => { await api("ping", {}); note("音桥连接成功"); });
function showLibraryReport({timings_ms: times, retry_stage: retry}) {
  if (!times) return;
  const stages = {session:"连接",list:"取列表",search:"搜曲名",download:"取音频",decode:"解码"};
  const labels = Object.keys(stages).filter(k => Number.isInteger(times[k]));
  const peak = Math.max(1, ...labels.map(k => times[k]));
  const duration = ms => ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(2) + " 秒";
  $("libraryStages").replaceChildren(...labels.flatMap(k => {
    const label = document.createElement("dt");
    label.textContent = stages[k] + (k === retry ? " · 已重试" : "");
    label.classList.toggle("retry", k === retry);
    const size = document.createElement("dd");
    size.className = "duration";
    const bar = document.createElement("span");
    bar.className = "bar";
    bar.setAttribute("aria-hidden", "true");
    bar.style.setProperty("--ratio", times[k] / peak * 100 + "%");
    const value = document.createElement("span");
    value.className = "time";
    value.textContent = duration(times[k]);
    size.append(bar, value);
    return [label, size];
  }));
  $("libraryTotal").textContent = duration(labels.reduce((sum, k) => sum + times[k], 0));
  $("libraryReport").hidden = false;
}
function checkMusic(play) {
  return task(async () => {
    $("libraryReport").hidden = true;
    note(play ? "正在准备低音量试听…" : "正在检查曲库与解码，不会出声…");
    const r = await api("music-check", play ? {play:true, speaker:$("previewSpeaker").value} : {});
    showLibraryReport(r);
    const retry = r.retried ? "曲库查询超时，已重试一次。" : "";
    if (!r.found) return note(retry + "没有找到曲目，请核对曲库和账号权限。", true);
    const search = retry + (r.searched ? "曲名搜索命中" : "已从随机列表取得曲目，曲名搜索未命中");
    if (!r.decoded) return note(search + "。解码未通过，请检查音频格式。", true);
    const preview = !play ? "未播放声音。" : r.played ? "已写入音频输出，请确认听感。" : "试听未完成，请检查音频输出。";
    note(search + "，已解码 " + Number(r.seconds).toFixed(1) + " 秒。" + preview, play && !r.played);
  });
}
$("musicCheck").onclick = () => checkMusic(false);
$("musicPreview").onclick = () => checkMusic(true);
$("speakerTone").onclick = () => task(async () => {
  const speaker = $("previewSpeaker").value;
  if (!speaker || running || dirty) return;
  note("正在播放两声提示音…");
  const r = await api("music-tone", {speaker});
  const path = r.hw_moved ? "声卡播放指针已前进" : r.pcm_active ? "声卡已启动，未确认指针前进" : "未确认声卡运行";
  const mixer = r.mixer_mute === true ? "硬件已静音" : r.mixer_percent !== null ?
    "硬件音量 " + r.mixer_percent + "%" : r.mixer_mute === false ? "播放开关已开" : "无法读取混音器";
  const result = r.played ? "已送出两声提示音" : "未能完整送出提示音";
  note(result + "，峰值 " + r.peak + "。" + path + "，" + mixer + "。", !r.played || r.mixer_mute || r.mixer_percent === 0);
});
$("audioProbe").querySelector("summary").onclick = event => {
  if (busy) event.preventDefault();
};
$("audioCancel").onclick = async () => {
  try { await api("audio-cancel", {}); }
  catch { note("未收到停止确认，请检查设备状态", true); }
};
$("audioCheck").onclick = () => task(async () => {
  $("audioCheck").hidden = true;
  $("audioCancel").hidden = false;
  note("正在准备固定语音并临时录放，完成后自动释放设备…");
  try {
    const r = await api("audio-check", {revision});
    if (!r.digital_wake || !r.digital_question)
      return note("合成样本未通过本地识别。未打开设备或发送问题，请重试。", true);
    if (!r.devices_opened || !r.devices_closed)
      return note("设备录放异常，已结束自检。请检查连接和占用情况。未发送问题。", true);
    const capture = r.capture_complete ? "采集 " + r.capture_ms + " ms，峰值 " + r.peak +
      "，背景 / 全程 RMS " + r.floor_rms + " / " + r.rms : "采集未完成";
    const test = "测试音" + (r.stimulus_played ? "已输出" : "输出失败");
    const match = (wake, question) => (wake ? "唤醒命中" : "唤醒未命中") +
      (question ? "、问题匹配" : "、问题未匹配");
    const acoustic = r.stimulus_played ? "原始回录" + match(r.acoustic_wake, r.acoustic_question) : "";
    const score = (r.correlation / 1000).toFixed(3);
    const reference = !r.stimulus_played || !r.capture_complete ? "" :
      r.peak < 8 ? "输入接近静音，请检查硬件开关" :
      r.reference_found ? "波形相关度 " + score + "，估计延迟 " + r.lag_ms + " ms" :
      "波形相关度 " + score + "，无法确认收到测试音，请检查输入模式和麦克风";
    const aligned = r.rechecked ? "仅离线对齐复核" + match(r.aligned_wake, r.aligned_question) : "";
    const answer = r.chat_ok ? "问答 " + (r.chat_ms / 1000).toFixed(2) + " 秒" : "问答未通过";
    const playback = r.answer_played ? "播报已写入输出设备" : "播报未完成";
    note([test, capture, acoustic, reference, aligned, answer, playback].filter(Boolean).join("。") +
      "。请现场确认听感。",
      !(r.stimulus_played && r.capture_complete && r.acoustic_wake && r.acoustic_question && r.answer_played));
  } finally {
    $("audioCheck").hidden = false;
    $("audioCancel").hidden = true;
  }
});
$("forecast").onclick = () => task(async () => {
  note("正在查询天气…");
  note((await api("weather-check", {})).report);
});
$("modelCheck").onclick = () => task(async () => {
  note("正在检查模型目录…");
  const answer = await api("model-check", {});
  note(answer.matched ? "已找到模型，尚未发起对话" : "服务可达，但目录未列出当前模型。请核对模型名。", !answer.matched);
});
$("dialogueTest").onclick = () => task(async () => {
  note("正在测试问答和追问，首次加载可能较慢…");
  const result = await api("model-dialogue", {revision});
  const seconds = ms => (ms / 1000).toFixed(2) + " 秒";
  const verdict = result.matched ? "追问答对了猫名“栗子”" : "收到两次回复，追问未按要求只答猫名";
  note(verdict + "。首轮 " + seconds(result.first_ms) + "，追问 " + seconds(result.followup_ms) + "。", !result.matched);
});
$("probe").onclick = () => task(async () => { await api("agent-check", {}); note("已找到语音助手，尚未发起对话"); });
async function sync(force = false) {
  const request = ++generation;
  try {
    const state = await api("state");
    if (request !== generation || stopping) return;
    if (typeof state?.running !== "boolean" || typeof state.state !== "string")
      throw new Error("无法确认麦克风状态，请刷新。");
    const changed = JSON.stringify(state) !== JSON.stringify(current);
    current = state;
    if (!saved || force || (state.revision !== revision && !conflict)) {
      // Even a slow or failed settings read must not hide a known open mic.
      if (running !== state.running) paint();
      const initial = !saved;
      const result = await api("settings");
      if (request !== generation || stopping) return;
      if (dirty || modal()) conflict = result.revision !== revision;
      else {
        apply(result);
        if (!force && !initial) note("已同步其他窗口的设置");
      }
    }
    if (conflict && !modal()) note("其他窗口已更改设置。请重新载入后再编辑。", true);
    if (changed || force || conflict) paint();
    if (ready && !modal() && (force || Date.now() >= discovery.retryAt)) await refreshDevices(request);
  } catch (e) {
    if (request === generation) lostConnection(e.message || "暂时无法读取状态，请检查网关连接。");
  }
}
async function poll() {
  if (!busy && !stopping && !document.hidden) await sync();
  setTimeout(poll, 1200);
}
function refresh() {
  return task(async () => {
    note();
    $("refresh").setAttribute("aria-busy", "true");
    try { await sync(true); }
    finally { $("refresh").removeAttribute("aria-busy"); }
  });
}
$("refresh").onclick = refresh;
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !busy && !stopping) sync();
});
refresh().finally(poll);
