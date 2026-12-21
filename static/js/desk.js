import { pairLibrary } from "./docking.js";
import { syncReading, bindReading, bindDivider, panes, workspaceColumns, panel, readPrefs, savePrefs, toggleFocus } from "./layout.js";
import { icon, landscape, populateIcons } from "./illustrations.js";
import { bindWorkbench } from "./workbench.js";
import { bindPosition } from "./position.js";
import { bindModelSettings } from "./model-settings.js";
import { bindCredentials } from "./credentials.js";
import { startNewSession } from "./sessions.js";
import { shortBookName } from "./scope.js";
import { input, readerBody, state } from "./state.js";

const $ = selector => document.querySelector(selector);
const all = selector => document.querySelectorAll(selector);
const root = document.documentElement;
const prefs = readPrefs();
const width = () => root.clientWidth;
let view = "desk", tab = "reader";
let shelf = "books", reading=false;
let maximized = false;
let comparison=null;
const columns=()=>workspaceColumns(prefs,width(),comparison);

function save() {
  $("#pref-status").textContent = savePrefs(null,prefs)
    ? "" : "浏览器未允许保存，偏好仅本次有效";
}

function buttonLabel(button, name, selected) {
  button.title = name;
  button.setAttribute("aria-label",name);
  button.setAttribute("aria-pressed",String(selected));
}

function markNavigation() {
  const note=$("#note-sheet").classList;
  const notebook=note.contains("open") && !note.contains("in-place");
  $(".primary [data-go=reader]").setAttribute("aria-pressed",!notebook && view==="desk");
  $(".primary [data-go=library]").setAttribute("aria-pressed",!notebook && view==="library");
}

function paint() {
  const fitted=columns();
  const visible=panel(view,tab,width());
  const full=maximized && visible==="all" && fitted.right>0;
  const hideReader=full || !["all","reader"].includes(visible);
  const hideChat=visible==="all" ? !fitted.right : !["chat","sources"].includes(visible);
  if ((hideReader && !$("#reader").hidden) || (hideChat && !$("#assistant").hidden)) {
    document.dispatchEvent(new Event("reading-leave"));
  }
  root.dataset.panel=visible;
  syncShelf();
  root.style.setProperty("--proof",fitted.proof+"px");
  readerBody.style.setProperty("--page-inset-reduction",visible==="all" && fitted.proof?fitted.squeeze/2+"px":"0px");
  syncReading(prefs);
  for (const side of ["left","right"]) {
    const left=side==="left", proof=!left && fitted.proof;
    const name=left?"书库":proof?"原文对照":"问答";
    const divider=$("#split-"+side);
    const size=proof || fitted[side];
    root.style.setProperty("--"+side,fitted[side]+"px");
    divider.hidden=!size || visible!=="all" || full;
    divider.title="拖动调整"+name+"宽度，方向键微调，回车收起，双击复位";
    divider.setAttribute("aria-label",name+"宽度");
    divider.setAttribute("aria-controls",left?"shelf":proof?"sources":"assistant");
    divider.setAttribute("aria-valuemin",panes[side].min);
    divider.setAttribute("aria-valuemax",left?fitted.maxLeft:fitted.maxRight);
    divider.setAttribute("aria-valuenow",size);
    buttonLabel($("#toggle-"+side),(size?"收起":"展开")+(left?"书库":"问答"),!!size);
  }
  buttonLabel($("#focus-mode"),prefs.focus?"退出专注阅读":"专注阅读",prefs.focus);
  $("#shelf").hidden = full || visible !== "library" && !(visible === "all" && fitted.left);
  $("#reader").hidden = hideReader;
  $("#assistant").hidden = hideChat;
  const assistant = $("#assistant");
  assistant.classList.toggle("full-chat", maximized && !assistant.hidden);
  assistant.classList.toggle("proof-open",!!comparison);
  $("#chat-panel").hidden = false;
  $("#sources").hidden=!comparison;
  markNavigation();
  all("#assistant [data-go]").forEach(btn=>btn.setAttribute("aria-pressed",btn.dataset.go===(comparison?"sources":"chat")));
  all(".mobile-tabs button").forEach(btn=>btn.setAttribute("aria-pressed",btn.dataset.go===visible));
  $(".app").classList.toggle("focused",prefs.focus);

}

function navigate(target, reveal=true) {
  if (target!=="sources" && comparison) {
    pinProof(false);
    comparison=null;
    document.dispatchEvent(new Event("proof-closed"));
  }
  if (!["chat","sources"].includes(target) && maximized) maximize(false);
  view = target === "library" ? "library" : "desk";
  if (view === "desk") tab = target;
  if (["chat","sources"].includes(target)) {
    if (target==="sources" && !comparison) comparison={left:prefs.left,scroll:$("#thread").scrollTop};
    if (reveal && target==="chat" && width() >= 1024 && (prefs.focus || prefs.hideRight)) {
      prefs.focus = prefs.hideRight = false;
      save();
    }
  }
  if (view === "library" && !state.currentUser) setShelf("books");
  paint();
}

function setShelf(which) {
  shelf = which;
  if (root.dataset.panel==="library" && innerWidth>=980) expanded=which;
  syncShelf();
}
let expanded="";
function syncShelf() {
  const wide=root.dataset.panel==="library" && innerWidth>=980 && !!state.currentUser;
  const dual=wide && !expanded;
  root.toggleAttribute("data-dual",dual);
  const back=$("#library-pair");
  if (back) back.hidden=!wide || dual;
  $("#books-pane").hidden = !dual && (wide?expanded:shelf)!=="books";
  $("#notes-pane").hidden = !dual && (wide?expanded:shelf)!=="notes";
  all("[data-shelf]").forEach(b=>b.setAttribute("aria-pressed",String(dual || b.dataset.shelf===(wide?expanded:shelf))));
  state.alignEditor?.();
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

function readingChanged(hasView) {
  reading=hasView;
  all("nav [data-go]:not([data-go=library])").forEach(btn=>{
    btn.disabled=!state.selectedBook && !(reading && btn.dataset.go==="reader");
  });
}
function bookChanged() {
  const name = state.selectedBook;
  $("#resume strong").textContent = name.replace(/\.[^.]+$/, "");
  $("#scope-name").textContent = name ? shortBookName(name) : "尚未选书";
  $("#scope-name").title = name;
  input.placeholder=name ? "向《"+shortBookName(name)+"》提问…" : "向这本书提问…";
  for (const id of ["go","add-book","new-session","problem"]) $("#"+id).disabled = !name;
  readingChanged(reading);
  search();
  if (!name) navigate("library");
}

function bindShelf() {
  pairLibrary($,()=>{expanded="";syncShelf();});
  all("[data-shelf]").forEach(b=>b.onclick=()=>setShelf(b.dataset.shelf));
  const noteSearch=$("#note-search"), notes=$("#notes-list");
  const category=document.createElement("select");
  category.id="note-category";
  category.setAttribute("aria-label","按书籍或标签筛选最近笔记");
  noteSearch.closest("label").after(category);
  const empty=document.createElement("p");
  empty.className="empty";
  empty.textContent="没有匹配的笔记";
  empty.hidden=true;
  notes.after(empty);
  function filterNotes() {
    const q=noteSearch.value.trim().toLowerCase();
    let hits=0;
    for (const btn of notes.querySelectorAll("[data-note-id]")) {
      const row=btn.closest("li");
      const groups=btn.noteGroups;
      const match=!q || [btn.textContent,btn.title,...groups].join(" ").toLowerCase().includes(q);
      row.hidden=!match || !!category.value && !groups.includes(category.value);
      if (!row.hidden) hits++;
    }
    empty.hidden=(!q && !category.value) || !!hits;
  }
  function categories() {
    const chosen=category.value;
    const values=new Set([...notes.querySelectorAll("[data-note-id]")].flatMap(btn=>btn.noteGroups));
    category.replaceChildren(new Option("全部最近笔记",""));
    if (values.has("unbound")) category.add(new Option("未关联书籍","unbound"));
    for (const [prefix,name] of [["book:","书籍"],["tag:","标签"]]) {
      const group=document.createElement("optgroup");
      group.label=name;
      for (const key of [...values].sort((a,b)=>a.localeCompare(b,"zh"))) {
        if (key.startsWith(prefix)) group.append(new Option(key.slice(prefix.length),key));
      }
      if (group.children.length) category.append(group);
    }
    category.value=values.has(chosen)?chosen:"";
    category.hidden=!values.size || values.size===1 && values.has("unbound");
    filterNotes();
  }
  category.onchange=noteSearch.oninput=filterNotes;
  categories();
  new MutationObserver(categories).observe(notes,{childList:true});
  $("#book-search").oninput = search;
  for (const field of [$("#book-search"),noteSearch]) field.addEventListener("keydown",e=>{
    if (e.key === "Escape" && e.target.value) {
      e.preventDefault();
      e.target.value = "";
      field.oninput();
    }
  });
  $("#resume").onclick = () => {
    document.dispatchEvent(new Event("show-current-book"));
    navigate("reader");
  };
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
  document.addEventListener("account-clearing",()=>{
    $("#scope-name").textContent=$("#scope-name").title="";
    $("#reader-meta").textContent=$("#resume strong").textContent="";
    $("#notes-status").textContent=noteSearch.value="";
    empty.hidden=category.hidden=true;
    category.replaceChildren();
    setShelf("books");
  });
  const thread=$("#thread");
  bindComparison(thread);
  $("#new-session").onclick = () => { navigate("chat"); startNewSession(); };
  const hits = () => {
    $("#hit-count").textContent = $(".hit") ? all("#sources-list .hit").length : "";
  };
  new MutationObserver(hits).observe($("#sources-list"), {childList:true});
  const prompts = ["这本书的核心观点是什么？","帮我梳理全书的结构","列出值得细读的段落"];
  new MutationObserver(()=>{
    const empty = thread.querySelector(":scope > .empty");
    if (!empty || !state.selectedBook || empty.classList.contains("loading")) return;
    empty.className = "invitation";
    empty.innerHTML = landscape + "<h2>从这本书开始提问</h2><p>点击来源可查看原文。</p>";
    for (const prompt of prompts) {
      const b = document.createElement("button");
      b.textContent = prompt;
      b.insertAdjacentHTML("beforeend",icon("arrow"));
      b.onclick = () => {
        input.setRangeText(prompt,input.selectionStart,input.selectionEnd,"end");
        input.dispatchEvent(new Event("input"));
        input.focus();
      };
      empty.append(b);
    }
  }).observe(thread,{childList:true});
}

function bindSettings() {
  bindReading(prefs,name=>{
    if (comparison && name==="hideRight" && prefs.hideRight) closeProof(false);
    if (comparison && (!name || name==="hideLeft")) {
      Object.assign(comparison,{left:prefs.left,right:null,hideLeft:null});
      if (!prefs.hideLeft && !columns().canShowShelf) closeProof(false);
    }
    paint();
  },save);
  const appearance = $("#reading-panel");
  $("#type-settings").addEventListener("click",()=>{
    if (appearance.open) tab="reader";
  });
  appearance.addEventListener("close",()=>{
    const available=el=>el?.offsetWidth && el.offsetHeight && !el.disabled &&
      getComputedStyle(el).visibility==="visible";
    if (appearance.open || $(".app").inert) return;
    if (document.activeElement!==document.body && available(document.activeElement)) return;
    const controls=[$("#type-settings"),$(".mobile-tabs [aria-pressed=true]"),
      readerBody,$("#book-search"),$("#close-proof"),input,$("#open-settings")];
    controls.find(available)?.focus({preventScroll:true});
  });
  const box = $("#settings");
  box.innerHTML = `
    <header><h2 id="settings-title">设置</h2><button title="关闭设置" class="icon-btn" id="close-settings"><i data-icon="close"></i></button></header>
    <div class="settings-tabs" role="group" aria-label="设置类别">
      <button id="account-tab" aria-controls="account-panel" aria-pressed="true"><i data-icon="user"></i>账号</button>
      <button id="model-tab" aria-controls="model-panel" aria-pressed="false"><i data-icon="settings"></i>模型服务</button>
    </div>
    <section id="account-panel" aria-labelledby="account-tab">
      <p>当前账号</p><strong id="settings-account"></strong>
      <button id="settings-logout" class="btn secondary">退出登录</button>
      <div id="credentials" hidden></div>
    </section>
    <section id="model-panel" aria-labelledby="model-tab" hidden></section>`;
  const model = bindModelSettings($("#model-panel"));
  const credentials = bindCredentials($("#credentials"));
  function switchPanel(showModel) {
    if ($("#account-panel").hidden === showModel) return;
    $("#account-panel").hidden=showModel;
    $("#model-panel").hidden=!showModel;
    $("#account-tab").setAttribute("aria-pressed",String(!showModel));
    $("#model-tab").setAttribute("aria-pressed",String(showModel));
    if (showModel) {
      credentials.clear();
      model.open();
    } else {
      model.clear();
      credentials.open(state.currentUser);
    }
  }
  $("#model-tab").onclick=()=>switchPanel(true);
  $("#account-tab").onclick=()=>switchPanel(false);
  $("#settings-logout").onclick=()=>{
    box.close();
    $("#logout-btn").click();
  };
  const opener=$("#open-settings");
  opener.onclick=()=>{
    $("#settings-account").textContent=$("#current-user").textContent;
    credentials.open(state.currentUser);
    box.showModal();
    $("#close-settings").focus();
  };
  box.onclick = e=>{if (e.target === box) box.close();};
  $("#close-settings").onclick = () => box.close();
  box.onclose = () => {
    switchPanel(false);
    credentials.clear();
    $("#settings-account").textContent="";
    if (!$("#auth-gate").classList.contains("open")) opener.focus();
  };
  window.addEventListener("pagehide",()=>{if (box.open) box.close(); switchPanel(false);});
  new MutationObserver(()=>{if (box.open) box.close();}).observe($("#current-user"),{childList:true});
}

function bindOverlays() {
  const account = $("#account");
  document.addEventListener("click",e=>{if (!account.contains(e.target)) account.open=false;});
  const overlays = [
    ["auth-gate","auth-user"],["confirm-backdrop","confirm-cancel"],
    ["import-drawer","close-import"],["page-sheet","close-page-sheet"]
  ];
  let shown, previous;
  function sync() {
    const target = overlays.find(([id])=>$("#"+id).classList.contains("open"));
    if (target && !shown) previous = document.activeElement;
    if (target?.[0] === "auth-gate" && $("#settings").open) $("#settings").close();
    $(".app").inert = !!target && !(target[0]==="page-sheet" && $("#page-sheet").classList.contains("docked"));
    for (const [id] of overlays) $("#"+id).inert = id!==target?.[0];
    if (target === shown) return;
    shown=target;
    if (shown?.[0]==="auth-gate") {
      const active=document.activeElement;
      if ($("#auth-gate").contains(active) && !active.disabled) return;
      const user=$("#auth-user");
      (user.disabled ? $("#auth-submit") : user).focus({preventScroll:true});
    } else if (shown) $("#"+shown[1]).focus();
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
  new MutationObserver(markNavigation).observe($("#note-sheet"),{attributes:true,attributeFilter:["class"]});
  bindWorkspace();
  bindOverlays();
  $(".auth-card").insertAdjacentHTML("afterbegin",landscape);
  populateIcons(document);
  bindShelf();
  bindPosition();
  bindWorkbench((followSource=false)=>{
    if (followSource || $("#reader").hidden) navigate("reader");
    else if (!comparison) tab="reader";
  },()=>{
    const fitted=columns(),desktop=width()>=1024;
    return {left:0,top:0,width:width()-(desktop?fitted.left+fitted.right:0),
      height:Math.max(0,$(".workspace-main").clientHeight-(desktop?56:48))};
  },readingChanged);
  $("#question-size").onclick = ({currentTarget:button}) => {
    const expand = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded",String(expand));
    button.textContent = expand ? "收起" : "展开";
    input.focus({preventScroll:true});
  };
  all("[data-go]").forEach(btn=>btn.onclick=()=>{
    if (btn.dataset.go==="sources") document.dispatchEvent(new CustomEvent("desk-go",{detail:"sources"}));
    else if (btn.dataset.go==="chat" && comparison) {
      if (input.offsetWidth) input.focus({preventScroll:true});
      else closeProof(false);
    }
    else navigate(btn.dataset.go);
  });
  for (const side of ["left","right"]) {
    const name = side==="left"?"hideLeft":"hideRight";
    const toggle=$("#toggle-"+side), divider=$("#split-"+side);
    toggle.onclick=e=>{
      if (maximized) maximize(false);
      if (comparison && side==="left" && columns().canShowShelf) {
        comparison.hideLeft=!!columns().left;
        paint();
      } else {
        const hide=!!columns()[side];
        if (comparison) closeProof(false);
        if (prefs.focus) {
          prefs.focus=false;
          prefs.hideLeft=prefs.hideRight=true;
        }
        prefs[name]=hide;
        paint();
        save();
      }
      if (!e.detail && !divider.hidden) divider.focus({preventScroll:true});
    };
    bindDivider(divider,side,prefs,width,paint,()=>{if (!comparison) save();},{
      columns,
      target:()=>comparison || prefs,
      collapse:()=>{
        if (comparison && side==="right") closeProof();
        else toggle.click();
        if (divider.hidden) toggle.focus({preventScroll:true});
      }
    });
  }
  $("#focus-mode").onclick=()=>{
    if (comparison) closeProof(false);
    if (maximized) maximize(false);
    toggleFocus(prefs);
    paint();
    save();
    if (prefs.focus) $(".reading-view[data-active] article")?.focus({preventScroll:true});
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

function bindComparison(thread) {
  let threadWidth, threadHeight;
  const anchor=link=>link?.matches(".explore-turn") ?
    link.closest(".assistant-turn")?.querySelector(".answer-citation") ?? link : link;
  const visible=link=>{
    const rect=link.getBoundingClientRect(), box=thread.getBoundingClientRect();
    return rect.top>=box.top && rect.bottom<=box.bottom;
  };
  thread.addEventListener("scroll",()=>{
    if (comparison?.trigger?.isConnected && threadWidth===thread.clientWidth && threadHeight===thread.clientHeight) {
      comparison.follow=visible(anchor(comparison.trigger));
    }
  });
  new ResizeObserver(()=>{
    threadWidth=thread.clientWidth;
    threadHeight=thread.clientHeight;
    const link=anchor(comparison?.trigger);
    if (link?.isConnected && comparison.follow && width()<740 && !visible(link)) {
      link.scrollIntoView({block:"center"});
    }
  }).observe(thread);
  document.addEventListener("desk-go",e=>{
    const link=document.activeElement;
    navigate(e.detail);
    if (comparison && link?.matches(".cite,.explore-turn")) {
      comparison.trigger=link;
      comparison.follow=true;
      if (width()<740) anchor(link).scrollIntoView({block:"center"});
    }
  });
}

function pinProof(pinned) {
  comparison.pinned=pinned;
  const button=$("#pin-proof");
  button.setAttribute("aria-pressed",String(pinned));
  button.setAttribute("aria-label",pinned?"取消固定":"固定对照");
}

function closeProof(restore=true) {
  if (!comparison) return;
  if (maximized && (prefs.focus || prefs.hideRight)) maximize(false);
  const {trigger:previous,scroll}=comparison;
  navigate("chat",false);
  if (scroll!=null && width()<740) $("#thread").scrollTop=scroll;
  if (restore) {
    const fallback=$("#assistant").hidden?$("#toggle-right"):$("#assistant [data-go=chat]");
    const target=previous?.isConnected && previous.offsetWidth?previous:fallback;
    target.focus({preventScroll:true});
    document.dispatchEvent(new Event("dismiss-preview"));
  }
}

function bindWorkspace() {
  bindQuestionHeight();
  $("#maximize-chat").onclick=()=>maximize(!maximized);
  $("#pin-proof").onclick=()=>pinProof(!comparison.pinned);
  $("#close-proof").onclick=()=>closeProof();
  document.addEventListener("pointerdown",e=>{
    if (!comparison || comparison.pinned || e.button!==0) return;
    if (e.target.matches(".app,.workspace-main,.masthead,.primary,.tools,.desk-tools,.sidebar,#book-list,#notes-list,.progress-bar")) closeProof(false);
  });
  $("#reader .bar").addEventListener("click",e=>{
    if (comparison && !comparison.pinned && e.target.matches(".bar,h2")) closeProof(false);
  });
  document.addEventListener("keydown",e=>{
    if (e.key!=="Escape" || e.defaultPrevented || $(".app").inert || !$("#cite-preview").hidden ||
        $("dialog[open],.reader-menu:popover-open")) return;
    if (comparison) {
      if (comparison.pinned) return;
      closeProof();
    }
    else if (maximized) maximize(false);
    else return;
    e.preventDefault();
  });
  document.addEventListener("draft-changed",()=>closeProof(false));
  document.addEventListener("proof-reset",()=>{
    closeProof(false);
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
