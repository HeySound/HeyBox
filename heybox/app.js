"use strict";
const $ = id => document.getElementById(id);
const form = $("settings");
const field = key => form.elements.namedItem(key);
const secretKeys = new Set(["music_password"]);
let running = false, busy = false, ready = false, dirty = false;
let stored = {}, available = {mic: [], speaker: []};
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
  const mode = field("dialog").value;
  $("group-chat").hidden = mode !== "model";
  $("gateway").hidden = mode !== "openclaw";
  $("example").hidden = mode === "off";
  $("example").textContent = mode === "openclaw" ?
    "“问助手，为什么天空是蓝色的？”" : "“为什么天空是蓝色的？”";
  for (const key of ["asr","tts"]) {
    const local = field("local_" + key).checked;
    $("api-" + key).hidden = local;
    if (key === "tts") $("voiceField").hidden = local;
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
    label.append(checkbox, key === "asr" ? "使用内置中文识别 · Zipformer" : "使用内置中文合成 · VITS");
    group.append(label);
  }
  apiFields.append(pair);
  group.append(apiFields);
  $("providers").append(group);
}
addField($("musicSecret"), "密码", "music_password", true);
addField($("agentSecret"), "独立网关凭据", "agent_key", true);

async function api(route, data) {
  const options = data === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json","X-HeyBox":"1"}, body:JSON.stringify(data)
  };
  const response = await fetch("/app/heybox/" + route, {...options, signal:AbortSignal.timeout(15000)});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "操作失败");
  return result;
}
function note(text, error = false) {
  $("notice").textContent = text;
  $("notice").classList.toggle("error", error);
}
function controls() {
  $("fields").disabled = running || busy || !ready;
  $("save").disabled = running || busy || !ready;
  $("toggle").disabled = busy || (!running && (!ready || dirty));
  $("toggle").textContent = running ? "关闭麦克风" : "开启麦克风";
  $("ping").disabled = dirty;
  $("probe").disabled = dirty;
}
function markDirty() {
  dirty = true;
  $("level").textContent = field("volume").value + "%";
  note("有未保存的更改");
  controls();
}
form.addEventListener("input", markDirty);
function state(data) {
  const wasRunning = running;
  running = data.running;
  $("status").textContent = data.state;
  $("detail").textContent = data.detail;
  document.body.classList.toggle("live", running);
  if (running) note("关闭麦克风后可修改设置");
  else if (wasRunning) note("");
  controls();
}
function devices(selection) {
  for (const key of ["mic", "speaker"]) {
    const select = field(key);
    select.replaceChildren(new Option("系统默认", ""));
    for (const name of available[key]) select.add(new Option(name,name));
    if (selection[key] && !available[key].includes(selection[key])) {
      select.add(new Option(selection[key] + "（未检测到）", selection[key]));
    }
    select.value = selection[key];
  }
}
async function refresh() {
  const selection = {mic:field("mic").value, speaker:field("speaker").value};
  try {
    available = await api("devices");
    devices(selection);
    $("deviceInfo").textContent = available.mic.length && available.speaker.length ?
      "" : "没有检测到完整的输入和输出设备，请检查连接或声卡权限。";
  } catch (e) { $("deviceInfo").textContent = e.message; }
}
function showWake(presets, active) {
  $("wake").replaceChildren(...presets.map(word => {
    const label = document.createElement("label");
    label.className = "check";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = "wake";
    input.value = word;
    input.checked = active.includes(word);
    label.append(input, word);
    return label;
  }));
  const selected = presets.filter(word => active.includes(word));
  const custom = active.find(word => !presets.includes(word)) || "";
  $("customWake").value = custom;
  // The speaker card always reflects saved settings, even during edits.
  $("word").replaceChildren(...[selected.join(" · "), custom].filter(Boolean).map(line => {
    const span = document.createElement("span");
    span.textContent = line;
    return span;
  }));
  $("word").classList.toggle("compact", active.length > 1 || custom.length > 6);
  $("word").setAttribute("aria-label", "已保存的唤醒词，" + active.join("，"));
}
$("wakeGroup").oninput = () => {
  $("wakeError").textContent = "";
  $("customWake").removeAttribute("aria-invalid");
};
function wakeError(message) {
  document.querySelector('[data-tab="devices"]').click();
  $("wakeError").textContent = message;
  $("customWake").setAttribute("aria-invalid", "true");
  $("customWake").focus();
}
function apply(result) {
  stored = result.settings;
  showWake(result.words, stored.wake);
  devices(stored);
  for (const [key,value] of Object.entries(stored)) {
    if (key === "wake") continue;
    if (field(key).type === "checkbox") field(key).checked = value;
    else field(key).value = value;
  }
  updateModes();
  $("level").textContent = stored.volume + "%";
  for (const key of secretKeys) {
    const saved = result.saved.includes(key);
    field(key).value = "";
    field(key).placeholder = saved ? "已保存，留空保留" : "未设置";
    $("clear-" + key).hidden = !saved;
  }
  dirty = false;
  removed.clear();
  ready = true;
  controls();
}
async function task(action) {
  if (busy) return;
  busy = true;
  controls();
  try { await action(); }
  catch (e) { note(e.message || "操作失败，请刷新重试", true); }
  finally { busy = false; controls(); }
}
for (const tab of document.querySelectorAll("[data-tab]")) {
  tab.onclick = () => {
    for (const item of document.querySelectorAll("[data-tab]")) {
      item.setAttribute("aria-pressed", String(tab === item));
      $(item.dataset.tab).hidden = tab !== item;
    }
  };
}
form.onsubmit = event => {
  event.preventDefault();
  if (running || busy || !ready) return;
  const wake = Array.from($("wake").querySelectorAll("input:checked"), input => input.value);
  const custom = $("customWake").value.trim();
  if (custom && !/^[\u4e00-\u9fff]{2,8}$/u.test(custom)) {
    return wakeError("自定义唤醒词须为 2～8 个汉字，不含空格、数字或标点。");
  }
  if (custom && !wake.includes(custom)) wake.push(custom);
  if (!wake.length) return wakeError("请至少选择一个预设唤醒词，或填写自定义唤醒词。");
  const data = {wake};
  for (const key of Object.keys(stored)) {
    if (key === "wake") continue;
    const el = field(key);
    data[key] = el.type === "checkbox" ? el.checked : el.type === "range" ? +el.value : el.value.trim();
  }
  for (const key of secretKeys) {
    if (field(key).value || removed.has(key)) data[key] = field(key).value;
  }
  task(async () => {
    apply(await api("save", data));
    note("设置已保存");
  });
};
$("refresh").onclick = () => task(refresh);
$("toggle").onclick = () => task(async () => state(await api(running ? "stop" : "start", {})));
$("ping").onclick = () => task(async () => { await api("ping", {}); note("音桥连接成功"); });
$("probe").onclick = () => task(async () => { await api("agent-check", {}); note("已找到语音助手，尚未发起对话"); });
async function poll() {
  if (!busy) {
    try {
      const result = await api("state");
      if (!busy) state(result);
    } catch { $("status").textContent = "连接中断"; }
  }
  setTimeout(poll, 2000);
}
task(async () => {
  state(await api("state"));
  apply(await api("settings"));
  if (!running) await refresh();
}).finally(poll);
