import { icon } from "./illustrations.js";
import { stopRun } from "./chat-stream.js";
import { openEvidence, renderHits } from "./evidence.js";
import { queueAnswer } from "./answer.js";
import { bindPreview, paintRich, stripCiteNote } from "./markdown.js";
import {
  MAX_CACHED_RUNS,
  button,
  clearEvidence,
  deepAsk,
  input,
  jumpBottomBtn,
  runs,
  sourcesList,
  state,
  thread,
  turnProofs
} from "./state.js";

export function defaultSourcesHtml() {
  return "<p class='empty'>提问后，可在这里查看回答引用的段落。</p>";
}

export function showEmptyThread(text,loading=false) {
  state.lastHits = [];
  state.lastAnswerText = "";
  state.lastQuestionText = "";
  sourcesList.innerHTML = defaultSourcesHtml();
  thread.innerHTML =
    (loading ? '<p class="empty loading">' : '<p class="empty">') +
    (text || "新会话，问第一个问题吧。") +
    "</p>";
  state.stickToBottom = true;
  updateJumpButton();
}

export function isRunActive(run) {
  return !!run && !run.done;
}

export function activeRunCount() {
  let n = 0;
  runs.forEach((r) => {
    if (isRunActive(r)) n += 1;
  });
  return n;
}

export function pruneRuns() {
  const done = [];
  runs.forEach((r) => {
    if (r.done) done.push(r);
  });
  done.sort((a, b) => (a.endedAt || 0) - (b.endedAt || 0));
  while (done.length > MAX_CACHED_RUNS) {
    const old = done.shift();
    runs.delete(old.sid);
  }
}

export function syncComposer() {
  const run = runs.get(state.currentSessionId);
  button.disabled = !!state.starting || !state.sessionReady || isRunActive(run);
  deepAsk.disabled = button.disabled;
  const tip = !state.sessionReady ? "请先确认会话" :
    isRunActive(run) ? "这一轮还在回答，等它结束或点停止" : "";
  button.title = tip;
  input.title = tip;
  updateJumpButton();
}

export function updateJumpButton() {
  if (!jumpBottomBtn) return;
  jumpBottomBtn.classList.toggle("show", !state.stickToBottom);
}

function messageTurn(role, text) {
  const row = document.createElement("div");
  row.className = role === "user" ? "turn user-turn" : "turn assistant-turn";
  const roleEl = document.createElement("div");
  roleEl.className = "role";
  roleEl.textContent = role === "user" ? "你" : "助手";
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = text || "";
  row.append(roleEl, body);
  return row;
}

function paintCitationWarning(node, report, meta, warning) {
  const unresolved = report?.items.some(item => !item.hit);
  const visible = !!(warning || unresolved || meta.cite_ok === false || meta.unknown > 0);
  node.style.display = visible ? "" : "none";
  if (!visible) return false;
  const problems = report ? [...report.unknown, ...report.mismatches] : [];
  const reliable = report && !report.incomplete &&
    (meta.unknown == null || meta.unknown === report.unknown.length);
  const count = warning ? Number(warning.count) : reliable ? problems.length : 0;
  node.className = "cite-warning";
  node.textContent = count > 0 ? "⚠ " + count + " 个出处未能核实" : "⚠ 本轮有出处未能核实";
  node.title = (warning?.cites || (reliable ? problems : [])).join("、");
  return true;
}

export function historicalHits(m,entry) {
  return m.role!=="assistant" || entry?.blocked || m.meta?.hits_source==="citations" || !Array.isArray(m.hits) ? [] : m.hits;
}

export function historyTurn(m,entry) {
  const row = document.createElement("div");
  row.className = m.role === "user" ? "turn user-turn" : "turn assistant-turn";
  const roleEl = document.createElement("div");
  roleEl.className = "role";
  roleEl.textContent = m.role === "user" ? (entry?.number ? "你 · 第 "+entry.number+" 问" : "你") :
    entry?.round ? "助手 · 回应第 "+entry.round.number+" 问" : entry?.blocked ? "助手 · 归属待核" : "助手";
  const body = document.createElement("div");
  body.className = "body";
  row.append(roleEl, body);
  const hits = historicalHits(m,entry);
  if (hits.length) row.classList.add("has-hits");
  row.addEventListener("click",ev=>{
    if (!ev.target.closest("button, .cite-invalid, summary")) selectTurnHits(row,hits);
  });
  if (m.role !== "assistant" || entry?.blocked) {
    body.textContent = m.content || "";
    return row;
  }
  row.appendChild(activityPanel(entry?.round));
  const meta = m.meta || {};
  const warn = document.createElement("div");
  const raw=m.content || "";
  if (needsProjection(raw,meta.evidence_v1,hits) || meta.interrupted || meta.stopped) {
    row.appendChild(warn);
    project(row,body,{warn,raw,hits,meta,record:meta.evidence_v1,status:"history",message:m,round:entry?.round});
    paintCitationWarning(warn,null,meta);
  } else {
    const report=paintRich(body,raw,{hits});
    if (paintCitationWarning(warn,report,meta)) body.appendChild(warn);
  }
  return row;
}

export function selectTurnHits(row, hits) {
  const pool = Array.isArray(hits) ? hits : [];
  const proof = pool.length && turnProofs.get(row) || null;
  const same = pool === state.lastHits && proof === state.proof;
  thread.querySelectorAll(".turn.active").forEach((el) => {
    if (el !== row) el.classList.remove("active");
  });
  if (row) row.classList.add("active");
  if (same) return;
  clearEvidence();
  state.lastHits = pool;
  state.proof = proof;
  document.dispatchEvent?.(new Event("proof-change"));
  if (pool.length) {
    renderHits(pool);
    sourcesList.scrollTop = 0;
  } else sourcesList.innerHTML = defaultSourcesHtml();
}

function activityPanel(round) {
  const lines=round?.actions ?? ["操作未记录"];
  const panel=document.createElement("details");
  panel.className="trace-block";
  panel.open=false;
  const heading=document.createElement("summary");
  heading.textContent=round?.actions ? "查证过程" : "查证过程 · 未记录";
  const list=document.createElement("div");
  list.className="trace-list";
  for (const text of lines) {
    const line=document.createElement("div");
    line.className="trace-line";
    line.textContent=text;
    list.appendChild(line);
  }
  const copy=document.createElement("button");
  copy.type="button";
  copy.className="trace-copy";
  copy.textContent="复制查证过程";
  copy.addEventListener("click",async()=>{
    try {
      await navigator.clipboard.writeText(lines.join("\n"));
      copy.textContent="已复制";
    } catch {
      copy.textContent="复制失败";
    }
    setTimeout(()=>{ copy.textContent="复制查证过程"; },1600);
  });
  panel.append(heading,list,copy);
  panel.addEventListener("click",ev=>ev.stopPropagation());
  return panel;
}

function buildAssistantTurn(run) {
  const turn = document.createElement("div");
  turn.className = "turn assistant-turn";
  const role = document.createElement("div");
  role.className = "role";
  role.textContent = run.label;
  const body = document.createElement("div");
  body.className = "body";

  const label=document.createElement("div");
  label.className="think-label";
  label.setAttribute?.("role","status");
  const answer = document.createElement("div");
  answer.className = "answer md-body";

  const warning = document.createElement("div");
  warning.className = "cite-warning";
  warning.style.display = "none";

  const actions = document.createElement("div");
  actions.className = "run-actions";
  const stop = document.createElement("button");
  stop.type = "button";
  stop.className = "stop-btn";
  stop.textContent = "停止";
  stop.addEventListener("click", () => stopRun(run));
  actions.appendChild(stop);

  body.append(label, answer, warning, actions);
  turn.append(role, body);
  return {
    turn,
    role,
    body,
    label,
    answer,
    warning,
    actions,
    stop,
    painted: false,
  };
}

export function paintRun(run, scroll) {
  const ui = run.ui;
  if (!ui) return;
  const phase = run.phase;
  ui.turn.dataset.phase=phase;
  ui.role.textContent=run.label;
  const busy=phase==="starting" || phase==="thinking";
  ui.label.textContent=phase==="error" ? (run.outcome==="aborted" ? "本轮已中断" : "本轮出错") :
    phase==="starting" ? "正在检索" : "正在整理";
  ui.label.hidden=!busy && phase!=="error";
  if (run.done && !ui.painted) ui.turn.appendChild(activityPanel(run.round));
  ui.stop.style.display = run.done ? "none" : "";
  if (!ui.painted) {
    const empty = run.done ? "（没有内容）" : phase === "starting" ? "正在检索书里相关内容…" : "";
    const raw=run.answer || empty;
    if (run.done && run.answer && needsProjection(raw,run.evidence,run.hits)) {
      project(ui.turn,ui.answer,{warn:ui.warning,run,raw,hits:run.hits,record:run.evidence,warning:run.citeWarning,
        status:phase==="done"?run.outcome:phase});
      paintCitationWarning(ui.warning,null,{},run.citeWarning);
    } else {
      const report=paintRich(ui.answer,raw,{hits:run.hits,warning:run.citeWarning,streaming:!run.done || phase!=="done"});
      paintCitationWarning(ui.warning, run.done ? report : null, {}, run.citeWarning);
    }
    ui.painted = run.done;
  }
  if (scroll) {
    if (state.stickToBottom) thread.scrollTop = thread.scrollHeight;
    else updateJumpButton();
  }
}

export function renderRun(run) {
  thread.innerHTML = "";
  (run.base || []).forEach((m,i) => {
    thread.appendChild(historyTurn(m,run.base.rounds?.[i]));
  });
  thread.appendChild(messageTurn("user", run.question));
  const ui = buildAssistantTurn(run);
  thread.appendChild(ui.turn);
  run.ui = ui;
  ui.turn.addEventListener("click", (ev) => {
    if (ev.target.closest("button, .cite-invalid, summary")) return;
    selectTurnHits(ui.turn, run.hits || []);
  });
  paintRun(run, false);
  renderSourcesFor(run);
  syncLastAnswer(run);
  thread.scrollTop = thread.scrollHeight;
  state.stickToBottom = true;
  updateJumpButton();
}

export function renderSourcesFor(run) {
  if (!run || !run.hits || !run.hits.length) {
    state.proof=null;
    document.dispatchEvent?.(new Event("proof-clear"));
    state.lastHits = [];
    sourcesList.innerHTML = defaultSourcesHtml();
    if (run && run.nearMiss && run.nearMiss.length) {
      sourcesList.appendChild(nearMissBlock(run.nearMiss));
    }
  } else {
    state.proof=turnProofs.get(run.ui?.turn) || null;
    document.dispatchEvent?.(new Event("proof-change"));
    renderHits(run.hits);
    sourcesList.scrollTop = 0;
  }
  if (run && run.rewriteNote) {
    const note = document.createElement("p");
    note.className = "empty";
    note.textContent = run.rewriteNote;
    sourcesList.insertBefore(note, sourcesList.firstChild);
  }
}

function nearMissBlock(items) {
  const wrap = document.createElement("div");
  wrap.className = "near-miss";
  const head = document.createElement("p");
  head.className = "near-miss-head";
  head.textContent = "没找到直接答案。下面是书里最接近的段落，可能和你要问的有关：";
  wrap.appendChild(head);
  items.forEach((item) => {
    const card = document.createElement("div");
    card.className = "near-miss-item";
    const text = document.createElement("div");
    text.className = "near-miss-text";
    text.textContent = String(item.text || "").slice(0, 160);
    const meta = document.createElement("div");
    meta.className = "near-miss-meta";
    meta.textContent = item.page ? "第 " + item.page + " 页" : "";
    card.appendChild(text);
    card.appendChild(meta);
    wrap.appendChild(card);
  });
  return wrap;
}

export function syncLastAnswer(run) {
  if (run.invalidRound || run.sessionIssue) return syncLastAnswerFromMessages([]);
  state.lastQuestionText = run.question || "";
  state.lastAnswerText = run.answer || "";
}

export function syncLastAnswerFromMessages(msgs) {
  state.lastQuestionText = "";
  state.lastAnswerText = "";
  const last=msgs?.rounds?.at(-1);
  if (last?.round) {
    state.lastQuestionText=last.round.question;
    state.lastAnswerText=stripCiteNote(last.message.content);
  }
}

export function schedulePaint(run) {
  if (run.raf) return;
  run.raf = requestAnimationFrame(() => {
    run.raf = 0;
    if (run.sid === state.currentSessionId) paintRun(run, true);
  });
}

export function bindThreadScroll() {
  thread.addEventListener("scroll", () => {
    const gap = thread.scrollHeight - thread.scrollTop - thread.clientHeight;
    const atBottom = gap < 48;
    if (atBottom !== state.stickToBottom) {
      state.stickToBottom = atBottom;
      updateJumpButton();
    }
  });
  if (jumpBottomBtn) {
    jumpBottomBtn.addEventListener("click", () => {
      thread.scrollTop = thread.scrollHeight;
      state.stickToBottom = true;
      updateJumpButton();
    });
  }
}

function needsProjection(raw,record,hits) {
  if (record && (hits?.length || record.turn_id || record.answer_version || record.sources)) return true;
  const prose=raw.replace(/\[[^\]\n]+?\s+p\.\s*\d+\]/gu,"");
  return /[\x60\\$<]|\]\(|^(\s*\|| {4}|\t|~~~)|\]\s*\[.*\]:/mu.test(prose) || /\]\(|^ {0,3}\[[^\]]+\]:/mu.test(raw);
}

function project(row,body,source) {
  const {hits}=source;
  const pending={sources:[],currentTurn:()=>false};
  turnProofs.set(row,pending);
  if (state.lastHits===hits) {
    state.proof=pending;
    renderHits(hits);
  }
  queueAnswer(row,body,source,{
    preview:bindPreview,
    open(link) {
      selectTurnHits(row,hits);
      openEvidence(link.source.hit,link.claim ? link : undefined);
    },
    ready(proof,report) {
      proof.round=source.round || source.run?.round;
      if (!proof.turn || source.meta?.cite_ok===false) paintCitationWarning(source.warn,report,source.meta || {},source.warning);
      turnProofs.set(row,proof);
      if (state.lastHits===hits) {
        state.proof=proof;
        document.dispatchEvent(new Event("proof-change"));
        if (hits.length) renderHits(hits);
      }
      if (proof.turn && proof.sources.some(s=>s.info)) attachProof(row,hits,proof);
    }
  });
}

function attachProof(row,hits,proof) {
  const actions=document.createElement("div");
  actions.className="turn-tools";
  if (proof.sources.some(s=>s.info)) {
    const explore=document.createElement("button");
    explore.className="explore-turn";
    explore.type="button";
    explore.title="查看本条回答的来源";
    explore.setAttribute("aria-label",explore.title);
    explore.innerHTML=icon("quote");
    explore.onclick=()=>{
      if (!proof.currentTurn()) return;
      selectTurnHits(row,hits);
      const first=proof.inline[0]?.link;
      const source=first?.source ?? proof.sources.find(s=>s.key && s.info?.provided);
      if (source) openEvidence(source.hit,first?.claim ? first : undefined);
      else document.dispatchEvent(new CustomEvent("desk-go",{detail:"sources"}));
    };
    actions.append(explore);
  }
  if (proof.parent && proof.origin) {
    const parent=document.createElement("button");
    parent.className="parent-link";
    const count=Array.isArray(proof.selections)?proof.selections.length:0;
    parent.textContent="回看原答"+(count?" · 选了 "+count+" 段":"");
    parent.onclick=()=>{
      const other=proof.origin.currentTurn() && proof.origin.row;
      if (!other) {
        parent.textContent="原答未载入";
        return;
      }
      other.tabIndex=-1;
      other.focus({preventScroll:true});
      other.scrollIntoView({block:"center"});
    };
    actions.append(parent);
    if (count) {
      const details=document.createElement("details");
      details.className="saved-selections";
      details.ontoggle=()=>{
        if (details.open) details.scrollIntoView({block:"nearest"});
      };
      const summary=document.createElement("summary");
      summary.textContent="本次选文";
      details.append(summary);
      const origin=proof.origin;
      for (const selection of proof.selections) {
        if (!proof.sources.some(s=>s.info && s.info.parent_source_id===selection?.source_id &&
            s.info.text===selection?.quote)) continue;
        const source=origin?.sources.find(item=>item.info?.id===selection.source_id);
        const el=document.createElement("blockquote");
        const title=document.createElement("strong");
        title.textContent=source ? source.title+" · 第 "+source.info.page+" 页" : "原资料未载入";
        el.append(title,selection.quote);
        details.append(el);
      }
      actions.append(details);
    }
  }
  row.append(actions);
  document.dispatchEvent?.(new CustomEvent("proof-ready",{detail:row}));
}
