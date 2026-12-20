import { state } from "./state.js";
import { accountChanged } from "./auth.js";

const endpoint = "/settings/model";
const switchHint = "测试通过后才切换。后续问题和相关书摘将发往所选服务。";
const scopeNames = new Map([
  ["ask","普通问答"], ["tutor","深入查证与导师讲解"], ["practice","读后练习"],
  ["feynman","讲解练习"], ["quiz","小测"], ["rewrite","问题改写"]
]);

function isAddress(value) {
  if (typeof value !== "string" || !/^https?:\/\/[^/?#\s]+[^?#\s]*$/.test(value)) return false;
  try {
    const url = new URL(value);
    return !url.username && !url.password;
  } catch {
    return false;
  }
}

function matches(a,b) {
  return a.replace(/\/+$/,"") === b.replace(/\/+$/,"");
}

function validStatus(data) {
  return ["custom","default"].includes(data?.source) && typeof data.has_key === "boolean" &&
    (data.base_url === "" || isAddress(data.base_url)) && typeof data.model === "string" &&
    Array.isArray(data.allowed_base_urls) && data.allowed_base_urls.every(isAddress) &&
    ["server","session"].includes(data.persistence) && Array.isArray(data.scopes) &&
    data.scopes.every(scope=>typeof scope==="string");
}

async function sameAccount(user,options) {
  const response = await fetch("/auth/me",options);
  if (response.status===401) return false;
  if (!response.ok) throw new Error();
  const account = (await response.json()).user;
  return !!user?.username && account?.username===user.username;
}

const modelIssues = new Map([
  ["authentication","认证未通过，请核对模型密钥。"],
  ["permission","服务拒绝访问，请检查模型权限。"],
  ["billing","服务要求付费，请查看服务商的余额和账单。"],
  ["rate","服务限制了请求，请稍后再试或检查用量限制。"],
  ["parameters","请求不兼容，请核对模型名和参数。"],
  ["endpoint","找不到模型或接口，请核对地址和模型名。"],
  ["timeout","连接超时，请稍后重试。"],
  ["network","连接失败，请检查服务地址和网络。"],
  ["provider","模型服务暂时不可用，请稍后再试。"],
  ["response","未获得有效回复，请核对接口兼容性。"],
]);

function failure(method,status,issue) {
  if (status===502 && modelIssues.has(issue)) return modelIssues.get(issue);
  if (status===401) return "请重新登录后再试。";
  if (status===429) return "操作太频繁，请稍后再试。";
  if (method==="GET") return "暂时无法读取模型设置。你仍可调整阅读偏好。";
  if (method==="POST") return "当前连接测试失败，请检查服务和密钥。";
  if (method==="DELETE") return "未能恢复默认连接，请稍后重试。";
  if (status===403) return "没有权限保存此连接，请检查服务地址或联系管理员。";
  return "测试并保存失败，请核对地址、模型名和密钥。";
}

export function bindModelSettings(panel) {
  panel.innerHTML = `
    <div class="model-scroll">
      <div id="model-current" hidden>
        <div id="model-active">
          <div class="model-heading"><span id="model-source"></span><span id="model-configured"></span></div>
          <strong id="model-effective"></strong>
          <p id="model-endpoint"></p>
          <p id="model-range"></p>
          <p id="model-duration"></p>
        </div>
        <label id="model-thinking-row" hidden>
          <span>深度思考<small id="model-thinking-range"></small></span>
          <input id="model-thinking" type="checkbox" role="switch" aria-label="深度思考">
        </label>
        <p id="model-probe">测试只发一条短消息，不含书摘，可能产生少量费用。</p>
        <div class="model-actions" id="model-actions">
          <button id="model-test" class="btn secondary">测试当前连接</button>
          <button id="model-reset" class="btn ghost">恢复默认</button>
        </div>
        <div id="model-confirm" role="group" aria-labelledby="model-question" hidden>
          <strong id="model-question">恢复应用默认连接？</strong>
          <p>当前账户的自定义连接和密钥将被移除。书籍、对话和阅读偏好不受影响。</p>
          <div class="model-actions">
            <button id="model-cancel" class="btn secondary">取消</button>
            <button id="model-restore" class="btn">确认恢复</button>
          </div>
        </div>
      </div>
      <form id="model-editor" autocomplete="off" novalidate hidden>
        <div class="model-heading"><h3>编辑连接</h3><span id="model-draft"></span></div>
        <label for="model-address">服务地址</label>
        <div class="model-location">
          <input id="model-address" type="url" autocomplete="off" autocapitalize="off"
            spellcheck="false" required placeholder="输入服务地址" aria-describedby="model-address-tip">
          <select id="model-choices" aria-label="选择支持的服务地址"></select>
        </div>
        <p id="model-address-tip"></p>
        <label for="model-name">模型名</label>
        <input id="model-name" autocomplete="off" autocapitalize="off" spellcheck="false" required placeholder="输入服务商提供的模型名">
        <label for="model-key">新 API 密钥</label>
        <div class="model-secret">
          <input id="model-key" type="password" autocomplete="off" autocapitalize="off" spellcheck="false"
            required placeholder="输入新密钥" aria-describedby="model-key-tip">
          <button id="model-see" type="button" aria-controls="model-key" aria-label="显示新密钥">显示</button>
        </div>
        <p id="model-key-tip">已存密钥不会显示。每次保存都需重新输入。</p>
      </form>
    </div>
    <div class="model-bottom">
      <p id="model-status" role="status" aria-live="polite"></p>
      <button class="btn secondary" id="model-retry" hidden>重新读取</button>
      <button class="btn" id="model-save" type="submit" form="model-editor" hidden>测试并保存</button>
    </div>`;
  const get = name=>panel.querySelector("#model-"+name);
  const form = get("editor"), address = get("address"), name = get("name"), key = get("key");
  const status = get("status"), save = get("save"), see = get("see");
  const choices = get("choices");
  let active, pending, keyAddress;
  const thinking=get("thinking");
  thinking.onchange=()=>{
    if (pending || !active?.thinking_scopes?.length || !state.setThinking(thinking.checked)) {
      thinking.checked=state.thinking;
      message("error","无法保存思考偏好，请允许此网站使用本地存储。");
      return;
    }
    message("","");
  };
  window.addEventListener("storage",()=>{
    if (active && !thinking.disabled) thinking.checked=state.thinking;
  });

  function message(kind,text) {
    status.dataset.kind = kind;
    status.textContent = text;
  }

  function reveal(visible) {
    key.type = visible ? "text" : "password";
    see.textContent = visible ? "隐藏" : "显示";
    see.setAttribute("aria-label",see.textContent+"新密钥");
  }

  function forgetKey() {
    reveal(false);
    key.value = "";
    keyAddress = null;
    see.disabled = true;
  }

  function clear() {
    pending?.abort();
    pending = null;
    active = null;
    forgetKey();
    form.reset();
    for (const el of panel.querySelectorAll("[aria-invalid]")) el.removeAttribute("aria-invalid");
    for (const id of ["source","configured","effective","endpoint","range","duration","draft","address-tip","choices"]) {
      get(id).replaceChildren();
    }
    get("current").hidden = form.hidden = get("probe").hidden = save.hidden = true;
    get("confirm").hidden = get("retry").hidden = true;
    get("actions").hidden = false;
    message("","");
  }

  function controls() {
    const busy = !!pending || !get("retry").hidden;
    const editable = !!active?.allowed_base_urls.length;
    for (const el of panel.querySelectorAll("button")) el.disabled = busy;
    get("retry").disabled = !!pending;
    get("test").disabled = busy || !active?.base_url;
    thinking.disabled=busy || !active?.thinking_scopes?.length;
    address.disabled = choices.disabled = name.disabled = key.disabled = save.disabled = busy || !editable;
    see.disabled = busy || !key.value;
    get("reset").hidden = active?.source!=="custom";
  }

  function render(data,fill) {
    active = data;
    const supported=Array.isArray(data.thinking_scopes) ? data.thinking_scopes.filter(s=>s==="ask" || s==="tutor") : [];
    get("thinking-row").hidden=!supported.length;
    thinking.checked=!!supported.length && state.thinking;
    get("thinking-range").textContent=supported.length===1 ? (supported[0]==="ask"?"仅普通问答":"仅深入查证") : "";
    const custom = data.source==="custom";
    get("source").textContent = custom ? "当前生效 · 自定义" : "当前生效 · 应用默认";
    get("configured").textContent = data.has_key ? "已配置密钥" : "未配置密钥";
    get("effective").textContent = data.model || "未配置模型";
    get("endpoint").textContent = data.base_url || "此地址未开放连接测试";
    const scopes = data.scopes.map(scope=>scopeNames.get(scope) || "其他服务");
    get("range").textContent = "适用范围　"+(scopes.join("、") || "暂无");
    get("duration").textContent = data.persistence==="server"
      ? "按账号保存在服务器，直到更改或恢复默认。"
      : "同一账号共享自定义连接，保存 1 小时。到期或服务重启后恢复默认。共用账号请勿填写私人密钥。";
    choices.replaceChildren(new Option("选择",""),...data.allowed_base_urls.map(url=>new Option(url,url)));
    get("address-tip").textContent = data.allowed_base_urls.length
      ? "支持 "+data.allowed_base_urls.length+" 个地址，切换地址会清空新密钥。" : "当前没有可选地址，暂时无法自定义连接。";
    if (fill) {
      address.value = data.allowed_base_urls.find(url=>matches(url,data.base_url)) || "";
      name.value = data.model;
      forgetKey();
      get("draft").textContent = "";
    }
    get("current").hidden = get("probe").hidden = form.hidden = save.hidden = false;
  }

  function confirmReset(show) {
    get("confirm").hidden = !show;
    get("actions").hidden = form.hidden = save.hidden = get("probe").hidden = show;
    message("","");
    if (show) {
      forgetKey();
      get("cancel").focus();
    } else get("reset").focus();
  }

  async function request(method,body) {
    if (pending || panel.hidden) return;
    const user = state.currentUser;
    const controller = new AbortController();
    pending = controller;
    const timeout = setTimeout(()=>controller.abort(),30000);
    const current = ()=>pending===controller && state.currentUser===user && panel.closest("dialog").open;
    const testing = method==="POST";
    const saving = method==="PUT", restoring = method==="DELETE";
    const url = testing ? endpoint+"/test" : endpoint;
    const options = {signal:controller.signal,mode:"same-origin",redirect:"error",cache:"no-store"};
    get("retry").hidden = true;
    controls();
    message("busy",saving?"正在测试新连接，通过后保存…":restoring?"正在恢复默认连接…":
      testing?"正在测试当前连接…":"正在读取当前连接…");
    try {
      const same = await sameAccount(user,options);
      if (!current()) return;
      if (!same) {
        clear();
        accountChanged();
        return;
      }
      const headers = body ? {"Content-Type":"application/json"} : {};
      const response = await fetch(url,{...options,method,headers,body});
      if (!current()) return;
      if (response.status===409 && method!=="GET") {
        message("busy","连接设置已变化，正在重新读取…");
        const latest = await fetch(endpoint,options);
        if (!current()) return;
        if (latest.status!==200) throw new Error();
        const status = await latest.json();
        if (!current()) return;
        if (!validStatus(status) || controller.signal.aborted) throw new Error();
        render(status,true);
        message("error","连接设置已变化，已重新读取。请核对后再操作。");
        return;
      }
      if (!response.ok) {
        message("error",failure(method,response.status,response.headers?.get?.("X-Model-Issue")));
        get("retry").hidden = !!active;
        return;
      }
      const data = await response.json();
      if (!current()) return;
      if (controller.signal.aborted || response.status!==200 || !validStatus(data) ||
        (saving && (data.source!=="custom" || !data.has_key ||
          !matches(data.base_url,address.value.trim()) || data.model!==name.value.trim())) ||
        (restoring && data.source!=="default")) {
        throw new Error();
      }
      render(data,!testing);
      if (saving) message("success","测试通过，已保存并生效。");
      else if (testing) message("success","当前连接正常。编辑内容未提交。");
      else if (restoring) message("success","已恢复应用默认连接。");
      else message("",switchHint);
    } catch {
      if (!current()) return;
      const reason = controller.signal.aborted ? "请求超时。" : "暂时无法确认结果。";
      message("error",reason+"请重新读取当前连接。");
      if (active) {
        get("source").textContent = "上次读取 · 待确认";
        save.hidden = true;
      }
      get("retry").hidden = false;
    } finally {
      clearTimeout(timeout);
      if (current()) {
        pending = null;
        controls();
      }
    }
  }

  function invalid(field,text) {
    forgetKey();
    message("error",text);
    field.setAttribute("aria-invalid","true");
    field.focus();
  }

  choices.onchange = ()=>{
    if (!choices.value) return;
    address.value = choices.value;
    choices.selectedIndex = 0;
    address.dispatchEvent(new Event("input",{bubbles:true}));
    address.focus();
    address.setSelectionRange(0,0);
  };
  form.oninput = ({target})=>{
    if (target===address) forgetKey();
    if (target===key) {
      if (key.value) keyAddress = address.value;
      else forgetKey();
    }
    target.removeAttribute("aria-invalid");
    get("draft").textContent = "尚未保存";
    if (get("retry").hidden) message("",switchHint);
    controls();
  };
  form.onsubmit = event=>{
    event.preventDefault();
    if (pending || !active || form.hidden || save.disabled) return;
    if (key.value && keyAddress!==address.value) {
      return invalid(key,"服务地址已变更，请重新填写新密钥。");
    }
    const base_url = active.allowed_base_urls.find(url=>matches(url,address.value.trim()));
    if (!base_url) return invalid(address,"请选择列表中支持的服务地址。");
    const model = name.value.trim();
    if (!model) return invalid(name,"请输入模型名。");
    const api_key = key.value.trim();
    if (!api_key || /[\s•●＊∗…*]|^x{4,}$/i.test(api_key) || api_key===model) {
      return invalid(key,"请填写完整的新密钥。");
    }
    forgetKey();
    request("PUT",JSON.stringify({base_url,model,api_key}));
  };
  see.onclick = ()=>reveal(key.type==="password" && !!key.value);
  get("test").onclick = ()=>{
    reveal(false);
    request("POST","{}");
  };
  get("reset").onclick = ()=>confirmReset(true);
  get("cancel").onclick = ()=>confirmReset(false);
  get("restore").onclick = ()=>{
    confirmReset(false);
    request("DELETE");
  };
  function open() {
    clear();
    panel.querySelector(".model-scroll").scrollTop = 0;
    request("GET");
  }
  get("retry").onclick = open;
  return {open,clear};
}
