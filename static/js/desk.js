import { bindDivider, defaults, fit, maxWidth, panel, readPrefs, savePrefs, toggleFocus } from "./layout.js";
import { icon, landscape, populateIcons } from "./illustrations.js";
import { bindPosition } from "./position.js";
import { bindModelSettings } from "./model-settings.js";
import { startNewSession } from "./sessions.js";
import { renderScopeChips, shortBookName } from "./scope.js";
import { setPendingPassage } from "./reader.js";
import { input, readerBody, state } from "./state.js";

const $ = selector => document.querySelector(selector);
const all = selector => document.querySelectorAll(selector);
const root = document.documentElement;
const prefs = readPrefs();
const width = () => root.clientWidth;
let view = "desk", tab = "reader", sideTab = "chat";
let shelf = "books";
let opener;
let maximized = false;
let fixedProof = false;
let previousCite;
let priorScroll;

function save() {
  $("#pref-status").textContent = savePrefs(null,prefs)
    ? "偏好仅保存在此浏览器" : "浏览器未允许保存，偏好仅本次有效";
}

function buttonLabel(button, name, selected) {
  button.title = name;
  button.setAttribute("aria-label",name);
  button.setAttribute("aria-pressed",String(selected));
}

function paint() {
  const fitted = fit(prefs, width());
  const visible = panel(view, tab, width());
  root.dataset.panel = visible;
  root.dataset.theme = prefs.theme;
  root.style.setProperty("--reading-font","var(--" + prefs.font + ")");
  root.style.setProperty("--reading-size",prefs.size + "px");
  root.style.setProperty("--leading",prefs.line);
  for (const side of ["left","right"]) {
    const name = side === "left" ? "书库" : "问答";
    const divider = $("#split-"+side);
    const size = fitted[side];
    root.style.setProperty("--"+side, size + "px");
    divider.hidden = !size || visible !== "all";
    divider.title = "拖动调整" + name + "宽度，方向键微调，双击或回车复位";
    divider.setAttribute("aria-valuemin", side === "left" ? 208 : 312);
    divider.setAttribute("aria-valuemax", maxWidth(side,prefs,width()));
    divider.setAttribute("aria-valuenow", size);
    buttonLabel($("#toggle-"+side), (size?"收起":"展开")+name,!!size);
  }
  buttonLabel($("#focus-mode"),prefs.focus?"退出专注阅读":"专注阅读",prefs.focus);
  $("#shelf").hidden = visible !== "library" && !(visible === "all" && fitted.left);
  $("#reader").hidden = !["all","reader"].includes(visible);
  $("#assistant").hidden = visible === "all" ? !fitted.right : !["chat","sources"].includes(visible);
  const assistant = $("#assistant");
  assistant.classList.toggle("full-chat", maximized && !assistant.hidden);
  assistant.classList.toggle("proof-open", sideTab === "sources");
  $("#chat-panel").hidden = false;
  $("#sources").hidden = sideTab !== "sources";
  $(".primary [data-go=reader]").setAttribute("aria-pressed",view==="desk");
  $(".primary [data-go=library]").setAttribute("aria-pressed",view==="library");
  all("#assistant [data-go]").forEach(btn=>btn.setAttribute("aria-pressed",btn.dataset.go===sideTab));
  all(".mobile-tabs button").forEach(btn=>btn.setAttribute("aria-pressed",btn.dataset.go===visible));
  $(".app").classList.toggle("focused",prefs.focus);
  all("#reading-panel [name]").forEach(field=>{
    if (field.type==="checkbox") field.checked = !prefs[field.name];
    else field.value = prefs[field.name];
    const output = field.parentNode.querySelector("output");
    if (output) output.value = field.value + (field.name === "size" ? " px" : "");
  });
}

function navigate(target) {
  if (target !== "sources" && sideTab === "sources") {
    sideTab="chat";
    fixedProof=false;
    $("#pin-proof").setAttribute("aria-pressed","false");
    $("#pin-proof").textContent="固定";
  }
  if (!["chat","sources"].includes(target) && maximized) maximize(false);
  view = target === "library" ? "library" : "desk";
  if (view === "desk") tab = target;
  if (["chat","sources"].includes(target)) {
    sideTab = target;
    if (width() >= 1024 && (prefs.focus || prefs.hideRight)) {
      prefs.focus = prefs.hideRight = false;
      save();
    }
  }
  if (view === "library") setShelf("books");
  paint();
}

function setShelf(which) {
  shelf = which;
  $("#books-pane").hidden = shelf !== "books";
  $("#notes-pane").hidden = shelf !== "notes";
  all("[data-shelf]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.shelf===shelf));
}

function search() {
  const list = all(".book-node");
  const q = $("#book-search").value.trim().toLowerCase();
  let matches = 0;
  list.forEach(item=>{
    item.hidden = !item.dataset.book.toLowerCase().includes(q);
    if (!item.hidden) matches++;
  });
  $("#no-books").hidden = !list.length || !!matches;
  $("#book-count").textContent = list.length || "";
  $("#resume").hidden = !state.selectedBook || !!q;
}

function bookChanged() {
  const name = state.selectedBook;
  $("#resume strong").textContent = name.replace(/\.[^.]+$/, "");
  $("#scope-name").textContent = name ? shortBookName(name) : "尚未选书";
  $("#scope-name").title = name;
  for (const id of ["go","add-book","new-session","problem"]) $("#"+id).disabled = !name;
  all("nav [data-go]:not([data-go=library])").forEach(btn=>btn.disabled=!name);
  search();
  if (!name) navigate("library");
}

function bindShelf() {
  all("[data-shelf]").forEach(b=>b.onclick=()=>setShelf(b.dataset.shelf));
  $("#book-search").oninput = search;
  $("#book-search").addEventListener("keydown",e=>{
    if (e.key === "Escape" && e.target.value) {
      e.preventDefault();
      e.target.value = "";
      search();
    }
  });
  $("#resume").onclick = () => navigate("reader");
  $("#choose-file").onclick = () => $("#book-file").click();
  $("#book-list").addEventListener("click", e=>{
    if (e.target.closest(".book-select")) {
      $("#book-search").value = "";
      search();
      navigate("reader");
    }
    if (e.target.closest(".session-main,.book-add")) navigate("chat");
    if (e.target.closest(".choose-import")) $("#open-import").click();
  });
  document.addEventListener("book-changed", bookChanged);
  document.addEventListener("desk-go", e=>{
    if (e.detail==="sources" && sideTab!=="sources") {
      priorScroll = $("#thread").scrollTop;
    }
    if (e.detail==="sources" && document.activeElement?.matches(".cite,.explore-turn")) previousCite=document.activeElement;
    navigate(e.detail);
    if (e.detail==="sources" && width()<740 && previousCite?.isConnected) previousCite.scrollIntoView({block:"center"});
  });
  document.addEventListener("draft-changed", e=>{
    setPendingPassage(e.detail);
    renderScopeChips();
  });
  $("#new-session").onclick = () => { navigate("chat"); startNewSession(); };
  const hits = () => {
    $("#hit-count").textContent = $(".hit") ? all("#sources-list .hit").length : "";
  };
  new MutationObserver(hits).observe($("#sources-list"), {childList:true});
  const prompts = ["这本书的核心观点是什么？","帮我梳理全书的结构","列出值得细读的段落"];
  const thread = $("#thread");
  new MutationObserver(()=>{
    const empty = thread.querySelector(":scope > .empty");
    if (!empty || !state.selectedBook || empty.classList.contains("loading")) return;
    empty.className = "invitation";
    empty.innerHTML = landscape + "<h2>从这本书开始提问</h2><p>回答附有引证，可随时对照原文。</p>";
    for (const prompt of prompts) {
      const b = document.createElement("button");
      b.textContent = prompt;
      b.insertAdjacentHTML("beforeend",icon("arrow"));
      b.onclick = () => {
        input.setRangeText(prompt,input.selectionStart,input.selectionEnd,"end");
        input.focus();
      };
      empty.append(b);
    }
  }).observe(thread,{childList:true});
}

function bindSettings() {
  const box = $("#settings");
  box.innerHTML = `
    <header><h2 id="settings-title">设置</h2><button title="关闭设置" class="icon-btn" id="close-settings"><i data-icon="close"></i></button></header>
    <div class="settings-tabs" role="group" aria-label="设置类别">
      <button id="reading-tab" aria-controls="reading-panel" aria-pressed="true"><i data-icon="book"></i>阅读偏好</button>
      <button id="model-tab" aria-controls="model-panel" aria-pressed="false"><i data-icon="settings"></i>模型服务</button>
    </div>
    <section id="reading-panel" aria-labelledby="reading-tab">
    <div class="pref-body">
      <div class="sample">读到这里，停下来想一想。<br>在文字之间，留一点空白。</div>
      <label>正文字体<select name="font"><option value="serif">宋体 · 衬线</option><option value="sans">黑体 · 无衬线</option></select></label>
      <label>字号<input name="size" type="range" min="14" max="24"><output></output></label>
      <label>行距<input name="line" type="range" min="1.5" max="2.3" step="0.1"><output></output></label>
      <label>配色<select name="theme"><option value="paper">暖纸</option><option value="white">素白</option><option value="night">夜读</option></select></label>
      <h3>桌面布局</h3>
      <label>显示书库<input type="checkbox" name="hideLeft"></label>
      <label>显示问答与引证<input type="checkbox" name="hideRight"></label>
      <button id="reset-layout">还原栏宽与布局</button>
    </div>
    <footer><span id="pref-status">偏好仅保存在此浏览器</span><button id="reset-prefs">恢复默认</button></footer>
    </section>
    <section id="model-panel" aria-labelledby="model-tab" hidden></section>`;
  const model = bindModelSettings($("#model-panel"));
  function switchPanel(showModel) {
    if ($("#reading-panel").hidden === showModel) return;
    $("#reading-panel").hidden = showModel;
    $("#model-panel").hidden = !showModel;
    $("#reading-tab").setAttribute("aria-pressed",String(!showModel));
    $("#model-tab").setAttribute("aria-pressed",String(showModel));
    if (showModel) model.open();
    else model.clear();
  }
  $("#model-tab").onclick = () => switchPanel(true);
  $("#reading-tab").onclick = () => switchPanel(false);
  $("#reading-panel").addEventListener("input",({target:field})=>{
    if (field.type === "checkbox") {
      prefs.focus = false;
      prefs[field.name] = !field.checked;
    } else prefs[field.name] = field.type==="range" ? field.valueAsNumber : field.value;
    paint();
    document.dispatchEvent(new Event("type-changed"));
    save();
  });
  for (const id of ["open-settings","type-settings"]) $("#"+id).onclick = e=>{
    opener=e.currentTarget;
    box.showModal();
    $(".pref-body").scrollTop=0;
    $("#close-settings").focus();
  };
  box.onclick = e=>{if (e.target === box) box.close();};
  $("#close-settings").onclick = () => box.close();
  box.onclose = () => {
    switchPanel(false);
    if (!$("#auth-gate").classList.contains("open")) opener?.focus();
  };
  window.addEventListener("pagehide",()=>{if (box.open) box.close(); switchPanel(false);});
  new MutationObserver(()=>{if (box.open) box.close();}).observe($("#current-user"),{childList:true});
  $("#reset-prefs").onclick = () => {
    Object.assign(prefs,defaults);
    paint();
    document.dispatchEvent(new Event("type-changed"));
    save();
  };
  $("#reset-layout").onclick = () => {
    for(const name of ["left","right","hideLeft","hideRight","focus"]) prefs[name]=defaults[name];
    paint();
    save();
  };
}

function bindOverlays() {
  const account = $("#account");
  document.addEventListener("click",e=>{if (!account.contains(e.target)) account.open=false;});
  const overlays = [
    ["auth-gate","auth-user"],["confirm-backdrop","confirm-cancel"],
    ["import-drawer","close-import"],["page-sheet","close-page-sheet"],["note-sheet","close-note-sheet"]
  ];
  let shown, previous;
  function sync() {
    const target = overlays.find(([id])=>$("#"+id).classList.contains("open"));
    if (target && !shown) previous = document.activeElement;
    if (target?.[0] === "auth-gate" && $("#settings").open) $("#settings").close();
    $(".app").inert = !!target;
    for (const [id] of overlays) $("#"+id).inert = id!==target?.[0];
    if (target === shown) return;
    shown=target;
    if (shown) $("#"+shown[1]).focus();
    else if (previous?.isConnected) previous.focus({preventScroll:true});
  }
  const observer = new MutationObserver(sync);
  for(const [id] of overlays) observer.observe($("#"+id),{attributes:true,attributeFilter:["class","aria-hidden"]});
  document.addEventListener("keydown",e=>{
    if (e.key!=="Escape" || e.defaultPrevented || $("#settings").open) return;
    if (shown) {
      if (shown[0]!=="auth-gate") $("#"+shown[1]).click();
    } else if (account.open) {
      account.open=false;
      account.querySelector("summary").focus();
    } else if (view==="library" && state.selectedBook) navigate("reader");
    else if (prefs.focus) $("#focus-mode").click();
  });
}

export function bindDesk() {
  bindSettings();
  bindWorkspace();
  bindOverlays();
  $(".auth-card").insertAdjacentHTML("afterbegin",landscape);
  populateIcons(document);
  bindShelf();
  bindPosition();
  $("#question-size").onclick = ({currentTarget:button}) => {
    const expand = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded",String(expand));
    button.textContent = expand ? "收起" : "展开";
    input.focus({preventScroll:true});
  };
  all("[data-go]").forEach(btn=>btn.onclick=()=>{
    if (btn.dataset.go==="sources") document.dispatchEvent(new CustomEvent("desk-go",{detail:"sources"}));
    else if (btn.dataset.go==="chat" && sideTab==="sources") closeProof(false);
    else navigate(btn.dataset.go);
  });
  for (const side of ["left","right"]) {
    const name = side==="left"?"hideLeft":"hideRight";
    $("#toggle-"+side).onclick = () => {
      if (prefs.focus) {
        prefs.focus = false;
        prefs.hideLeft = prefs.hideRight = true;
      }
      prefs[name] = !prefs[name];
      paint();
      save();
    };
    bindDivider($("#split-"+side),side,prefs,width,paint,save);
  }
  $("#focus-mode").onclick=()=>{
    toggleFocus(prefs);
    paint();
    save();
    if (prefs.focus) readerBody.focus({preventScroll:true});
  };
  window.addEventListener("resize",paint);
  const viewport = window.visualViewport;
  function resize() {
    root.style.setProperty("--height",Math.round(viewport.height)+"px");
  }
  if (viewport) {
    viewport.addEventListener("resize",resize);
    resize();
  }
  paint();
}

function maximize(value) {
  maximized=value;
  const btn=$("#maximize-chat");
  btn.innerHTML=icon(value?"restore":"expand");
  buttonLabel(btn,value?"还原问答":"最大化问答",value);
  paint();
}

function closeProof(restore=true) {
  if (sideTab!=="sources") return;
  navigate("chat");
  if (priorScroll!=null && width()<740) $("#thread").scrollTop=priorScroll;
  if (restore && previousCite?.isConnected) {
    previousCite.focus({preventScroll:true});
    document.dispatchEvent(new Event("dismiss-preview"));
  }
  previousCite=null;
  priorScroll=null;
}

function bindWorkspace() {
  bindQuestionHeight();
  $("#maximize-chat").onclick=()=>maximize(!maximized);
  $("#pin-proof").onclick=e=>{
    fixedProof=!fixedProof;
    e.currentTarget.setAttribute("aria-pressed",String(fixedProof));
    e.currentTarget.textContent=fixedProof?"取消固定":"固定";
  };
  $("#close-proof").onclick=()=>closeProof();
  document.addEventListener("pointerdown",e=>{
    if (sideTab!=="sources" || fixedProof || e.target.closest("#sources,.cite,.explore-turn,.divider,.mobile-tabs,#assistant .bar,#cite-preview")) return;
    if (e.target.closest(".app")) closeProof(false);
  });
  document.addEventListener("keydown",e=>{
    if (e.key!=="Escape" || e.defaultPrevented || $(".app").inert || $("#settings").open || !$("#cite-preview").hidden) return;
    if (sideTab==="sources") closeProof();
    else if (maximized) maximize(false);
    else return;
    e.preventDefault();
  });
  document.addEventListener("draft-changed",()=>closeProof(false));
  document.addEventListener("proof-reset",()=>{
    closeProof(false);
    previousCite=null;
    if (!state.currentUser && maximized) maximize(false);
  });
}

function bindQuestionHeight() {
  const edge=$("#question-edge");
  let drag;
  function resize(height) {
    const max=Math.max(44,Math.min($("#chat-panel").clientHeight-226,320));
    const value=Math.max(44,Math.min(height,max))+"px";
    if (width()<1024) {
      input.style.setProperty("--compact-height",value);
      $("#question-size").setAttribute("aria-expanded","false");
      $("#question-size").textContent="展开";
    } else input.style.height=value;
  }
  new ResizeObserver(()=>{
    if (!input.offsetHeight) return;
    edge.setAttribute("aria-valuenow",input.offsetHeight);
    edge.setAttribute("aria-valuemin","44");
    const panel=$("#chat-panel").clientHeight;
    edge.setAttribute("aria-valuemax",Math.max(44,Math.round(Math.min(panel-226,320,panel*.42))));
  }).observe(input);
  edge.onpointerdown=e=>{
    if (e.button!==0) return;
    edge.setPointerCapture(e.pointerId);
    drag={id:e.pointerId,top:e.clientY,height:input.offsetHeight};
    e.preventDefault();
  };
  edge.onpointermove=e=>{
    if (drag?.id===e.pointerId) resize(drag.height+drag.top-e.clientY);
  };
  edge.onlostpointercapture=()=>{drag=null;};
  edge.ondblclick=()=>{input.style.height="";input.style.removeProperty("--compact-height");};
  edge.onkeydown=e=>{
    const delta={ArrowUp:18,ArrowDown:-18,Home:-500,End:500}[e.key];
    if (!delta) return;
    e.preventDefault();
    resize(input.offsetHeight+delta);
  };
}
