"use strict";

const $ = id => document.getElementById(id);
const byHash = [...document.querySelectorAll("nav a")];
const tabs = byHash.map(link => link.hash.slice(1));
const libraries = {
  memory: ["记忆", "记住你的称呼、偏好和常用要求。可以让全部角色共用，也可以指定一个角色。", 1000],
  roles: ["角色", "AI 虚拟角色各自保留上下文。可导入 SKILL.md、Markdown 文件和 JSON、PNG 角色卡。", 12000],
  tasks: ["提醒", "按本机时间执行，请保持 Xbot 运行。微信只允许在你发消息后 24 小时内回复，超时请再发一条消息。", 1500]
};
const labels = {
  offline: "微信未连接", connecting: "正在连接微信", connected: "微信已连接",
  scan: "请用微信扫一扫", pin: "需要验证", error: "微信连接失败"
};
const modelFields = {model:"对话", "image-model":"生图", "edit-model":"修图", "speech-model":"语音识别"};
let account = "";
try { account = sessionStorage.getItem("account") || ""; } catch {}
const requests = new Set();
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
async function request(path, body, timeout = 15000, binary = false) {
  if (stopped) throw new Error("管理中心会话已结束。");
  const epoch = state?.epoch;
  const controller = new AbortController();
  requests.add(controller);
  const limit = setTimeout(() => controller.abort(), timeout);
  const options = {
    method: body === undefined ? "GET" : "POST",
    headers: {"X-Xbot":"1"}, cache:"no-store", signal:controller.signal
  };
  if (epoch) options.headers["X-Xbot-Epoch"] = epoch;
  if (account) options.headers["X-Xbot-Account"] = account;
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response, data;
  try {
    response = await fetch("/api/" + path, options);
    data = binary && response.ok ? await response.blob() : await response.json();
  } catch (err) {
    if (err.name === "AbortError") throw new Error("等待超时，请检查网络或刷新页面核实结果。");
    throw new Error("无法连接本机服务，请确认 Xbot 正在运行。");
  } finally {
    clearTimeout(limit);
    requests.delete(controller);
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
  const host = setup ? $("setup") : $("settings-host");
  if (modelCard.parentNode !== host) host.append(modelCard);
  $("step1").hidden = !setup;
  ["setup","intro","step2"].forEach(id => { $(id).hidden = !first; });
  $("summary").hidden = first;
  $("jobs-panel").hidden = first && !state.count;
  for (const id of ["home","messages","settings","library","help"]) {
    $(id).hidden = id !== (libraries[route] ? "library" : route);
  }
}

function navigate() {
  if (!state || stopped) return;
  route = tabs.includes(location.hash.slice(1)) ? location.hash.slice(1) : "home";
  if ($("editor").open) $("editor").close();
  if ($("preview").open) $("preview").close();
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
  } else if (route === "home" && $("jobs").open) {
    refreshJobs();
  }
}
window.addEventListener("hashchange", navigate);

let accountOptions = "", adding = false;
function showAccounts() {
  const signature = JSON.stringify(state.accounts);
  if (accountOptions === signature) return;
  const options = state.accounts.map(a => new Option(a.name + (a.connected ? " · 已连接" : ""),a.id));
  if (options.length < 4) options.push(new Option("＋ 添加微信账号","@add"));
  options.push(new Option("修改账号名称","@rename"));
  $("account").replaceChildren(...options);
  $("account").value = account;
  $("account").hidden = false;
  accountOptions = signature;
}
function switchAccount(id,home = false) {
  try { sessionStorage.setItem("account",id); }
  catch {
    $("offline").hidden = false;
    note("offline","浏览器禁止保存当前标签页信息，请允许本机站点存储后切换账号。");
    return;
  }
  stopped = true;
  clearTimeout(timer);
  for (const controller of requests) controller.abort();
  for (const modal of document.querySelectorAll("dialog[open]")) modal.close();
  $("key").value = $("pin").value = "";
  $("stream").replaceChildren();
  $("list").replaceChildren();
  document.body.hidden = true;
  if (home) history.replaceState(null,"","#home");
  location.reload();
}
$("account").onchange = () => {
  const id = $("account").value;
  $("account").value = account;
  if (id !== "@rename" && configDirty && !confirm("切换账号会放弃未保存的模型设置，继续吗？")) return;
  if (id !== "@add" && id !== "@rename") return switchAccount(id);
  adding = id === "@add";
  $("account-title").textContent = adding ? "添加微信账号" : "修改账号名称";
  $("account-tip").hidden = !adding;
  $("account-name").value = adding ? "" : state.accounts.find(a => a.id === account)?.name || "";
  note("account-result");
  $("account-box").showModal();
  $("account-name").focus();
};
$("account-cancel").onclick = () => $("account-box").close();
$("account-form").onsubmit = async e => {
  e.preventDefault();
  if (!text("account-name")) return note("account-result","请输入账号名称。","bad");
  busy($("account-save"),true);
  try {
    const result = await request(adding ? "account-add" : "account-rename",{name:text("account-name")});
    $("account-box").close();
    if (adding) switchAccount(result.id,true);
    else await refresh();
  } catch (err) { note("account-result",err.message,"bad"); }
  finally { busy($("account-save"),false); }
};

function showUsage() {
  const {budget, month_tokens:used, usage_detail:rows} = state;
  note("month-tokens",fmt.format(used));
  $("quota").hidden = $("budget-note").hidden = !budget;
  if (budget) {
    $("quota").max = budget;
    $("quota").value = used;
    $("quota").dataset.full = String(used >= budget);
    note("budget-note","本月上限 " + fmt.format(budget) + " Token" +
      (used >= budget ? "，已用完" : "，剩余 " + fmt.format(budget-used)),used >= budget ? "bad" : "");
  }
  $("show-usage").hidden = !rows.length;
  if (!rows.length) $("usage-breakdown").hidden = true;
  $("usage-rows").replaceChildren(...rows.map(row => {
    const tr = element("tr");
    tr.append(element("td","",row.model),...["calls","input","output"].map(key=>element("td","",fmt.format(row[key]))));
    return tr;
  }));
}
$("show-usage").onclick = () => {
  const open = $("usage-breakdown").hidden;
  $("usage-breakdown").hidden = !open;
  $("show-usage").setAttribute("aria-expanded",String(open));
  $("show-usage").textContent = open ? "收起明细" : "按模型查看";
};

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
  showAccounts();
  showUsage();
  if (!backingUp && !$("fields").disabled) $("restore").disabled = !state.has_backup;
  $("notice").hidden = !state.notice;
  note("notice",state.notice || "");
  $("guide").textContent = state.help || "在微信里发送 /帮助，查看当前可用功能。";
  for (const id of ["count","active","calls","input","output"]) {
    $(id).textContent = fmt.format(state[id] ?? state.usage[id] ?? 0);
  }
  const modelList = document.createDocumentFragment();
  const provider = state.providers.find(p => p.id === state.provider) || state.providers[0];
  if (!configDirty && savedConfig !== configSignature()) loadProfile(provider.id);
  modelList.append(element("dt","","供应商"),element("dd","",provider.label));
  for (const [id,title] of Object.entries(modelFields)) {
    const value = state[id.replace("-","_")] || "";
    if (!value && id !== "model") continue;
    modelList.append(element("dt","",title),element("dd","",value || "未配置"));
  }
  $("current-models").replaceChildren(modelList);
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
  if (route === "home" && $("jobs").open && !jobBusy && Date.now() > nextJobs) refreshJobs();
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
    account = payload.account;
    try { sessionStorage.setItem("account",account); } catch {}
    $("offline").hidden = true;
    render(previous);
  } catch (err) {
    if (run !== stateRun || stopped) return;
    if (!state && account && [400,404,409].includes(err.status)) {
      account = "";
      return refresh();
    }
    $("loading").hidden = true;
    note("service","连接中断","bad");
    $("offline").hidden = false;
    if (err.status === 403) {
      stopped = true;
      for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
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
  roleScopes = [];
  editItem = null;
  importEpoch = null;
  libraryBusy = false;
  $("library").inert = false;
  busy($("apply"),false);
  busy($("older"),false);
  $("older").hidden = $("latest").hidden = true;
  $("role-file").value = $("pin").value = $("key").value = "";
  configDirty = false;
  savedConfig = "";
  clearJobs();
  if ($("preview").open) $("preview").close();
  if ($("account-box").open) $("account-box").close();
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
      !confirm("重新扫码会断开当前微信、取消待处理请求并暂停提醒。更换微信后需单独配置模型。确定继续吗？")) return;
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
let savedConfig = "", backingUp = false;
function configSignature() {
  return JSON.stringify([state.provider,state.profiles,state.budget]);
}
function selected() {
  return state.providers.find(p => p.id === $("provider").value);
}
function savedKey() {
  const p = selected();
  const profile = state.profiles[p.id];
  return !!profile?.configured && (!p.custom || profile.base_url === text("base-url"));
}
function updateKey() {
  $("key").value = "";
  $("key").placeholder = savedKey() ? "已保存，留空保持不变" : "请输入此供应商的 API Key";
  fillModels([]);
}
function loadProfile(id) {
  const p = state.providers.find(v => v.id === id);
  const local = id === "ollama";
  const profile = state.profiles[id] || {};
  savedConfig = configSignature();
  $("provider").replaceChildren(...state.providers.map(v => new Option(v.label,v.id)));
  $("provider").value = id;
  $("key-label").hidden = $("key").hidden = $("key").disabled = $("api-note").hidden = local;
  $("endpoint").hidden = !p.custom;
  $("base-url").required = p.custom;
  $("base-url").disabled = !p.custom;
  $("base-url").value = p.custom ? profile.base_url || p.base_url || "" : "";
  $("provider-hint").hidden = false;
  const info = local ? "请先启动本机 Ollama 并下载所需模型，无需密钥。" :
    p.custom ? "只填写可信的 HTTPS 接口地址。更改地址后请重新输入密钥。" :
    "保存后使用此供应商，其他供应商的密钥和模型设置会保留。";
  note("provider-hint",info);
  updateKey();
  const supports = feature => p.capabilities.includes(feature);
  for (const feature of ["image","edit","speech"]) {
    $(feature+"-field").hidden = $(feature+"-model").disabled = !supports(feature);
  }
  $("extra").hidden = !["image","edit","speech"].some(supports);
  for (const field of Object.keys(modelFields)) {
    $(field).value = $(field).disabled ? "" : profile[field.replace("-","_")] || "";
  }
  const labels = {none:"关闭",minimal:"最低",low:"低",medium:"中",high:"高",xhigh:"极高",max:"最高",
                  enabled:"开启",default:"标准",flex:"弹性",auto:"自动",priority:"优先",standard:"标准",
                  fast:"快速",standard_only:"仅标准"};
  for (const field of ["reasoning","speed"]) {
    const options = p[field].filter(Boolean);
    $(field+"-field").hidden = !options.length;
    $(field).replaceChildren(new Option("供应商默认",""),...options.map(v=>new Option(labels[v] || v,v)));
    $(field).value = profile[field] || "";
  }
  $("budget").value = state.budget || "";
}
$("provider").onchange = () => {
  const limit = $("budget").value;
  loadProfile($("provider").value);
  $("budget").value = limit;
  configDirty = hasChanges();
  note("config-result",configDirty ? "点击保存后启用所选供应商。" : "");
};
function hasChanges() {
  const p = selected();
  if (!p || p.id !== state.provider || text("key") || Number(text("budget")) !== state.budget) return true;
  const saved = state.profiles[p.id] || {};
  if (p.custom && text("base-url") !== (saved.base_url || "")) return true;
  return [...Object.keys(modelFields),"speed","reasoning"].some(id =>
    text(id) !== (saved[id.replace("-","_")] || ""));
}
async function snapshot(action) {
  if (backingUp) return;
  if (action === "backup" && hasChanges()) return note("backup-result","请先保存模型设置，再进行备份。","warn");
  if (action === "backup" && state.has_backup && !confirm("用当前账号已保存的设置覆盖上一次本机备份吗？")) return;
  if (action === "restore" && !confirm("恢复将覆盖当前账号的模型设置、角色、记忆和定时提醒。恢复的提醒会暂停，请按需重新启用。确定继续吗？")) return;
  backingUp = true;
  busy($("fields"),true);
  busy($("backup"),true);
  busy($("restore"),true);
  note("backup-result","处理中…");
  try {
    const result = await request(action,{},45000);
    if (action === "restore") {
      configDirty = false;
      savedConfig = "";
      $("key").value = "";
      note("config-result");
    }
    await refresh();
    note("backup-result",result.message,"good");
  } catch (err) { note("backup-result",err.message,"bad"); }
  finally {
    backingUp = false;
    busy($("fields"),false);
    busy($("backup"),false);
    busy($("restore"),false);
    $("restore").disabled = !state.has_backup;
  }
}
$("backup").onclick = () => snapshot("backup");
$("restore").onclick = () => snapshot("restore");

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
  if (event.target === $("base-url")) updateKey();
  note("config-result");
};
async function configure(action) {
  const p = selected();
  const key = text("key"), model = text("model");
  if (p.custom && !/^https:\/\//i.test(text("base-url"))) {
    note("config-result","请输入以 https:// 开头的接口地址。","bad");
    $("base-url").focus();
    return;
  }
  if (p.id !== "ollama" && !key && !savedKey()) {
    note("config-result","请先输入 API 密钥。","bad");
    $("key").focus();
    return;
  }
  if (action !== "models" && !model) {
    note("config-result","请先选择或填写对话模型。","bad");
    $("model").focus();
    return;
  }
  const payload = {provider:p.id,base_url:p.custom ? text("base-url") : p.base_url};
  if (p.id !== "ollama") payload.key = key;
  if (action !== "models") Object.assign(payload,{
    model,image_model:text("image-model"),edit_model:text("edit-model"),speech_model:text("speech-model"),
    reasoning:text("reasoning"),speed:text("speed"),budget:Number(text("budget"))
  });
  busy($("fields"),true);
  busy($("backup"),true);
  busy($("restore"),true);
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
        savedConfig = "";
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
    busy($("backup"),false);
    busy($("restore"),false);
    $("restore").disabled = !state.has_backup;
    if (action === "models") $("model").focus();
  }
}
$("models").onclick = () => configure("models");
$("test").onclick = () => configure("test");
$("config").onsubmit = event => {event.preventDefault();configure("settings");};

// List views never trust HTML in messages or imported profiles.
let nextLibrary = 0, roleScopes = [];
const roleFields = ["nickname","personality","style","background","memory"];
function roleInput(field) {
  return $(field === "memory" ? "role-memory" : field);
}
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
  if (route === "memory" && item.role_id) {
    const role = roleScopes.find(r => r.id === item.role_id);
    heading.append(element("span","tag",role?.name || "专属记忆"));
  }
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
    const [data,roles] = await Promise.all([request(route),route === "memory" ? request("roles") : null]);
    if (run !== libraryRun) return;
    if (roles) roleScopes = roles.items.filter(r=>r.id).map(r=>({id:r.id,name:r.name}));
    if (!quiet || $("list-result").dataset.level === "retry") note("list-result");
    const signature = JSON.stringify([data.items,roleScopes]);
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
  $("role-extra").hidden = route !== "roles";
  $("role-extra").open = false;
  for (const field of roleFields) roleInput(field).value = item?.[field] || "";
  $("scope-field").hidden = route !== "memory" || !roleScopes.length;
  $("memory-scope").replaceChildren(new Option("全部角色","0"),...roleScopes.map(r=>new Option(r.name,r.id)));
  $("memory-scope").value = String(item?.role_id || 0);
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
  if (route === "roles") for (const field of roleFields) data[field] = roleInput(field).value.trim();
  if (route === "memory") {
    if (!$("memory-scope").value) return note("editor-result","请重新选择适用角色。","bad");
    data.role_id = Number($("memory-scope").value);
  }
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

// Reuse the same scoped download and media preview in history and recent tasks.
const previews = {png:"image/png",jpg:"image/jpeg",jpeg:"image/jpeg",gif:"image/gif",webp:"image/webp",
  mp4:"video/mp4",webm:"video/webm",mov:"video/quicktime",mp3:"audio/mpeg",m4a:"audio/mp4",
  ogg:"audio/ogg",wav:"audio/wav",flac:"audio/flac",txt:"text/plain",md:"text/plain",
  json:"text/plain",csv:"text/plain",tsv:"text/plain"};
let previewURL, previewRun = 0;
function attachment(file) {
  const box = element("div","attachment");
  const a = element("a","file");
  const path = "file?" + new URLSearchParams({id:file.id,account,epoch:state.epoch});
  a.append(icon("down"),element("span","",file.name));
  a.href = "/api/" + path;
  a.download = file.name;
  a.title = "下载 " + file.name;
  box.append(a);
  const ext = file.name.split(".").pop().toLowerCase();
  if (Object.hasOwn(previews,ext)) box.append(action("预览",()=>preview(file,path,previews[ext])));
  return box;
}
function disposePreview() {
  ++previewRun;
  $("preview-body").replaceChildren();
  $("preview-title").textContent = "";
  $("preview-download").removeAttribute("href");
  if (previewURL) URL.revokeObjectURL(previewURL);
  previewURL = "";
}
$("preview-close").onclick = () => $("preview").close();
$("preview").onclose = disposePreview;
async function preview(file,path,mime) {
  disposePreview();
  const run = previewRun;
  const box = $("preview-body");
  $("preview-title").textContent = file.name;
  $("preview-download").href = "/api/" + path;
  $("preview-download").download = file.name;
  box.textContent = "正在读取附件…";
  $("preview").showModal();
  try {
    const data = await request(path,undefined,30000,true);
    if (run !== previewRun || !$("preview").open) return;
    if (mime === "text/plain") {
      const limit = 150000;
      const sample = await data.slice(0,limit).text();
      if (run !== previewRun) return;
      box.replaceChildren(element("pre","",sample));
      if (data.size > limit) box.append(element("small","","仅显示前一部分，下载原件可查看全部。"));
      return;
    }
    const tag = mime.startsWith("image/") ? "img" : mime.split("/")[0];
    const node = element(tag);
    if (tag !== "img") node.controls = true;
    else node.alt = file.name;
    node.onerror = () => {
      if (run === previewRun) box.textContent = "浏览器无法预览此格式，请下载原件。";
    };
    previewURL = URL.createObjectURL(data.slice(0,data.size,mime));
    node.src = previewURL;
    box.replaceChildren(node);
  } catch (err) {
    if (run === previewRun) box.textContent = err.message;
  }
}

let jobRun = 0, jobBusy = false, nextJobs = 0, jobSignature = "";
function clearJobs() {
  ++jobRun;
  jobSignature = "";
  jobBusy = false;
  nextJobs = 0;
  $("job-list").replaceChildren();
  note("job-result");
}
async function jobAction(actionName,id) {
  const warning = actionName === "claim" ? "微信可能已经收到这份结果。确定再发送一次吗？" :
    "取消后将停止回传。已经开始的调用仍可能计费，确定取消吗？";
  if (jobBusy || !confirm(warning)) return;
  const run = ++jobRun;
  jobBusy = true;
  $("job-list").inert = true;
  note("job-result","正在处理…");
  try {
    const response = await request(actionName,{id},60000);
    if (run !== jobRun) return;
    note("job-result",response.message,"good");
    await refreshJobs();
  } catch (err) {
    if (run === jobRun) note("job-result",err.message,"bad");
  } finally {
    jobBusy = false;
    $("job-list").inert = false;
  }
}
function jobRow(job) {
  const row = element("div","job row");
  const info = element("div");
  const status = element("small","",(job.role === "user" ? "我" : "Xbot") + " · " +
    new Date(job.created*1000).toLocaleString("zh-CN",{hour12:false}) + " · " + (delivery[job.state] || "状态待确认"));
  if (job.claimable) status.dataset.level = "warn";
  info.append(status,element("p","",job.text || ""));
  for (const file of job.files || []) info.append(attachment(file));
  row.append(info);
  if (job.claimable) row.append(action("补领到微信",()=>jobAction("claim",job.id),""));
  if (job.cancellable) row.append(action("取消任务",()=>jobAction("job-cancel",job.id),"flat danger"));
  return row;
}
async function refreshJobs() {
  const run = ++jobRun;
  nextJobs = Date.now() + 9000;
  if (!jobSignature) note("job-result","正在读取最近任务…");
  try {
    const {items} = await request("jobs");
    if (run !== jobRun) return;
    if (!jobSignature || $("job-result").dataset.level === "retry") note("job-result");
    const signature = JSON.stringify(items);
    if (signature === jobSignature) return;
    jobSignature = signature;
    $("job-list").replaceChildren(...(items.length ? items.map(jobRow) : [element("p","fine","还没有任务记录。")]));
  } catch (err) {
    if (run === jobRun) note("job-result",err.message,"retry");
  }
}
$("jobs").ontoggle = () => { if ($("jobs").open && !jobBusy) refreshJobs(); };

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
  done:"已完成",cancelled:"已取消",
  queued:"排队中", working:"处理中", interrupted:"处理已中断", sending:"正在发送",
  accepted:"微信接口已受理", unknown:"微信未确认发送"
};
const pending = new Set(["queued","working","sending"]);
function showDelivery(item) {
  item.label.textContent = item.state === "done" ? "" : delivery[item.state] || "";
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
      body.append(attachment(file));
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
  const message = (state?.active ? "仍有请求正在处理。" : "") +
    "退出后所有账号都将停止收发消息和执行提醒。只想关闭管理中心时，直接关闭此标签页即可。确定退出吗？";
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

