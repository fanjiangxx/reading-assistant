import { activeRunCount, isRunActive, renderRun, syncComposer } from "./chat-render.js";
import { bindRun } from "./chat-stream.js";
import { showToast } from "./library.js";
import { setPendingPassage } from "./reader.js";
import { renderScopeChips } from "./scope.js";
import { createSessionForBook, fetchMessages, rememberSession } from "./sessions.js";
import {
  MAX_ACTIVE_RUNS,
  clearEvidence,
  feynmanMode,
  form,
  input,
  runs,
  sourcesList,
  state,
  tutorMode
} from "./state.js";

function newRequestId() {
  try {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  } catch (_) {}
  return (
    "r-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10)
  );
}

export function bindComposerMode() {
  if (feynmanMode && tutorMode) {
    feynmanMode.addEventListener("change", () => {
      if (feynmanMode.checked) tutorMode.checked = true;
    });
  }
}

export function bindComposer() {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const problem = input.value.trim();
    if (!problem) {
      showToast("先写一个问题再发", "err");
      input.focus();
      return;
    }
    if (state.starting) return;
    if (state.bookSwitching) {
      showToast("正在切换书，稍等一下再问", "err");
      return;
    }
    if (!state.selectedBook) {
      showToast("先选一本书再提问", "err");
      return;
    }
    const current = runs.get(state.currentSessionId);
    if (current && (current.stopping || current.stopFailed)) {
      showToast(current.stopping ? "正在确认停止，请稍后再发" : "上轮还未确认停止，请先点停止重试", "err");
      return;
    }
    if (isRunActive(current)) {
      showToast("这一轮还在回答，等它答完或点停止", "err");
      return;
    }
    if (activeRunCount() >= MAX_ACTIVE_RUNS) {
      showToast("同时最多 3 个回答，等一个结束再问", "err");
      return;
    }

    const useFeynman = !!(feynmanMode && feynmanMode.checked);
    if (useFeynman && tutorMode) tutorMode.checked = true;
    const useTutor = !!(tutorMode && tutorMode.checked) || useFeynman;
    const label = useFeynman ? "Tutor·费曼" : useTutor ? "Tutor" : "助手";
    const passageToSend =
      !useTutor && state.pendingPassage ? state.pendingPassage.slice(0, 800) : "";

    state.starting = true;
    syncComposer();
    try {
      let sid = state.currentSessionId;
      const book = state.selectedBook;
      const version = state.bookSwitchToken;
      if (!sid) {
        // 还没会话（只是翻到这本书）：现在建，建完立刻挂到书下面。
        sid = await createSessionForBook(state.selectedBook);
        if (book !== state.selectedBook || version !== state.bookSwitchToken || state.currentSessionId) return;
        if (!sid) {
          showToast("会话创建失败，请重试", "err");
          return;
        }
        state.currentSessionId = sid;
        rememberSession(state.selectedBook, sid);
      }
      const oldRun = runs.get(sid);
      if (isRunActive(oldRun)) {
        showToast("这一轮还在回答，等它答完或点停止", "err");
        return;
      }
      // 先取这轮之前的消息做底稿：服务端会马上把新问题落库，底稿不能重复。
      const base = await fetchMessages(sid);
      if (book !== state.selectedBook || sid !== state.currentSessionId || version !== state.bookSwitchToken) return;
      if (input.value.trim() !== problem) return;
      clearEvidence();
      if (oldRun) runs.delete(sid);

      const run = {
        sid,
        rid: newRequestId(),
        docId: state.selectedBook,
        question: problem,
        base,
        think: "",
        answer: "",
        steps: [],
        traceDirty: false,
        hits: [],
        nearMiss: [],
        rewriteNote: "",
        phase: "starting",
        done: false,
        label,
        startedAt: Date.now(),
        endedAt: 0,
        es: null,
        ui: null,
        raf: 0,
        painted: false,
        listRefreshed: false,
      };
      runs.set(sid, run);
      renderRun(run);
      sourcesList.innerHTML = "<p class='empty'>正在查找原文…</p>";
      state.lastHits = [];
      input.value = "";
      setPendingPassage("");

      const endpoint = useTutor ? "/tutor" : "/ask";
      let url =
        endpoint +
        "?problem=" +
        encodeURIComponent(problem) +
        "&session_id=" +
        encodeURIComponent(sid);
      if (state.selectedBook) {
        url += "&doc_id=" + encodeURIComponent(state.selectedBook);
      }
      if (useFeynman) {
        const lower = problem.toLowerCase();
        const quizHint =
          /小测|出题|考考我|quiz|测验/.test(problem) ||
          lower.includes("quiz");
        url += "&mode=" + encodeURIComponent(quizHint ? "quiz" : "feynman");
      }
      if (passageToSend) {
        url += "&passage=" + encodeURIComponent(passageToSend);
      }
      // 显式加入的书只参与本轮检索。
      const docIdList = [];
      if (state.selectedBook) docIdList.push(state.selectedBook);
      state.scopeBooks.forEach((name) => {
        if (name && !docIdList.includes(name)) docIdList.push(name);
      });
      if (docIdList.length > 1) {
        url += "&doc_ids=" + encodeURIComponent(docIdList.join(","));
      }
      url += "&rid=" + encodeURIComponent(run.rid);
      bindRun(run, url);
      state.scopeBooks = [];
      renderScopeChips();
    } finally {
      state.starting = false;
      syncComposer();
    }
  });
}
