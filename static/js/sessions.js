import { projectRounds } from "./rounds.js";
import {
  defaultSourcesHtml,
  historicalHits,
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
import { accountKey, storageDigest, SESSION_MAP_KEY, bookList, clearEvidence, keepDraft, restoreDraft, offerFirstDraft, input, runs, sourcesList, state, thread } from "./state.js";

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

const statuses=new Set(["missing","unavailable","failed","invalid","unconfirmed"]);

export function receiptFailure(body) {
  return body?.ok===false && statuses.has(body.status) ? body.status : "";
}

function problem(action,status) {
  if (status==="missing") return "原会话已失效，请重新选择或新建会话";
  if (status==="unavailable") return "会话存储暂时不可用，"+action+"失败";
  if (status==="unconfirmed") return action+"未确认，请核对会话记录";
  return action+"失败，请检查后再试";
}

async function sessionRequest(path,params,method="GET",payload) {
  const user=state.currentUser;
  const unknown={issue:method==="POST"?"unconfirmed":"unavailable"};
  try {
    const init={method,cache:"no-store"};
    if (payload) {
      init.headers={"Content-Type":"application/json"};
      init.body=JSON.stringify(payload);
    }
    const res=await fetch(path+"?"+new URLSearchParams(params),init);
    const data=await res.json();
    if (user!==state.currentUser || !data || typeof data!=="object" ||
        data.doc_id!=null && data.doc_id!==params.doc_id ||
        params.session_id && data.session_id!=null && data.session_id!==params.session_id) return unknown;
    const issue=receiptFailure(data);
    if (issue) return {issue,reported:true};
    if (data.ok===false) return {issue:"failed"};
    if (!res.ok || !Number.isInteger(res.status) || res.status<200 || res.status>=300 ||
        (method==="POST" || "ok" in data) && data.ok!==true) return unknown;
    if (data.storage==="memory" && state.selectedBook===params.doc_id && !state.temporaryHistory) {
      state.temporaryHistory=true;
      showToast("当前会话仅存于内存，重启后会丢失");
    }
    return {data};
  } catch { return unknown; }
}

function available(doc,rows) {
  return rows.filter(r=>state.sessionOp(doc,r.session_id)?.phase!=="missing");
}

async function fetchSessions(doc) {
  const {data}=await sessionRequest("/sessions",{doc_id:doc});
  if (!Array.isArray(data?.sessions)) return null;
  const ids=new Set();
  for (const row of data.sessions) {
    const sid=row?.session_id;
    if (typeof sid!=="string" || !sid.trim() || ids.has(sid) || row.doc_id!=null && row.doc_id!==doc) return null;
    ids.add(sid);
  }
  return data.sessions;
}

async function history(doc,sid) {
  const {data,issue}=await sessionRequest("/sessions/messages",{session_id:sid,doc_id:doc});
  if (!Array.isArray(data?.messages) || !data.messages.every(row=>
    ["assistant","user"].includes(row?.role) && typeof row.content==="string"))
    return {issue:issue || "unavailable"};
  const messages=data.messages.slice();
  Object.defineProperty(messages,"rounds",{value:await projectRounds(messages)});
  return {messages,confirmed:data.ok===true};
}

function beginChoice(mode,sid) {
  const choice={
    doc:state.selectedBook,user:state.currentUser,token:state.bookSwitchToken,
    draftId:mode==="enter"?"":state.sessionChoice?.draftId ?? state.currentSessionId,
    sid,phase:"checking",list:null,refresh:null,read:0,
    manual:mode==="switch",firstDraft:mode==="first" || mode==="resume"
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
  return choice.list.length>=100 || choice.list.some(row=>row.session_id===choice.sid);
}

export async function refreshSessionTree({soft=false,detail=true}={}) {
  const choice=state.sessionChoice;
  if (!choice || !state.ownsChoice(choice) || choice.phase==="checking" && !choice.list) return;
  const pending=fetchSessions(choice.doc);
  choice.refresh=pending;
  const list=await pending;
  if (!state.ownsChoice(choice) || choice.refresh!==pending) return;
  choice.refresh=null;
  if (list) {
    choice.list=list;
    renderSessions(list);
  }
  if (soft) return !!list;
  if (choice.phase!=="blocked" && choice.sid && !isRunActive(runs.get(choice.sid)) &&
      !state.sessionOp(choice.doc,choice.sid)) {
    if (!list) return unavailable(choice,"会话列表暂时不可用");
    if (!listed(choice)) return unavailable(choice,"列表中未找到这段会话");
    if (detail) await reloadPendingAnswer(choice);
  }
}

export async function fetchMessages(sid,verifyEmpty=true) {
  const choice=state.sessionChoice;
  const read=choice && ++choice.read;
  const valid=()=>!choice || state.ownsChoice(choice) && choice.read===read &&
    choice.sid===sid && choice.phase!=="blocked" && !state.sessionOp(choice.doc,sid);
  if (!valid()) return null;
  const {messages,issue}=await history(state.selectedBook,sid);
  if (!valid()) return null;
  if (!messages) {
    if (choice && issue==="missing") retire(reserve(choice.doc,sid,"读取会话"),problem("",issue));
    else if (choice) unavailable(choice,problem("读取会话",issue));
    return null;
  }
  if (choice && verifyEmpty && !messages.length && !choice.refresh)
    await refreshSessionTree({detail:false});
  while (choice?.refresh && valid()) await choice.refresh;
  return valid()?messages:null;
}

function displayMessages(messages) {
  renderHistory(messages);
  syncLastAnswerFromMessages(messages);
}

async function reloadPendingAnswer(choice) {
  const run=runs.get(choice.sid);
  const idle=()=>state.ownsChoice(choice) && state.sessionReady && !state.starting &&
    !isRunActive(run) && runs.get(choice.sid)===run;
  if (!idle()) return;
  const messages=await fetchMessages(choice.sid,false);
  if (messages && idle()) {
    if (run) runs.delete(choice.sid);
    displayMessages(messages);
  }
}

async function create(choice) {
  const key=state.sessionKey(choice.doc,"");
  if (state.sessionOps.has(key)) return;
  state.sessionOps.set(key,{phase:"pending",choice});
  const {data,issue}=await sessionRequest("/sessions/new",{doc_id:choice.doc},"POST");
  if (choice.user!==state.currentUser || state.sessionOps.get(key)?.choice!==choice) return;
  const pending=state.sessionOps.get(key);
  state.sessionOps.delete(key);
  if (pending.phase==="superseded") return;
  if (!state.ownsChoice(choice)) {
    if (!issue || issue==="unconfirmed") state.uncertainCreates.add(choice.doc);
    return;
  }
  const sid=data?.session_id;
  if (typeof sid==="string" && sid.trim() && !state.sessionOp(choice.doc,sid) && !runs.has(sid)) {
    state.uncertainCreates.delete(choice.doc);
    return sid;
  }
  const reason=issue || "unconfirmed";
  if (reason==="unconfirmed") {
    state.uncertainCreates.add(choice.doc);
    if (state.ownsChoice(choice)) choice.list=await fetchSessions(choice.doc);
  }
  unavailable(choice,problem("会话创建",reason));
}

function selectDraft(choice,mode) {
  if (mode!=="enter" && !choice.firstDraft) keepDraft();
  choice.draftId=choice.sid;
  if (!choice.firstDraft) restoreDraft();
  choice.firstDraft=false;
}

function ready(choice,verified) {
  choice.phase="ready";
  state.currentSessionId=choice.sid;
  if (verified && choice.manual && choice.sid) {
    state.uncertainCreates.delete(choice.doc);
    const pending=state.sessionOp(choice.doc,"");
    if (pending) pending.phase="superseded";
  }
  offerFirstDraft(choice,()=>showToast("请先处理当前问题和选段，再取回首稿"));
}

async function chooseSession(mode,sid="") {
  const prior=state.sessionChoice;
  const replace=mode==="new" && prior?.draftId && prior.draftId===prior.sid &&
    state.sessionOp(state.selectedBook,prior.sid)?.phase==="missing";
  const choice=beginChoice(mode,sid);
  if (replace) choice.firstDraft=true;
  const created=mode==="new" || mode==="first";
  if (created) {
    const id=await create(choice);
    if (!id || !state.ownsChoice(choice)) return;
    choice.sid=id;
  }
  choice.list=await fetchSessions(choice.doc);
  if (!state.ownsChoice(choice)) return;
  if (!choice.list) return unavailable(choice,created?"会话已创建，列表刷新失败":"会话列表暂时不可用");
  if (mode==="retry" && choice.list.length) return unavailable(choice,"请选择要继续的会话");
  const creating=state.sessionOp(choice.doc,"")?.phase==="pending";
  if (mode==="enter" && (state.uncertainCreates.has(choice.doc) || creating)) {
    if (!input.value && !state.pendingPassage && !state.scopeBooks.length) restoreDraft();
    return unavailable(choice,"上次创建未确认，请核对后选择会话");
  }
  if (mode==="enter") {
    const rows=available(choice.doc,choice.list);
    const saved=await recallSession(choice.doc,rows);
    if (!state.ownsChoice(choice)) return;
    choice.sid=saved || rows[0]?.session_id || "";
  }
  if (!choice.sid && state.uncertainCreates.has(choice.doc))
    return unavailable(choice,"会话创建未确认，请核对后手动新建");
  const op=state.sessionOp(choice.doc,choice.sid);
  if (op) {
    selectDraft(choice,mode);
    if (op.phase==="unconfirmed") {
      showToast(problem(op.action,op.phase),"err");
      return readBack(op,choice);
    }
    return unavailable(choice,op.phase==="missing"?problem("",op.phase):"正在核对会话，请稍后再试");
  }
  if (choice.sid && !listed(choice)) return unavailable(choice,"列表中未找到这段会话");
  const run=runs.get(choice.sid);
  const active=isRunActive(run);
  const messages=choice.sid && !active ? await fetchMessages(choice.sid,!created) : [];
  if (!state.ownsChoice(choice) || !messages || choice.phase!=="checking") return;
  if (choice.firstDraft && (messages.length || run)) {
    choice.firstDraft=false;
    return unavailable(choice,"会话已有记录，请确认后再发送");
  }
  selectDraft(choice,mode);
  ready(choice,!active);
  renderSessions(choice.list);
  if (choice.sid) rememberSession(choice);
  if (!choice.sid) showEmptyThread("问第一个问题，会自动新建会话。");
  else if (active) renderRun(run);
  else {
    if (run?.sessionIssue) showToast(problem("保存会话",run.sessionIssue),"err");
    if (run && runs.get(choice.sid)===run) runs.delete(choice.sid);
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
  if (state.sessionOp(state.selectedBook,"")) return showToast("正在确认新会话，请稍后再试");
  return chooseSession("new");
}

function switchSession(sid) {
  if (!sid || state.bookSwitching || sid===state.currentSessionId && state.sessionReady) return;
  return chooseSession("switch",sid);
}

function reserve(doc,sid,action,fromRun=false) {
  const key=state.sessionKey(doc,sid);
  const choice=state.sessionChoice;
  const op={key,doc,sid,action,fromRun,choice,user:state.currentUser,run:runs.get(sid),phase:"pending"};
  state.sessionOps.set(key,op);
  if (choice?.sid===sid && choice.doc===doc) {
    ++choice.read;
    state.starting=false;
    syncComposer();
  }
  return op;
}

function owns(op) {
  return op.user===state.currentUser && state.sessionOps.get(op.key)===op;
}

function selected(op,choice) {
  return choice && state.ownsChoice(choice) && choice.doc===op.doc && choice.sid===op.sid;
}

function release(op) {
  state.sessionOps.delete(op.key);
  syncComposer();
}

function retire(op,message) {
  state.sessionOps.set(op.key,{phase:"missing"});
  if (op.run && runs.get(op.sid)===op.run) runs.delete(op.sid);
  const choice=state.sessionChoice;
  if (choice?.doc!==op.doc || !state.ownsChoice(choice)) return;
  if (choice.list) renderSessions(choice.list);
  if (selected(op,choice) && !isRunActive(runs.get(op.sid))) unavailable(choice,message);
}

async function readBack(op,choice,refreshTitle=false) {
  const check={};
  op.check=check;
  op.phase="unconfirmed";
  const checkTitle=refreshTitle && state.ownsChoice(choice) &&
    (choice===op.choice || selected(op,choice));
  const [updated,{messages,issue,confirmed}]=await Promise.all([
    checkTitle && refreshSessionTree({soft:true}),
    history(op.doc,op.sid)
  ]);
  if (!owns(op) || op.check!==check) return;
  if (checkTitle && state.ownsChoice(choice)) {
    const row=updated && choice.list?.find(entry=>entry.session_id===op.sid);
    if (!row || typeof row.title!=="string") showToast("改名未确认，请刷新列表核对标题","err");
  }
  const hint=problem(op.action,"unconfirmed");
  if (issue==="missing") return retire(op,hint+"。原会话已失效");
  if (!messages || !messages.length && !confirmed) {
    if (selected(op,choice)) unavailable(choice,hint+"。暂时无法读取");
    return;
  }
  release(op);
  if (!selected(op,choice) || runs.get(op.sid)!==op.run) return;
  if (op.run) runs.delete(op.sid);
  ready(choice,true);
  if (choice.list) renderSessions(choice.list);
  displayMessages(messages);
  syncComposer();
}

async function resolveIssue(op,issue,refreshTitle=false) {
  const message=problem(op.action,issue);
  const choice=state.sessionChoice;
  if (selected(op,choice) || !op.fromRun && choice===op.choice && op.doc===state.selectedBook)
    showToast(message,"err");
  if (issue==="missing") return retire(op,message);
  if (issue==="unconfirmed") return readBack(op,choice,refreshTitle);
  release(op);
  if (selected(op,choice) && choice.phase!=="ready") unavailable(choice,message);
}

export function reconcileRun(run,issue) {
  if (runs.get(run.sid)!==run || !state.sessionChoice || state.sessionOp(run.docId,run.sid)) return;
  const op=reserve(run.docId,run.sid,"保存会话",true);
  return resolveIssue(op,issue);
}

async function mutate(sid,action,path,title) {
  const doc=state.selectedBook;
  if (!sid || !doc || !state.sessionChoice || !state.ownsChoice(state.sessionChoice)) return;
  if (isRunActive(runs.get(sid))) return showToast("这一轮还在回答，等它答完再操作","err");
  if (state.sessionOp(doc,sid)) return showToast("请先重新读取这段会话","err");
  if (title===undefined && !window.confirm(action+"这个会话？消息不可恢复。")) return;
  const op=reserve(doc,sid,action);
  const params={session_id:sid,doc_id:doc};
  const {issue,reported}=await sessionRequest(path,params,"POST",title===undefined?null:{...params,title});
  if (!owns(op)) return;
  if (issue) {
    const previous=op.choice.list?.find(row=>row.session_id===sid);
    const refreshTitle=title!==undefined && (reported || typeof previous?.title==="string");
    return resolveIssue(op,issue,refreshTitle);
  }
  const message="会话已"+action;
  if (title===undefined) retire(op,message);
  else release(op);
  const choice=state.sessionChoice;
  if (doc!==state.selectedBook || choice!==op.choice && !selected(op,choice)) return;
  const refreshed=await refreshSessionTree({soft:true});
  if (refreshed===false && state.ownsChoice(choice)) showToast(message+"，列表刷新失败","err");
}

function deleteSession(sid) {
  return mutate(sid,"删除","/sessions/delete");
}

export function clearSession(sid) {
  return mutate(sid,"清空","/session/clear");
}

export function renameSession(sid,title) {
  if (typeof title==="string") return mutate(sid,"改名","/sessions/rename",title);
}

export function renderSessions(list) {
  list=available(state.selectedBook,list);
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
      deleteSession(s.session_id);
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
  msgs.forEach((m,i) => {
    const entry=msgs.rounds[i];
    const row=historyTurn(m,entry);
    thread.appendChild(row);
    if (i===msgs.length-1) selectTurnHits(row,historicalHits(m,entry));
  });
  thread.scrollTop = thread.scrollHeight;
  state.stickToBottom = true;
  document.dispatchEvent?.(new Event("history-rendered"));
  updateJumpButton();
}
