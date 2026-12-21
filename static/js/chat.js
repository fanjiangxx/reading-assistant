import { activeRunCount, isRunActive, renderRun, syncComposer } from "./chat-render.js";
import { bindRun } from "./chat-stream.js";
import { showToast } from "./library.js";
import { setPendingPassage } from "./reader.js";
import { renderScopeChips, shortBookName } from "./scope.js";
import { createSessionForBook, fetchMessages } from "./sessions.js";
import {
  MAX_ACTIVE_RUNS,
  clearEvidence,
  followDraft,
  eligibleQuote,
  sourceWindow,
  windowPieces,
  withinWindow,
  deepAsk,
  form,
  input,
  runs,
  sourcesList,
  state
} from "./state.js";

function newRequestId() {
  try {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  } catch (_) {}
  return (
    "r-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10)
  );
}

function teachingRequest(problem) {
  const request = problem.replace(/^(?:请\s*)?(?:帮我\s*)?/, "");
  if (/^(?:出题|考考我|给我出题|来个小测|quiz\b)/i.test(request)) return "quiz";
  if (/^(?:让我讲一遍|核对我的讲解|听我讲一遍)/.test(request)) return "feynman";
  return "";
}

const picked=new WeakMap();

function sourceIssue(proof,source,selection) {
  const check=state.sourceReview?.(proof,source);
  const saved=selection && picked.get(selection);
  if (saved && (saved.check!==check || saved.epoch!==check.block.epoch)) return check?.denied ? "denied" : "changed";
  return check?.issue;
}

function reviewHint(proof,selections) {
  if (selections.length) {
    for (const item of selections) {
      const source=proof.sources.find(s=>s.info?.id===item.source_id);
      const issue=sourceIssue(proof,source,item);
      if (issue==="changed") return "选段已失效，请移除后重新选取。";
      if (issue==="denied") return "选段不可用，请移除。";
      if (issue) return "请点出处重新核对，或移除待核选段。";
    }
  } else if (proof.sources.some(s=>s.info?.provided && sourceIssue(proof,s))) {
    return "部分来源待核，请点出处核对或只选可用段落。";
  }
  return "";
}

function followIntent(proof,selections) {
  const {currentUser,bookSwitchToken,bookLoadToken,selectedBook,sessionChoice}=state;
  const picks=followDraft(proof).selections;
  const chosen=()=>proof.sources.filter(s=>s.info?.provided &&
    (!selections.length || selections.some(item=>item.source_id===s.info.id)));
  const snapshot=chosen().map(source=>{
    const check=state.sourceReview?.(proof,source);
    return {check,revision:check?.revision};
  });
  return ()=>{
    const current=chosen();
    return currentUser===state.currentUser && state.proof===proof && bookSwitchToken===state.bookSwitchToken &&
      picks===followDraft(proof).selections && bookLoadToken===state.bookLoadToken &&
      selectedBook===state.selectedBook && state.sessionChoice===sessionChoice && state.sessionReady &&
      !reviewHint(proof,selections) && current.length===snapshot.length &&
      snapshot.every(({check,revision},i)=>check===state.sourceReview?.(proof,current[i]) && revision===check?.revision);
  };
}

export function bindComposer() {
  deepAsk.addEventListener("click", event => {
    if (deepAsk.disabled || state.following || state.starting || !state.sessionReady) return;
    state.deepMode = !state.deepMode;
    state.syncMode();
    // Pointer users can continue typing. Keyboard activation keeps focus on the toggle.
    if (event.detail>0 && !input.disabled) input.focus({preventScroll:true});
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const follow=event.detail?.proof;
    const problem = follow ? event.detail.question : input.value.trim();
    if (follow && (state.proof!==follow || follow.sid!==state.currentSessionId || !follow.currentTurn())) return;
    const ready=follow && followIntent(follow,event.detail.selections);
    if (follow && !ready()) return;
    if (!problem) {
      input.focus();
      return;
    }
    if (state.starting || !state.sessionReady) return;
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

    if (!follow && state.prepareScope && !state.prepareScope(problem)) return;
    const thinking=state.thinking;
    const useTutor = !follow && state.deepMode && !state.pendingPassage && !state.passageRef;
    const snapshot = {book:state.selectedBook, text:input.value, extra:[...state.scopeBooks], bookOffsets:new Map(state.bookOffsets), deepMode:state.deepMode};
    const label = follow ? "助手 · 追问" : useTutor ? "助手 · 深入查证" : "助手";
    const {passageRef,pendingPassage,bookLoadToken}=state;
    const passageVersion=passageRef?.origin?.version;
    if (!follow && pendingPassage && Array.from(pendingPassage).length>800) {
      showToast("选文超过 800 字，请缩短后再发。","err");
      return;
    }
    function unchangedPassage() {
      if (follow) return true;
      if (state.passageRef!==passageRef || state.pendingPassage!==pendingPassage ||
          (pendingPassage && (!passageVersion || pendingPassage!==passageRef?.quote)) ||
          (passageRef && (bookLoadToken!==state.bookLoadToken || !state.passageReady() ||
           state.publicationPending?.(state.selectedBook)))) {
        showToast("请核对资料，重选或清除选文后再发。","err");
        return false;
      }
      return true;
    }
    if (!unchangedPassage()) return;

    const attempt={};
    state.starting=attempt;
    syncComposer();
    try {
      let choice=state.sessionChoice;
      let sid=state.currentSessionId;
      let base;
      if (!sid) {
        const created=await createSessionForBook();
        if (!created || state.starting!==attempt) return;
        choice=created.choice;
        sid=choice.sid;
        base=created.messages;
      }
      const oldRun = runs.get(sid);
      if (isRunActive(oldRun)) {
        showToast("这一轮还在回答，等它答完或点停止", "err");
        return;
      }
      // 先取这轮之前的消息做底稿：服务端会马上把新问题落库，底稿不能重复。
      base ??= await fetchMessages(sid);
      if (!base || state.starting!==attempt || choice!==state.sessionChoice ||
          sid!==state.currentSessionId || !state.sessionReady) return;
      if (follow) {
        const confirmed=ready() && await follow.confirmHistory(base,event.detail.selections);
        if (!state.sessionReady || choice!==state.sessionChoice || state.starting!==attempt || state.proof!==follow || state.currentSessionId!==sid || !follow.currentTurn() ||
            state.following!==follow || input.value.trim()!==problem ||
            JSON.stringify(event.detail.selections)!==JSON.stringify(followDraft(follow).selections)) return;
        if (!ready()) {
          document.dispatchEvent(new CustomEvent("review-rejected",{
            detail:reviewHint(follow,event.detail.selections) || "核对状态有变，请确认后再发送。"
          }));
          return;
        }
        if (!confirmed) {
          showToast("原回答或资料已变化，请重新打开会话。","err");
          return;
        }
      } else if (state.following || input.value !== snapshot.text || snapshot.book !== state.selectedBook ||
                 state.deepMode !== snapshot.deepMode || JSON.stringify(state.scopeBooks)!==JSON.stringify(snapshot.extra)) return;
      if (!unchangedPassage()) return;
      const passageToSend=!useTutor && !follow && pendingPassage ? pendingPassage : "";
      const run = {
        sid,
        rid: newRequestId(),
        docId: state.selectedBook,
        question: problem,
        passage:passageToSend ? {quote:passageToSend,doc:state.selectedBook,
          version:passageVersion,start:passageRef.start ?? null} : null,
        draft:follow?null:{...snapshot,passage:pendingPassage,passageRef},
        parent:follow?.turn,
        base,
        thinking,
        research:!!useTutor,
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
      function begin() {
        if (state.currentSessionId!==sid || run.ui) return;
        document.dispatchEvent?.(new Event("proof-reset"));
        clearEvidence();
        renderRun(run);
        sourcesList.innerHTML = "<p class='empty'>正在查找原文…</p>";
        state.lastHits = [];
      }
      if (follow) {
        function rejected(message) {
          if (oldRun) runs.set(sid,oldRun);
          else runs.delete(sid);
          syncComposer();
          if (choice===state.sessionChoice && state.following===follow &&
              state.proof===follow && follow.currentTurn()) {
            document.dispatchEvent(new CustomEvent("review-rejected",{detail:message}));
          }
        }
        bindRun(run,"/ask/evidence",{
          sid,turn_id:follow.turn,question:problem,selections:event.detail.selections,rid:run.rid
        },{begin,rejected});
        return;
      }
      begin();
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
      const mode = useTutor && teachingRequest(problem);
      if (mode) url += "&mode=" + mode;
      if (passageToSend) {
        run.passageVersion=passageVersion;
        url += "&passage=" + encodeURIComponent(passageToSend);
        if (run.passage.start!=null) url+="&passage_start="+run.passage.start;
      }
      // 显式加入的书只参与本轮检索。
      const docIdList = [];
      if (state.selectedBook) docIdList.push(state.selectedBook);
      snapshot.extra.forEach((name) => {
        if (name && !docIdList.includes(name)) docIdList.push(name);
      });
      if (docIdList.length > 1) {
        url += "&doc_ids=" + encodeURIComponent(docIdList.join(","));
      }
      url += "&rid=" + encodeURIComponent(run.rid);
      bindRun(run, url);
      state.scopeBooks = [];
      state.bookOffsets = new Map();
      renderScopeChips();
    } finally {
      if (state.starting===attempt) {
        state.starting=false;
        syncComposer();
      }
    }
  });
}

function selectedRange(mark,info) {
  const selection=document.getSelection();
  if (selection?.rangeCount!==1 || selection.isCollapsed || mark.textContent!==info.text) return;
  const range=selection.getRangeAt(0);
  if (!mark.contains(range.startContainer) || !mark.contains(range.endContainer)) return;
  const prefix=document.createRange();
  prefix.selectNodeContents(mark);
  function offset(node,position) {
    prefix.setEnd(node,position);
    const before=prefix.toString();
    if (/[\uD800-\uDBFF]$/.test(before)) return NaN;
    return Array.from(before).length;
  }
  const start=offset(range.startContainer,range.startOffset);
  const end=offset(range.endContainer,range.endOffset);
  if (!withinWindow(info,start,end)) {
    return {error:sourceWindow(info) ? "请分段选择。" : "原文分段有误，请重新提问。"};
  }
  return {quote:Array.from(info.text).slice(start,end).join("")};
}

export function bindFollowups() {
  const get=id=>document.getElementById(id);
  const actions=get("evidence-actions"), question=input, chosen=get("chosen-evidence");
  const hint=get("proof-hint"), followup=get("followup-form"), ask=get("ask-proof");
  const whole=get("add-paragraph"), excerpt=get("add-excerpt");
  const home=form.parentElement;
  const placeholder=input.placeholder;
  const label=get("follow-label");
  let original="";
  const narrow=window.matchMedia("(max-width: 739px)");
  const summary=document.createElement("button");
  summary.type="button";
  summary.id="selection-summary";
  summary.hidden=true;
  summary.setAttribute("aria-controls","chosen-evidence");
  chosen.before(summary);
  let selected="";
  let warning="";
  function active() {
    const proof=state.proof;
    return proof?.turn && proof.sid===state.currentSessionId && proof.sources.some(s=>s.info) ? proof : null;
  }
  function showSelections(draft,review=false) {
    const count=draft?.selections.length || 0;
    const compact=narrow.matches && count>1 && draft.expanded;
    const moveFocus=compact && !review && chosen.contains(document.activeElement);
    summary.hidden=!compact;
    summary.textContent=compact ? "已选 "+count+" 段" : "";
    summary.setAttribute("aria-expanded",String(compact && review));
    chosen.hidden=compact && !review;
    if (moveFocus) summary.focus({preventScroll:true});
    const issue=draft && reviewHint(active(),draft.selections);
    if (!draft) hint.textContent="";
    else if (warning || issue) hint.textContent=warning || issue;
    else hint.textContent="";
  }
  function updateSummary(review) {
    const proof=active();
    showSelections(proof && followDraft(proof),review);
  }
  summary.onclick=()=>updateSummary(chosen.hidden);
  narrow.addEventListener("change",()=>{
    placeInput();
    updateSummary(false);
  });
  function placeInput() {
    const compact=!!state.following && narrow.matches;
    followup.hidden=!compact;
    const target=compact ? followup : home;
    if (target && form.parentElement!==target) {
      const focused=document.activeElement===input;
      target.append(form);
      if (focused) input.focus({preventScroll:true});
    }
  }
  function edit(proof) {
    if (proof!==state.following) {
      if (state.following) {
        const draft=followDraft(state.following);
        draft.text=input.value;
        draft.expanded=false;
        input.value=original;
        original="";
      }
      state.following=proof;
      if (proof) {
        original=input.value;
        input.value=followDraft(proof).text;
      }
    }
    form.setAttribute("data-follow",String(!!proof));
    renderScopeChips();
    label.hidden=get("send-followup").hidden=!proof;
    input.placeholder=proof?"继续追问…":state.selectedBook ? "向《"+shortBookName(state.selectedBook)+"》提问…" : placeholder;
    input.setAttribute("aria-label",proof?"追问原回答":"问题");
    if (proof && label.firstElementChild) {
      const count=followDraft(proof).selections.length;
      label.firstElementChild.textContent=count?"原回答 · "+count+" 段选文":"追问原回答";
    }
    placeInput();
  }
  function cancel() {
    edit(null);
    paint();
  }
  followup.addEventListener("focusin",()=>requestAnimationFrame(()=>{
    if (followup.matches(":focus-within")) followup.scrollIntoView({block:"nearest",inline:"nearest"});
  }));
  get("cancel-follow").onclick=()=>{cancel();ask.focus();};
  for (const name of ["proof-closed","proof-reset","account-clearing"]) document.addEventListener(name,cancel);
  function warn(message) {
    warning=message;
    hint.textContent=message;
  }
  document.addEventListener("review-rejected",event=>{
    warn(event.detail);
    question.focus({preventScroll:true});
  });
  function paint(review=false) {
    const proof=active();
    actions.hidden=!proof;
    warning="";
    const draft=proof && followDraft(proof);
    edit(draft?.expanded ? proof : null);
    chosen.replaceChildren();
    showSelections(draft,review);
    if (!proof) return;
    ask.setAttribute("aria-expanded",String(draft.expanded));
    ask.textContent=draft.expanded?"收起":"追问";
    for (const selection of draft.selections) {
      const source=proof.sources.find(s=>s.info?.id===selection.source_id);
      const remove=document.createElement("button");
      remove.type="button";
      const name=document.createElement("span");
      name.textContent=source ? shortBookName(source.title || source.info.title || source.hit.doc_id) : "来源未载入";
      if (source?.title) name.title=source.title;
      const page=source ? " · 第 "+source.hit.page+" 页" : "";
      const preview=document.createElement("span");
      const issue=sourceIssue(proof,source,selection);
      const text=issue==="denied" ? "不可用" : issue==="changed" ? "已失效" : issue ? "待核对" : selection.quote;
      preview.textContent=text.slice(0,12)+(text.length>12?"…":"");
      const label=document.createElement("span");
      label.append(name,page+" · ",preview);
      remove.append(label," ×");
      remove.setAttribute("aria-label","移除选段 · "+label.textContent);
      remove.title="移除选段 · "+text;
      remove.onclick=()=>{
        const index=draft.selections.indexOf(selection);
        draft.selections=draft.selections.filter(item=>item!==selection);
        paint(true);
        const next=chosen.children[index] || chosen.children[index-1];
        (next || ask).focus();
      };
      chosen.append(remove);
    }
    const source=sourceIssue(proof,proof.current) ? null : proof.current;
    const parts=source?.located ? windowPieces(source.readingInfo || source.info) : [];
    whole.disabled=!parts.length;
    whole.textContent=parts.length>1 ? "分段引用" : "引用整段";
    whole.title=parts.length>1 ? "分别加入 "+parts.length+" 段" :
      source?.located && !sourceWindow(source.info) ? "原文分段有误，请重新提问。" :
      source?.located && !parts.length ? "无法核对整段，请手选原文" : "";
    excerpt.disabled=!source?.located || !selected.trim();
  }
  function resetSelection() {
    state.selectionTools?.("");
    selected="";
    paint();
  }
  for (const event of ["proof-change","proof-clear","proof-located"]) document.addEventListener(event,resetSelection);
  document.addEventListener("selectionchange",()=>{
    const mark=get("evidence-hit"), source=active()?.current;
    const range=source?.located && !sourceIssue(active(),source) && mark && selectedRange(mark,source.readingInfo || source.info);
    selected=range?.quote || "";
    excerpt.disabled=!selected.trim();
    state.selectionTools?.(selected,source,active());
    if (range?.error) warn(range.error);
    else if (selected && warning) {
      warning="";
      updateSummary(!chosen.hidden);
    }
  });
  excerpt.onmousedown=e=>e.preventDefault();
  function add(all) {
    const proof=active();
    const source=proof?.current;
    if (!source?.located || sourceIssue(proof,source)) return;
    const info=source.readingInfo || source.info;
    const quotes=all ? windowPieces(info) : [selectedRange(get("evidence-hit"),info)?.quote];
    if (!quotes.length || !quotes.every(quote=>eligibleQuote(info,quote))) {
      warn(whole.disabled ? "请重选一段不重复的文字。" : "这段文字无法唯一定位，请引用整段。");
      return;
    }
    const draft=followDraft(proof);
    const added=quotes.filter(q=>!draft.selections.some(s=>s.source_id===info.id && s.quote===q));
    if (!added.length) {
      warn("这段文字已经添加。");
      return;
    }
    const check=state.sourceReview?.(proof,source);
    const next=draft.selections.concat(added.map(quote=>{
      const item={source_id:info.id,quote};
      if (check) picked.set(item,{check,epoch:check.block.epoch});
      return item;
    }));
    if (next.length>12 || next.reduce((n,s)=>n+Array.from(s.quote).length,0)>24000) {
      warn("最多选择 12 段，共 24000 字。");
      return;
    }
    draft.selections=next;
    paint();
    return true;
  }
  whole.onclick=()=>add(true);
  excerpt.onclick=()=>{
    if (add(false) && state.selectionTools) {
      document.getSelection()?.removeAllRanges();
      if (!followDraft(active()).expanded) expand(false);
      else question.focus();
    }
  };
  function expand(challenge) {
    const draft=followDraft(active());
    draft.expanded=challenge || !draft.expanded;
    if (challenge && !draft.text.trim()) {
      draft.text="这些依据是否足以支持原回答？请指出反例，并说明应保留还是修正原结论。";
      if (state.following===active()) question.value=draft.text;
    }
    paint();
    if (draft.expanded) question.focus();
  }
  ask.onclick=()=>expand(false);
  get("challenge").onclick=()=>expand(true);
  question.oninput=()=>{
    const proof=active();
    if (proof && state.following===proof) followDraft(proof).text=question.value;
  };
  form.addEventListener("submit",e=>{
    if (!state.following || e.detail?.proof) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    const proof=active();
    if (!proof) return;
    if (!question.value.trim()) {
      warn("请先写下追问。");
      question.focus();
      return;
    }
    if (Array.from(question.value).length>4000) {
      warn("请将问题缩短至 4000 字以内。");
      return;
    }
    const selections=followDraft(proof).selections.slice();
    const issue=reviewHint(proof,selections);
    if (issue) {
      warn(issue);
      question.focus({preventScroll:true});
      return;
    }
    if (!proof.currentTurn() || selections.some(s=>!proof.sources.some(p=>
        p.info?.provided===true && p.info.id===s.source_id && eligibleQuote(p.info,s.quote)))) {
      warn("选文已变化，请重新选择。");
      return;
    }
    if (!selections.length && proof.sources.some(s=>s.info?.provided && !sourceWindow(s.info))) {
      warn("原文分段有误，请选择其他来源或重新提问。");
      question.focus({preventScroll:true});
      return;
    }
    if (!selections.length && !proof.sources.some(s=>s.info?.provided===true)) {
      warn("原答没有已记录的可用材料，请先选择原文。");
      return;
    }
    form.dispatchEvent(new CustomEvent("submit",{cancelable:true,detail:{proof,question:question.value.trim(),selections}}));
  },true);
}
