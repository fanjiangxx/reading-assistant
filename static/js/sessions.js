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
import { SESSION_MAP_KEY, bookList, clearEvidence, keepDraft, restoreDraft, input, runs, sourcesList, state, thread } from "./state.js";

function readSessionMap() {
  try {
    const stored = JSON.parse(localStorage.getItem(SESSION_MAP_KEY) || "{}");
    return stored && typeof stored === "object" && !Array.isArray(stored) ? stored : {};
  } catch (err) {
    return {};
  }
}

export function rememberSession(docId, sid) {
  if (!docId || !sid) return;
  const map = readSessionMap();
  map[docId] = sid;
  try { localStorage.setItem(SESSION_MAP_KEY, JSON.stringify(map)); } catch {}
}

function recallSession(docId) {
  if (!docId) return "";
  return readSessionMap()[docId] || "";
}

async function fetchSessions(docId) {
  if (!docId) return [];
  try {
    const res = await fetch(
      "/sessions?doc_id=" + encodeURIComponent(docId)
    );
    const data = await res.json();
    return (data && data.sessions) || [];
  } catch (err) {
    return [];
  }
}

export async function refreshSessionTree() {
  const doc = state.selectedBook;
  const list = await fetchSessions(doc);
  if (doc !== state.selectedBook) return; // 期间换书了，旧结果别画到新书上
  renderSessions(list);
}

export async function createSessionForBook(docId) {
  if (!docId) return "";
  try {
    const res = await fetch(
      "/sessions/new?doc_id=" + encodeURIComponent(docId),
      { method: "POST" }
    );
    const data = await res.json();
    return (data && data.session_id) || "";
  } catch (err) {
    return "";
  }
}

export async function fetchMessages(sid) {
  try {
    const res = await fetch(
      "/sessions/messages?session_id=" +
        encodeURIComponent(sid) +
        "&doc_id=" +
        encodeURIComponent(state.selectedBook || "")
    );
    const data = await res.json();
    return (data && data.messages) || [];
  } catch (err) {
    return [];
  }
}

async function renderSession(sid) {
  const run = runs.get(sid);
  if (run) {
    renderRun(run);
    return;
  }
  const msgs = await loadMessages(sid, true);
  // 刷新时正好有回答在跑：先显示问题，过两秒再取一次收尾消息。
  if (msgs.length && msgs[msgs.length - 1].role === "user") {
    setTimeout(() => {
      if (state.currentSessionId === sid && !runs.has(sid)) loadMessages(sid, true);
    }, 2500);
  }
}

export async function enterBookSessions(docId) {
  const token = state.bookSwitchToken;
  const list = await fetchSessions(docId);
  if (token !== state.bookSwitchToken) return;
  if (docId !== state.selectedBook) return; // 期间又换书了，旧结果丢弃
  const saved = recallSession(docId);
  let sid = list.some((s) => s.session_id === saved) ? saved : "";
  if (!sid && list.length) sid = list[0].session_id;
  state.currentSessionId = sid || "";
  restoreDraft();
  if (sid) rememberSession(docId, sid);
  renderSessions(list);
  if (!sid) {
    // 这本书还没有会话：先不建，等用户提问或点 + 再建（避免只是翻书就堆空会话）。
    showEmptyThread("问第一个问题，会自动新建会话。");
    syncComposer();
    return;
  }
  await renderSession(sid);
  syncComposer();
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
    main.addEventListener("click", () => switchSession(s.session_id, false));
    li.appendChild(main);
    const del = document.createElement("button");
    del.type = "button";
    del.className = "session-del";
    del.title = "删除这个会话";
    del.setAttribute("aria-label","删除会话 " + main.title);
    del.textContent = "×";
    del.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (isRunActive(runs.get(s.session_id))) {
        showToast("这一轮还在回答，等它答完再删", "err");
        return;
      }
      if (!window.confirm("删除这个会话？消息不可恢复。")) return;
      try {
        await fetch(
          "/sessions/delete?session_id=" + encodeURIComponent(s.session_id),
          { method: "POST" }
        );
        runs.delete(s.session_id);
        const rest = await fetchSessions(state.selectedBook);
        if (s.session_id === state.currentSessionId) {
          if (rest.length) await switchSession(rest[0].session_id, true);
          else await startNewSession();
          showToast("会话已删除", "ok");
          return;
        }
        renderSessions(rest);
        showToast("会话已删除", "ok");
      } catch (err) {
        showToast("删除会话失败", "err");
      }
    });
    li.appendChild(del);
    ul.appendChild(li);
  });
}

async function loadMessages(sid, silent) {
  const msgs = await fetchMessages(sid);
  if (sid !== state.currentSessionId || runs.has(sid)) return [];
  renderHistory(msgs);
  syncLastAnswerFromMessages(msgs);
  return msgs;
}

async function switchSession(sid, silent) {
  if (!sid || sid === state.currentSessionId || state.bookSwitching) return;
  keepDraft();
  clearEvidence();
  state.currentSessionId = sid;
  restoreDraft();
  showEmptyThread("正在读取会话…",true);
  rememberSession(state.selectedBook, sid);
  const list = await fetchSessions(state.selectedBook);
  if (sid !== state.currentSessionId) return;
  renderSessions(list);
  await renderSession(sid);
  syncComposer();
  if (!silent) showToast("已切换会话，接着问就行", "ok");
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

export async function startNewSession() {
  if (!state.selectedBook) {
    showToast("先选一本书，再新建会话", "err");
    return;
  }
  if (state.bookSwitching || state.starting) return;
  const doc = state.selectedBook;
  const oldSid = state.currentSessionId;
  const sid = await createSessionForBook(doc);
  if (state.selectedBook !== doc || state.currentSessionId !== oldSid) return;
  if (!sid) {
    showToast("新建会话失败", "err");
    return;
  }
  keepDraft();
  clearEvidence();
  state.currentSessionId = sid;
  restoreDraft();
  rememberSession(state.selectedBook, sid);
  const list = await fetchSessions(state.selectedBook);
  if (sid !== state.currentSessionId) return;
  renderSessions(list);
  showEmptyThread();
  syncComposer();
  input.focus();
}
