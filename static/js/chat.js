import { activeRunCount, isRunActive, renderRun, syncComposer } from "./chat-render.js";
import { bindRun } from "./chat-stream.js";
import { showToast } from "./library.js";
import { setPendingPassage } from "./reader.js";
import { renderScopeChips, shortBookName } from "./scope.js";
import { createSessionForBook, fetchMessages, rememberSession } from "./sessions.js";
import {
  MAX_ACTIVE_RUNS,
  clearEvidence,
  followDraft,
  uniqueQuote,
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
  bindFollowups();
  if (feynmanMode && tutorMode) {
    feynmanMode.addEventListener("change", () => {
      if (feynmanMode.checked) tutorMode.checked = true;
    });
  }
}

export function bindComposer() {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const follow=event.detail?.proof;
    const problem = follow ? event.detail.question : input.value.trim();
    if (follow && (state.proof!==follow || follow.sid!==state.currentSessionId || !follow.turn)) return;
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
    const useTutor = !follow && (!!(tutorMode && tutorMode.checked) || useFeynman);
    const label = follow ? "助手 · 追问" : useFeynman ? "导师 · 费曼" : useTutor ? "导师" : "助手";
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
      if (follow) {
        if (state.proof!==follow || state.currentSessionId!==sid) return;
        if (!base.some(m=>m.role==="assistant" && m.meta?.evidence_v1?.turn_id===follow.turn)) {
          showToast("原回答未载入，请重新打开会话。","err");
          return;
        }
      } else if (input.value.trim() !== problem) return;
      document.dispatchEvent?.(new Event("proof-reset"));
      clearEvidence();
      if (oldRun) runs.delete(sid);

      const run = {
        sid,
        rid: newRequestId(),
        docId: state.selectedBook,
        question: problem,
        parent:follow?.turn,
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
      if (follow) {
        bindRun(run,"/ask/evidence",{
          sid,turn_id:follow.turn,question:problem,selections:event.detail.selections,rid:run.rid
        });
        return;
      }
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

function bindFollowups() {
  const get=id=>document.getElementById(id);
  const actions=get("evidence-actions"), question=get("evidence-question"), chosen=get("chosen-evidence");
  const hint=get("proof-hint"), followup=get("followup-form"), ask=get("ask-proof");
  const whole=get("add-paragraph"), excerpt=get("add-excerpt");
  let selected="";
  function active() {
    const proof=state.proof;
    return proof?.turn && proof.sid===state.currentSessionId ? proof : null;
  }
  function paint() {
    const proof=active();
    actions.hidden=!proof;
    question.value="";
    chosen.replaceChildren();
    hint.textContent="";
    if (!proof) return;
    const draft=followDraft(proof);
    question.value=draft.text;
    followup.hidden=!draft.expanded;
    ask.setAttribute("aria-expanded",String(draft.expanded));
    ask.textContent=draft.expanded?"收起":"追问";
    for (const selection of draft.selections) {
      const source=proof.sources.find(s=>s.info?.id===selection.source_id);
      const remove=document.createElement("button");
      remove.type="button";
      const name=source ? shortBookName(source.info.title || source.hit.doc_id)+" · 第 "+source.hit.page+" 页" : "来源未载入";
      remove.textContent=name+" · "+selection.quote.slice(0,12)+(selection.quote.length>12?"…":"")+" ×";
      remove.title="移除选段 · "+selection.quote;
      remove.onclick=()=>{
        draft.selections=draft.selections.filter(item=>item!==selection);
        paint();
      };
      chosen.append(remove);
    }
    hint.textContent=draft.selections.length
      ? "仅用所选 "+draft.selections.length+" 段与原回答"
      : "选取高亮文字，或直接追问原回答";
    whole.disabled=!proof.current?.located;
    excerpt.disabled=whole.disabled || !selected;
  }
  function resetSelection() {
    selected="";
    paint();
  }
  for (const event of ["proof-change","proof-clear","proof-located"]) document.addEventListener(event,resetSelection);
  document.addEventListener("selectionchange",()=>{
    const mark=get("evidence-hit"), range=document.getSelection();
    if (!active() || !mark || !range?.rangeCount) return;
    selected=mark.contains(range.anchorNode) && mark.contains(range.focusNode) ? range.toString() : "";
    excerpt.disabled=whole.disabled || !selected.trim();
  });
  excerpt.onmousedown=e=>e.preventDefault();
  function add(all) {
    const proof=active();
    const source=proof?.current;
    if (!source?.located) return;
    const info=source.info, quote=all ? info.text : selected;
    if (!uniqueQuote(info.text,quote)) {
      hint.textContent="这段文字无法唯一定位，请加整段。";
      return;
    }
    const draft=followDraft(proof);
    if (draft.selections.some(s=>s.source_id===info.id && s.quote===quote)) {
      hint.textContent="这段文字已经添加。";
      return;
    }
    const size=draft.selections.reduce((n,s)=>n+Array.from(s.quote).length,Array.from(quote).length);
    if (draft.selections.length>=12 || size>24000) {
      hint.textContent="最多选择 12 段，共 24000 字。";
      return;
    }
    draft.selections.push({source_id:info.id,quote});
    paint();
  }
  whole.onclick=()=>add(true);
  excerpt.onclick=()=>add(false);
  function expand(challenge) {
    const draft=followDraft(active());
    draft.expanded=challenge || !draft.expanded;
    if (challenge && !draft.text.trim()) draft.text="这些依据是否足以支持原回答？请指出反例，并说明应保留还是修正原结论。";
    paint();
    if (draft.expanded) question.focus();
  }
  ask.onclick=()=>expand(false);
  get("challenge").onclick=()=>expand(true);
  question.oninput=()=>{
    const proof=active();
    if (proof) followDraft(proof).text=question.value;
  };
  followup.onsubmit=e=>{
    e.preventDefault();
    const proof=active();
    if (!proof) return;
    if (!question.value.trim()) {
      hint.textContent="请先写下追问。";
      question.focus();
      return;
    }
    if (Array.from(question.value).length>4000) {
      hint.textContent="请将问题缩短至 4000 字以内。";
      return;
    }
    const selections=followDraft(proof).selections.slice();
    if (!selections.length && !proof.sources.some(s=>s.info?.provided===true)) {
      hint.textContent="原答没有已记录的可用材料，请先选择原文。";
      return;
    }
    form.dispatchEvent(new CustomEvent("submit",{cancelable:true,detail:{proof,question:question.value.trim(),selections}}));
  };
}
