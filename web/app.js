"use strict";

const $ = id => document.getElementById(id);
const byHash = [...document.querySelectorAll("nav a")];
const tabs = byHash.map(link => link.hash.slice(1));
const libraries = {
  memory: ["记忆", "所有角色共用这些记忆。可记录你的称呼、偏好或常用要求。", 1000],
  roles: ["角色", "AI 虚拟角色各自保留上下文。可导入 SKILL.md、Markdown 文件和 JSON、PNG 角色卡。", 12000],
  tasks: ["提醒", "按本机时间执行，请保持 Xbot 运行。微信只允许在你发消息后 24 小时内回复，超时请再发一条消息。", 1500]
};
const labels = {
  offline: "微信未连接", connecting: "正在连接微信", connected: "微信已连接",
  scan: "请用微信扫一扫", pin: "需要验证", error: "微信连接失败"
};
const modelFields = {model:"对话", "image-model":"图像", "speech-model":"语音识别"};
const fmt = new Intl.NumberFormat("zh-CN");
let state, route, stopped = false, stateRun = 0, timer;
let libraryRun = 0, lastLibrary = "", libraryBusy = false, editItem;
let chatRun = 0, chatBusy = false, chatCount, chatPage = [], searchTimer;
const modelCard = $("model-card");

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}
function icon(id) {
  const ns = "http://www.w3.org/2000/svg";
  const img = document.createElementNS(ns,"svg");
  const use = document.createElementNS(ns,"use");
  use.setAttribute("href","#i-" + id);
  img.setAttribute("aria-hidden","true");
  img.append(use);
  return img;
}
function note(id, message = "", level = "") {
  const node = $(id);
  if (node.textContent !== message) node.textContent = message;
  node.dataset.level = level;
}
function busy(node, value) {
  node.disabled = value;
  node.setAttribute("aria-busy", String(value));
}
function text(id) {
  return $(id).value.trim();
}
async function request(path, body, timeout = 15000) {
  const epoch = state?.epoch;
  const controller = new AbortController();
  const limit = setTimeout(() => controller.abort(), timeout);
  const options = {
    method: body === undefined ? "GET" : "POST",
    headers: {"X-Xbot":"1"}, cache:"no-store", signal:controller.signal
  };
  if (epoch) options.headers["X-Xbot-Epoch"] = epoch;
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response, data;
  try {
    response = await fetch("/api/" + path, options);
    data = await response.json();
  } catch (err) {
    if (err.name === "AbortError") throw new Error("等待超时，请检查网络或刷新页面核实结果。");
    throw new Error("无法连接本机服务，请确认 Xbot 正在运行。");
  } finally {
    clearTimeout(limit);
  }
  if (path !== "state" && path !== "quit") {
    if (response.status === 409) refresh();
    if (epoch !== state?.epoch) throw new Error("微信绑定已变化，请重新操作。");
  }
  if (!response.ok) {
    const error = new Error(data.error || "操作失败，请稍后重试。");
    error.status = response.status;
    throw error;
  }
  return data;
}

const dark = matchMedia("(prefers-color-scheme: dark)");
function theme(value) {
  const next = value === "dark" ? "浅色" : "深色";
  document.documentElement.dataset.theme = value;
  $("theme").title = "切换为" + next + "主题";
  $("theme").setAttribute("aria-label", $("theme").title);
}
function detectTheme() {
  let selected;
  try { selected = localStorage.getItem("theme"); } catch {}
  theme(selected || (dark.matches ? "dark" : "light"));
}
detectTheme();
dark.addEventListener("change", detectTheme);
$("theme").onclick = () => {
  const value = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  theme(value);
  try { localStorage.setItem("theme", value); } catch {}
};

function layout() {
  const first = !state.configured;
  const setup = first && route === "home";
  const host = setup ? $("setup") : $("settings");
  if (modelCard.parentNode !== host) host.append(modelCard);
  $("step1").hidden = !setup;
  ["setup","intro","step2"].forEach(id => { $(id).hidden = !first; });
  $("summary").hidden = first;
  for (const id of ["home","messages","settings","library","help"]) {
    $(id).hidden = id !== (libraries[route] ? "library" : route);
  }
}

function navigate() {
  if (!state || stopped) return;
  route = tabs.includes(location.hash.slice(1)) ? location.hash.slice(1) : "home";
  if ($("editor").open) $("editor").close();
  clearTimeout(searchTimer);
  ++chatRun;
  ++libraryRun;
  for (const link of byHash) {
    if (link.hash !== "#" + route) link.removeAttribute("aria-current");
    else {
      link.setAttribute("aria-current", "page");
      $("title").textContent = link.textContent;
      document.title = link.textContent + " · Xbot 管理中心";
      if (matchMedia("(max-width:860px)").matches) link.scrollIntoView({block:"nearest",inline:"nearest"});
    }
  }
  layout();
  window.scrollTo(0,0);
  if (libraries[route]) {
    const [noun, description] = libraries[route];
    $("explain").textContent = description;
    $("add").lastElementChild.textContent = "添加" + noun;
    $("import").hidden = route !== "roles";
    $("list").replaceChildren();
    note("list-result");
    lastLibrary = "";
    refreshList();
  } else if (route === "messages") {
    $("stream").replaceChildren();
    loadMessages();
  }
}
window.addEventListener("hashchange", navigate);

function showConnection() {
  const wx = state.wechat;
  const setup = !state.configured;
  const stage = setup ? "offline" : wx.status;
  const canScan = stage === "scan" && wx.qr?.startsWith("data:image/png;base64,");
  const bound = !!wx.bound;
  const mood = stage === "connected" ? "good" : stage === "error" ? "bad" : "";
  note("wx-status",setup ? "等待模型配置" : labels[stage] || labels.offline,mood);
  note("wx-info",setup ? "保存模型设置后，在这里扫码绑定。" : wx.message ||
    (stage === "connected" ? "现在可以在微信里给 Xbot 发消息了。" :
      stage === "scan" ? "在手机上确认登录，请勿分享二维码。" : ""));
  $("scan-icon").hidden = canScan || stage === "pin";
  $("wx-permission").hidden = stage === "connected";
  $("qr").hidden = !canScan;
  if (canScan && $("qr").getAttribute("src") !== wx.qr) $("qr").src = wx.qr;
  if (!canScan) $("qr").removeAttribute("src");
  $("pin-form").hidden = stage !== "pin";
  if (stage !== "pin") $("pin").value = "";
  $("login").hidden = ["connecting","pin","connected"].includes(stage);
  $("login").disabled = setup || connecting;
  $("login").textContent = stage === "scan" ? "刷新二维码" : bound ? "重新扫码" : "微信扫码绑定";
  $("logout").hidden = !bound && !["scan","pin","connecting"].includes(stage);
  $("logout").textContent = bound ? "解除绑定" : "取消登录";
  $("logout").disabled = connecting;
  $("pin-form").querySelector("button").disabled = connecting;
}

function render(previous) {
  $("loading").hidden = true;
  if (previous && previous.epoch !== state.epoch) clearAccountViews();
  note("service","本机运行中","good");
  $("version").textContent = state.version ? "v" + state.version : "";
  $("notice").hidden = !state.notice;
  note("notice",state.notice || "");
  $("guide").textContent = state.help || "在微信里发送 /帮助，查看当前可用功能。";
  for (const id of ["count","active","calls","input","output"]) {
    $(id).textContent = fmt.format(state[id] ?? state.usage[id] ?? 0);
  }
  const modelList = document.createDocumentFragment();
  for (const [id,title] of Object.entries(modelFields)) {
    const value = state[id.replace("-","_")] || "";
    if (!previous || (!configDirty && document.activeElement !== $(id))) $(id).value = value;
    modelList.append(element("dt","",title),element("dd","",value || "未配置"));
  }
  $("current-models").replaceChildren(modelList);
  $("key").placeholder = state.configured ? "密钥已保存，留空保持不变" : "粘贴你的 API Key";
  showConnection();
  if (!previous) navigate();
  else if (state.configured !== previous.configured) layout();
  if (route === "messages" && !chatBusy) {
    const changed = !text("query") && chatCount !== state.count;
    if (changed && nearEnd()) loadMessages();
    else {
      if (changed) $("latest").hidden = false;
      refreshDelivery();
    }
  }
  if (libraries[route] && !libraryBusy && !$("editor").open && Date.now() > nextLibrary) refreshList(true);
}

async function refresh() {
  if (stopped) return;
  const run = ++stateRun;
  clearTimeout(timer);
  try {
    const payload = await request("state");
    if (run !== stateRun || stopped) return;
    const previous = state;
    state = payload;
    $("offline").hidden = true;
    render(previous);
  } catch (err) {
    if (run !== stateRun || stopped) return;
    $("loading").hidden = true;
    note("service","连接中断","bad");
    $("offline").hidden = false;
    if (err.status === 403) {
      stopped = true;
      if ($("editor").open) $("editor").close();
      document.querySelector("aside").hidden = true;
      document.querySelector("main").replaceChildren(element("article","empty",err.message));
    } else note("offline",err.message + " 正在尝试重新连接…");
  } finally {
    if (run === stateRun && !stopped) {
      const pending = ["scan","pin","connecting"].includes(state?.wechat.status);
      timer = setTimeout(refresh, document.hidden ? 20000 : pending ? 1700 : 5000);
    }
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

function clearAccountViews() {
  ++chatRun;
  ++libraryRun;
  clearTimeout(searchTimer);
  chatPage = [];
  chatCount = undefined;
  chatBusy = false;
  lastLibrary = "";
  editItem = null;
  importEpoch = null;
  libraryBusy = false;
  $("library").inert = false;
  busy($("apply"),false);
  busy($("older"),false);
  $("older").hidden = $("latest").hidden = true;
  $("role-file").value = $("pin").value = $("key").value = "";
  configDirty = false;
  fillModels([]);
  for (const id of Object.keys(modelFields)) $(id).value = state[id.replace("-","_")] || "";
  for (const id of ["config-result","chat-result","list-result","editor-result","wx-result"]) note(id);
  $("query").value = "";
  $("stream").replaceChildren();
  $("list").replaceChildren();
  $("editor-form").reset();
  if ($("editor").open) $("editor").close();
  if (libraries[route]) refreshList();
}

let connecting = false;
async function connect(action) {
  if (connecting) return;
  if (action === "logout" && state.wechat.bound &&
      !confirm("解除绑定后将停止收发、取消待处理请求并暂停提醒。原账号重新扫码可恢复资料，提醒需手动启用。确定解除吗？")) return;
  if (action === "login" && state.wechat.bound &&
      !confirm("重新扫码会断开当前账号、取消待处理请求并暂停提醒。新账号可使用本机 API 额度，无法查看原账号资料。确定继续吗？")) return;
  connecting = true;
  showConnection();
  note("wx-result","正在处理…");
  try {
    await request(action,action === "pin" ? {code:text("pin")} : {},45000);
    note("wx-result");
    $("pin").value = "";
    await refresh();
  } catch (err) {
    note("wx-result",err.message,"bad");
  } finally {
    connecting = false;
    showConnection();
  }
}
$("login").onclick = () => connect("login");
$("logout").onclick = () => connect("logout");
$("pin-form").onsubmit = event => {event.preventDefault(); connect("pin");};

let configDirty = false;
function fillModels(ids) {
  const other = /image|audio|transcri|embed|moderat|realtime|tts|whisper/i;
  for (const [name, preferred] of [
    ["chat", id => !other.test(id)], ["image",id => /image/i.test(id)],
    ["speech",id => /transcri|whisper/i.test(id)]
  ]) {
    const sorted = [...new Set(ids)].sort((a,b) =>
      Number(preferred(b))-Number(preferred(a)) || a.localeCompare(b));
    $(name+"-options").replaceChildren(...sorted.map(id => new Option(id,id)));
  }
}
$("config").oninput = event => {
  configDirty = true;
  if (event.target === $("key")) fillModels([]);
  note("config-result");
};
async function configure(action) {
  const key = text("key"), model = text("model");
  if (!key && !state.configured) {
    note("config-result","请先输入 API 密钥。","bad");
    $("key").focus();
    return;
  }
  if (action !== "models" && !model) {
    note("config-result","请先选择或填写对话模型。","bad");
    $("model").focus();
    return;
  }
  const payload = {key};
  if (action !== "models") payload.model = model;
  if (action === "settings") {
    payload.image_model = text("image-model");
    payload.speech_model = text("speech-model");
  }
  busy($("fields"),true);
  note("config-result",({models:"正在获取可用模型…",test:"正在测试模型连接…",settings:"正在保存设置…"})[action]);
  try {
    const data = await request(action,payload,90000);
    if (action === "models") {
      fillModels(data.models);
      note("config-result",data.models.length ? "已获取 " + data.models.length + " 个模型，请在输入框中选择。" :
        "没有获取到可用模型，请确认密钥权限或手动填写。",data.models.length ? "good" : "warn");
    } else {
      note("config-result",data.message || (action === "test" ? "连接成功" : "设置已保存"),"good");
      if (action === "settings") {
        $("key").value = "";
        configDirty = false;
        const first = !state.configured;
        await refresh();
        if (first && state.configured) {
          if (route === "settings") location.hash = "home";
          note("wx-result","设置已保存，请扫码绑定微信。","good");
          $("connection").scrollIntoView({block:"nearest"});
        }
      }
    }
  } catch (err) {
    note("config-result",err.message,"bad");
  } finally {
    busy($("fields"), false);
    if (action === "models") $("model").focus();
  }
}
$("models").onclick = () => configure("models");
$("test").onclick = () => configure("test");
$("config").onsubmit = event => {event.preventDefault();configure("settings");};

// List views never trust HTML in messages or imported profiles.
let nextLibrary = 0;
function action(label, handler, className = "flat") {
  const button = element("button", className, label);
  button.type = "button";
  button.onclick = handler;
  return button;
}
function libraryItem(item) {
  const card = element("article");
  const info = element("div");
  const commands = element("div","actions");
  const heading = element("div","row");
  if (route === "roles") {
    heading.append(element("h3","",item.name));
    if (item.active) heading.append(element("span","tag","当前角色"));
    else commands.append(action("使用", () => changeItem("switch", {id:item.id}),"primary"));
  }
  if (route === "tasks") {
    const repeatLabel = [...$("repeat").options].find(opt => opt.value === item.repeat)?.textContent;
    heading.append(element("h3","",item.when.replace("T"," ")),
      element("span","muted",repeatLabel),element("span","muted",item.mode === "run" ? "AI 请求" : "固定文字"));
    if (!item.active) heading.append(element("span","muted","已暂停"));
    commands.append(action(item.active ? "暂停" : "启用", () => changeItem("toggle", {id:item.id,active:!item.active})));
  }
  if (heading.childNodes.length) info.append(heading);
  const value = item.description ?? item.text ?? "";
  if (value.length > 240 || value.split("\n").length > 7) {
    const details = element("details");
    details.append(element("summary","",value.slice(0,58) + "…"),element("div","item-text",value));
    info.append(details);
  } else info.append(element("div","item-text",value));
  if (!(route === "roles" && Number(item.id) === 0)) {
    commands.append(action("编辑", () => openEditor(item)));
    commands.append(action("删除", () => {
      if (!confirm("确定删除这条" + libraries[route][0] + "吗？此操作无法撤销。")) return;
      const path = {memory:"forget",tasks:"cancel",roles:"drop-role"}[route];
      changeItem(path,{id:item.id});
    },"flat danger"));
  }
  card.append(info,commands);
  return card;
}

async function refreshList(quiet = false) {
  const run = ++libraryRun;
  nextLibrary = Date.now() + 12000;
  if (!quiet) note("list-result","正在加载…");
  try {
    const data = await request(route);
    if (run !== libraryRun) return;
    if (!quiet || $("list-result").dataset.level === "retry") note("list-result");
    const signature = JSON.stringify(data.items);
    if (signature === lastLibrary) return;
    const rows = data.items.map(libraryItem);
    if (!rows.length) rows.push(element("article","empty","还没有" + libraries[route][0] + "。"));
    $("list").replaceChildren(...rows);
    lastLibrary = signature;
  } catch (err) {
    if (run === libraryRun) note("list-result", err.message, "retry");
  }
}

async function changeItem(actionName, data, editing = false) {
  if (libraryBusy) return;
  const current = route;
  const epoch = state.epoch;
  ++libraryRun;
  libraryBusy = true;
  $("library").inert = true;
  busy($("apply"),true);
  note(editing ? "editor-result" : "list-result","正在保存…");
  try {
    const result = await request(actionName,data,30000);
    if (route !== current || stopped || epoch !== state.epoch) return;
    if (editing) $("editor").close();
    note("list-result",result.message || "已保存","good");
    await refreshList(true);
    refresh();
  } catch (err) {
    if (route === current && epoch === state.epoch)
      note(editing && $("editor").open ? "editor-result" : "list-result",err.message,"bad");
  } finally {
    if (epoch === state.epoch) {
      $("library").inert = false;
      busy($("apply"),false);
      libraryBusy = false;
    }
  }
}
function onTaskMode() {
  const run = $("mode").value === "run";
  $("mode-note").textContent = run ? "到时向 AI 提问。执行时会调用模型，可能产生费用。" : "到时原样发送，不调用 AI。";
  $("content-label").textContent = run ? "请 AI 做什么" : "提醒内容";
}
function openEditor(item) {
  editItem = item;
  $("editor-form").reset();
  $("editor-title").textContent = (item ? "编辑" : "添加") + libraries[route][0];
  $("name-field").hidden = route !== "roles";
  $("name").required = route === "roles";
  $("name").value = item?.name || "";
  $("content-label").textContent = route === "roles" ? "角色描述" : "记忆内容";
  $("content").maxLength = libraries[route][2];
  $("content").value = item?.description ?? item?.text ?? "";
  $("content").placeholder = {
    roles:"描述角色性格、称呼和表达风格",memory:"例如：我喜欢先看结论，再看详细步骤。",tasks:"填写提醒内容或要执行的请求"
  }[route];
  $("schedule").hidden = $("mode-field").hidden = $("mode-note").hidden = route !== "tasks";
  $("when").required = route === "tasks";
  if (route === "tasks") {
    const later = new Date(Date.now() + 3600000);
    const localDate = new Date(later.getTime() - later.getTimezoneOffset()*60000);
    $("when").value = item?.when || localDate.toISOString().slice(0,16);
    $("repeat").value = item?.repeat || "once";
    $("mode").value = item?.mode || "remind";
    onTaskMode();
  }
  note("editor-result");
  $("editor").showModal();
  $(route === "roles" ? "name" : "content").focus();
}
$("mode").onchange = onTaskMode;
$("add").onclick = () => openEditor();
$("cancel").onclick = $("close").onclick = () => $("editor").close();
$("editor-form").onsubmit = event => {
  event.preventDefault();
  if (!text("content") || (route === "roles" && !text("name"))) {
    note("editor-result","请填好内容再保存。","bad");
    return;
  }
  const data = route === "roles" ? {name:text("name"),description:text("content")} : {text:text("content")};
  if (editItem) data.id = editItem.id;
  if (route === "tasks") Object.assign(data,{when:text("when"),repeat:text("repeat"),mode:text("mode")});
  changeItem(({roles:"role",tasks:"task",memory:"memory"})[route], data, true);
};
let importEpoch;
$("import").onclick = () => {
  importEpoch = state.epoch;
  $("role-file").click();
};
$("role-file").onchange = () => {
  const epoch = importEpoch;
  const file = $("role-file").files[0];
  $("role-file").value = "";
  if (!file || epoch !== state.epoch) return;
  if (!/\.(md|markdown|json|png)$/i.test(file.name) || file.size > 4194304 || !file.size) {
    note("list-result","请选择不超过 4 MB 的 SKILL.md、Markdown 文件或 JSON、PNG 角色卡。","bad");
    return;
  }
  const reader = new FileReader();
  reader.onerror = () => note("list-result","无法读取文件，请重新选择。","bad");
  reader.onload = () => {
    if (route === "roles" && epoch === state.epoch)
      changeItem("import",{name:file.name,data:reader.result.split(",")[1]});
  };
  reader.readAsDataURL(file);
};

// History
const thread = $("thread");
const dateFmt = new Intl.DateTimeFormat("zh-CN",{year:"numeric",month:"long",day:"numeric",weekday:"long",timeZone:"Asia/Shanghai"});
const timeFmt = new Intl.DateTimeFormat("zh-CN",{hour:"2-digit",minute:"2-digit",hourCycle:"h23",timeZone:"Asia/Shanghai"});
function nearEnd() {
  return thread.scrollHeight - thread.clientHeight - thread.scrollTop < 56;
}
function highlight(target, value, query) {
  if (!query) { target.textContent = value; return; }
  const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),"gi");
  let last = 0, matches = 0;
  for (const match of value.matchAll(pattern)) {
    target.append(value.slice(last,match.index),element("mark","",match[0]));
    last = match.index + match[0].length;
    if (++matches === 200) break;
  }
  target.append(value.slice(last));
}
const delivery = {
  queued:"排队中", working:"处理中", interrupted:"处理已中断", sending:"正在发送",
  accepted:"微信接口已受理", unknown:"微信未确认发送"
};
const pending = new Set(["queued","working","sending"]);
function showDelivery(item) {
  item.label.textContent = delivery[item.state] || "";
  item.label.dataset.level = ["interrupted","unknown"].includes(item.state) ? "bad" : "";
}
async function refreshDelivery() {
  const last = chatPage.findLast(item => pending.has(item.state));
  if (!last) return;
  const run = chatRun;
  try {
    const result = await request("messages?before=" + (last.id + 1));
    if (run !== chatRun) return;
    const states = new Map(result.items.map(item => [item.id,item.state]));
    for (const item of chatPage) {
      if (pending.has(item.state) && states.has(item.id)) {
        item.state = states.get(item.id);
        showDelivery(item);
      }
    }
  } catch (err) {
    if (run === chatRun) note("chat-result",err.message,"retry");
  }
}
function paintChat() {
  const group = document.createDocumentFragment();
  let day = null;
  const query = text("query");
  for (const item of chatPage) {
    const date = new Date(item.created*1000);
    const today = dateFmt.format(date);
    if (today !== day) group.append(element("div","day",today));
    day = today;
    const me = item.role === "user";
    const row = element("div",me ? "line me" : "line");
    row.setAttribute("aria-label",me ? "我" : "Xbot");
    if (!me) {
      const img = element("img");
      img.src = "/icon.svg";
      img.alt = "Xbot";
      row.append(img);
    }
    const body = element("div","body");
    if (item.text) {
      const bubble = element("div","bubble");
      highlight(bubble,item.text,query);
      body.append(bubble);
    }
    for (const file of item.files || []) {
      const a = element("a","file");
      a.append(icon("down"),element("span","",file.name));
      a.href = "/api/file?id=" + encodeURIComponent(file.id);
      a.download = file.name;
      body.append(a);
    }
    const timestamp = element("time","",timeFmt.format(date));
    timestamp.dateTime = date.toISOString();
    timestamp.title = day + " " + timeFmt.format(date) + ":" + String(date.getUTCSeconds()).padStart(2,"0") + " 北京时间";
    item.label = element("span");
    showDelivery(item);
    timestamp.append(item.label);
    body.append(timestamp);
    const del = action("", () => removeMessage(item,del), "flat danger icon");
    del.title = "删除这条消息";
    del.setAttribute("aria-label",del.title);
    del.append(icon("delete"));
    row.append(body,del);
    group.append(row);
  }
  if (!chatPage.length) group.append(element("div","empty",query ? "没有找到匹配的消息。" : "还没有聊天记录。"));
  $("stream").replaceChildren(group);
}
async function removeMessage(item, button) {
  if (!confirm("确定从本机删除这条消息吗？微信里的聊天记录不会改变。")) return;
  busy(button,true);
  const run = ++chatRun;
  chatBusy = true;
  try {
    await request("delete",{id:item.id});
    if (run !== chatRun) return;
    chatPage = chatPage.filter(row => row.id !== item.id);
    paintChat();
    note("chat-result","已删除","good");
  } catch (err) {
    if (run === chatRun) note("chat-result",err.message,"bad");
  } finally {
    busy(button, false);
    if (run === chatRun) chatBusy = false;
  }
}
async function loadMessages(older = false) {
  const run = ++chatRun;
  const query = text("query");
  const count = state.count;
  const params = new URLSearchParams({q:query});
  if (older && chatPage.length) params.set("before", chatPage[0].id);
  chatBusy = true;
  busy($("older"), true);
  note("chat-result","正在加载…");
  try {
    const result = await request("messages?" + params);
    if (run !== chatRun) return;
    const offset = thread.scrollHeight - thread.scrollTop;
    chatPage = older ? result.items.concat(chatPage) : result.items;
    chatCount = count;
    $("older").hidden = !result.more;
    paintChat();
    note("chat-result",query && chatPage.length ? "已显示 " + chatPage.length + " 条匹配消息" : "");
    thread.scrollTop = older ? Math.max(0,thread.scrollHeight-offset) : thread.scrollHeight;
    $("latest").hidden = !older && !query;
  } catch (err) {
    if (run === chatRun) note("chat-result",err.message,"bad");
  } finally {
    if (run === chatRun) {
      chatBusy = false;
      busy($("older"),false);
    }
  }
}
$("older").onclick = () => loadMessages(true);
$("latest").onclick = () => {
  clearTimeout(searchTimer);
  $("query").value = "";
  loadMessages();
};
$("query").oninput = event => {
  if (event.isComposing) return;
  ++chatRun;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadMessages(),260);
};
thread.onscroll = () => {
  if (!chatBusy && !text("query")) $("latest").hidden = nearEnd() && chatCount === state.count;
};

$("quit").onclick = async () => {
  const message = state?.active ? "仍有请求正在处理。退出后将停止处理消息和提醒，确定退出吗？" :
    "退出后将停止收发消息和执行提醒。只想关闭管理中心时，直接关闭此标签页即可。确定退出吗？";
  if (!confirm(message)) return;
  busy($("quit"),true);
  try {
    await request("quit",{});
    stopped = true;
    clearTimeout(timer);
    $("key").value = "";
    $("pin").value = "";
    $("qr").removeAttribute("src");
    document.querySelector("aside").hidden = true;
    document.querySelector("main").replaceChildren(element("article","empty","Xbot 已退出。要重新启动，请打开桌面上的 Xbot 管理中心。"));
  } catch (err) {
    busy($("quit"),false);
    $("offline").hidden = false;
    note("offline",err.message);
  }
};
refresh();

