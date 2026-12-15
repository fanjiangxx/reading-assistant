import {
  defaultSourcesHtml,
  historyTurn,
  isRunActive,
  renderRun,
  selectTurnHits,
  showEmptyThread,
  syncComposer,
  syncLastAnswerFromMessages,
  updateJumpButton
} from "./chat-render.js";
import { formatWhen, showToast } from "./library.js";
import { accountKey, storageDigest, SESSION_MAP_KEY, bookList, clearEvidence, keepDraft, restoreDraft, input, runs, sourcesList, state, thread } from "./state.js";

function clearLegacySessionMaps() {
  const prefix=SESSION_MAP_KEY+":";
  for (const name of ["localStorage","sessionStorage"]) {
    try {
      const storage=window[name];
      for (const key of Object.keys(storage)) {
        if (key===SESSION_MAP_KEY || key.startsWith(prefix) && /^[a-f0-9]{64}$/i.test(key.slice(prefix.length)))
          storage.removeItem(key);
      }
    } catch {}
  }
}
clearLegacySessionMaps();

async function sessionKey(doc) {
  if (!doc || !state.currentUser?.username) return "";
  const id=await storageDigest([accountKey("session-v2"),doc]);
  return id ? "finrag-session-v2:"+id : "";
}

async function rememberSession(choice) {
  try {
    const key=await sessionKey(choice.doc);
    if (!key) return;
    const ref=await storageDigest([key,choice.sid]);
    if (ref && state.ownsChoice(choice) && state.sessionReady) localStorage.setItem(key,ref);
  } catch {}
}

async function recallSession(doc,list) {
  try {
    const key=await sessionKey(doc);
    const saved=key && localStorage.getItem(key);
    if (!saved) return "";
    const refs=await Promise.all(list.map(row=>storageDigest([key,row.session_id])));
    const index=refs.indexOf(saved);
    if (index>=0 && index===refs.lastIndexOf(saved)) return list[index].session_id;
  } catch {}
  return "";
}

async function sessionRequest(path,params,method="GET") {
  try {
    const res=await fetch(path+"?"+new URLSearchParams(params),{method,cache:"no-store"});
    if (!res.ok) return null;
    const data=await res.json();
    if (data?.ok===false || data?.doc_id!=null && data.doc_id!==params.doc_id ||
        params.session_id && data?.session_id!=null && data.session_id!==params.session_id) return null;
    return data;
  } catch { return null; }
}

async function fetchSessions(doc) {
  const data=await sessionRequest("/sessions",{doc_id:doc});
  if (!Array.isArray(data?.sessions)) return null;
  const ids=new Set();
  for (const row of data.sessions) {
    const sid=row?.session_id;
    if (typeof sid!=="string" || !sid || ids.has(sid) || row.doc_id!=null && row.doc_id!==doc) return null;
    ids.add(sid);
  }
  return data.sessions;
}

function beginChoice(mode,sid) {
  const choice={
    doc:state.selectedBook,user:state.currentUser,token:state.bookSwitchToken,
    draftId:mode==="enter"?"":state.sessionChoice?.draftId ?? state.currentSessionId,
    sid,phase:"checking",list:null,refresh:null,read:0,
    firstDraft:mode==="first" || mode==="resume"
  };
  state.sessionChoice=choice;
  if (mode!=="first") state.starting=false;
  state.currentSessionId="";
  clearEvidence();
  if (mode==="enter") bookList.querySelectorAll(".session-list").forEach(list=>list.replaceChildren());
  else bookList.querySelectorAll(".session-item.active").forEach(row=>row.classList.remove("active"));
  showEmptyThread("正在确认会话…",true);
  syncComposer();
  return choice;
}

function unavailable(choice,message) {
  if (!state.ownsChoice(choice)) return;
  choice.phase="blocked";
  state.currentSessionId="";
  clearEvidence();
  if (choice.list) renderSessions(choice.list);
  showEmptyThread();
  const panel=document.createElement("section");
  panel.className="invitation";
  panel.setAttribute("role","status");
  const title=document.createElement("h2"), hint=document.createElement("p");
  title.textContent=message;
  hint.textContent="请重新选择会话或新建会话，再发送问题。";
  panel.append(title,hint);
  if (choice.sid || !choice.list) {
    const retry=document.createElement("button");
    retry.type="button";
    retry.className="session-retry";
    retry.textContent="重新读取会话";
    retry.onclick=()=>{
      if (!state.ownsChoice(choice)) return;
      if (!choice.sid) chooseSession("retry");
      else chooseSession(choice.firstDraft?"resume":"switch",choice.sid);
    };
    panel.append(retry);
  }
  thread.replaceChildren(panel);
  syncComposer();
}

function listed(choice) {
  return choice.list.some(row=>row.session_id===choice.sid);
}

export async function refreshSessionTree() {
  const choice=state.sessionChoice;
  if (!choice || !state.ownsChoice(choice) || choice.phase==="checking" && !choice.list) return;
  const pending=fetchSessions(choice.doc);
  choice.refresh=pending;
  const list=await pending;
  if (!state.ownsChoice(choice) || choice.refresh!==pending) return;
  choice.refresh=null;
  if (list) choice.list=list;
  if (choice.phase!=="blocked" && choice.sid && !isRunActive(runs.get(choice.sid))) {
    if (!list) return unavailable(choice,"会话列表暂时不可用");
    if (!listed(choice)) return unavailable(choice,"列表中未找到这段会话");
  }
  if (list) renderSessions(list);
}

export async function fetchMessages(sid,verifyEmpty=true) {
  const choice=state.sessionChoice;
  const read=choice && ++choice.read;
  const valid=()=>!choice || state.ownsChoice(choice) && choice.read===read &&
    choice.sid===sid && choice.phase!=="blocked";
  if (!valid()) return null;
  const data=await sessionRequest("/sessions/messages",{session_id:sid,doc_id:state.selectedBook});
  if (!valid()) return null;
  if (!Array.isArray(data?.messages)) {
    if (choice) unavailable(choice,"这段会话暂时无法读取");
    return null;
  }
  // 已删除的会话和新空会话都可能返回成功的空历史。
  if (choice && verifyEmpty && !data.messages.length && !choice.refresh) await refreshSessionTree();
  while (choice?.refresh && valid()) await choice.refresh;
  return valid()?data.messages:null;
}

function displayMessages(messages) {
  renderHistory(messages);
  syncLastAnswerFromMessages(messages);
}

async function reloadPendingAnswer(choice) {
  const idle=()=>state.ownsChoice(choice) && state.sessionReady && !state.starting && !runs.has(choice.sid);
  if (!idle()) return;
  const messages=await fetchMessages(choice.sid);
  if (messages && idle()) displayMessages(messages);
}

async function chooseSession(mode,sid="") {
  const choice=beginChoice(mode,sid);
  if (mode==="new" || mode==="first") {
    const created=await sessionRequest("/sessions/new",{doc_id:choice.doc},"POST");
    if (!state.ownsChoice(choice)) return;
    if (typeof created?.session_id!=="string" || !created.session_id)
      return unavailable(choice,"会话创建失败");
    choice.sid=created.session_id;
  }
  choice.list=await fetchSessions(choice.doc);
  if (!state.ownsChoice(choice)) return;
  if (!choice.list) return unavailable(choice,"会话列表暂时不可用");
  if (mode==="retry" && choice.list.length) return unavailable(choice,"请选择要继续的会话");
  if (mode==="enter") {
    const saved=await recallSession(choice.doc,choice.list);
    if (!state.ownsChoice(choice)) return;
    choice.sid=saved || choice.list[0]?.session_id || "";
  }
  if (choice.sid && !listed(choice)) return unavailable(choice,"列表中未找到这段会话");
  const run=runs.get(choice.sid);
  const created=mode==="new" || mode==="first";
  const messages=choice.sid && !isRunActive(run) ? await fetchMessages(choice.sid,!created) : [];
  if (!state.ownsChoice(choice) || !messages || choice.phase!=="checking") return;

  if (choice.firstDraft && (messages.length || run)) {
    choice.firstDraft=false;
    return unavailable(choice,"会话已有记录，请确认后再发送");
  }
  if (mode!=="enter" && !choice.firstDraft) keepDraft();
  choice.phase="ready";
  choice.draftId=choice.sid;
  state.currentSessionId=choice.sid;
  if (!choice.firstDraft) restoreDraft();
  choice.firstDraft=false;
  renderSessions(choice.list);
  if (choice.sid) rememberSession(choice);
  if (!choice.sid) showEmptyThread("问第一个问题，会自动新建会话。");
  else if (run) renderRun(run);
  else {
    displayMessages(messages);
    if (messages.at(-1)?.role==="user") setTimeout(()=>reloadPendingAnswer(choice),2500);
  }
  syncComposer();
  if (mode==="new") input.focus();
  return {choice,messages};
}

export function enterBookSessions(doc) {
  if (doc && doc===state.selectedBook) return chooseSession("enter");
}

export function createSessionForBook() {
  if (state.selectedBook && state.sessionReady && !state.currentSessionId) return chooseSession("first");
}

export function startNewSession() {
  if (!state.selectedBook) return showToast("先选一本书，再新建会话", "err");
  if (state.bookSwitching || state.starting || state.sessionChoice?.phase==="checking") return;
  return chooseSession("new");
}

function switchSession(sid) {
  if (!sid || state.bookSwitching || sid===state.currentSessionId && state.sessionReady) return;
  return chooseSession("switch",sid);
}

async function deleteSession(sid,row) {
  if (isRunActive(runs.get(sid))) return showToast("这一轮还在回答，等它答完再删","err");
  if (!window.confirm("删除这个会话？消息不可恢复。")) return;
  const {selectedBook,bookSwitchToken,currentUser}=state;
  const active=state.sessionChoice?.sid===sid;
  const deletion=active ? beginChoice("delete",sid) : null;
  for (const button of row.querySelectorAll("button")) button.disabled=true;
  const data=await sessionRequest("/sessions/delete",{session_id:sid},"POST");
  if (bookSwitchToken!==state.bookSwitchToken || selectedBook!==state.selectedBook ||
      currentUser!==state.currentUser) return;
  if (!data?.ok) {
    for (const button of row.querySelectorAll("button")) button.disabled=false;
    if (deletion && state.ownsChoice(deletion)) unavailable(deletion,"会话删除失败");
    else showToast("会话删除失败","err");
    return;
  }
  runs.delete(sid);
  row.remove();
  const choice=state.sessionChoice;
  if (choice?.sid===sid) {
    choice.list=null;
    unavailable(choice,"会话已删除");
  }
  await refreshSessionTree();
}

export function renderSessions(list) {
  bookList.querySelectorAll(".session-list").forEach((ul) => {
    ul.innerHTML = "";
  });
  const host = bookList.querySelector(".book-node.active");
  if (!host) return;
  const ul = host.querySelector(".session-list");
  if (!ul) return;
  if (!list.length) {
    const li = document.createElement("li");
    li.className = "session-empty";
    li.textContent = "提问后会话保存在这里";
    ul.appendChild(li);
    return;
  }
  list.forEach((s) => {
    const li = document.createElement("li");
    li.className =
      "session-item" +
      (s.session_id === state.currentSessionId ? " active" : "") +
      (isRunActive(runs.get(s.session_id)) ? " running" : "");
    li.dataset.session = s.session_id;
    const main = document.createElement("button");
    main.type = "button";
    main.className = "session-main";
    main.title = s.title || "新会话";
    const title = document.createElement("span");
    title.className = "session-title";
    title.textContent = s.messages ? s.title || "(未命名会话)" : "新会话";
    const time = document.createElement("span");
    time.className = "session-time";
    time.textContent = formatWhen(s.updated_at);
    main.append(title, time);
    main.addEventListener("click", () => switchSession(s.session_id));
    li.appendChild(main);
    const del = document.createElement("button");
    del.type = "button";
    del.className = "session-del";
    del.title = "删除这个会话";
    del.setAttribute("aria-label","删除会话 " + main.title);
    del.textContent = "×";
    del.addEventListener("click",ev=>{
      ev.stopPropagation();
      deleteSession(s.session_id,li);
    });
    li.appendChild(del);
    ul.appendChild(li);
  });
}

function renderHistory(msgs) {
  thread.innerHTML = "";
  if (!msgs.length) {
    thread.innerHTML = '<p class="empty">这个会话还没有消息。</p>';
    state.lastHits = [];
    sourcesList.innerHTML = defaultSourcesHtml();
    return;
  }
  const rows = [];
  msgs.forEach((m) => {
    const row = historyTurn(m);
    thread.appendChild(row);
    rows.push({ m, row });
  });
  const last = [...rows]
    .reverse()
    .find(
      (x) =>
        x.m.role === "assistant" &&
        Array.isArray(x.m.hits) &&
        x.m.hits.length
    );
  if (last) selectTurnHits(last.row, last.m.hits);
  else {
    state.lastHits = [];
    sourcesList.innerHTML = defaultSourcesHtml();
  }
  thread.scrollTop = thread.scrollHeight;
  state.stickToBottom = true;
  updateJumpButton();
}
