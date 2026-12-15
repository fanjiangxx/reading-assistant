import { stopRun } from "./chat-stream.js";
import { openEvidence, renderHits } from "./evidence.js";
import { paintRich, stripCiteNote } from "./markdown.js";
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
  proofForAnswer,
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

export function historyTurn(m) {
  const row = document.createElement("div");
  row.className = m.role === "user" ? "turn user-turn" : "turn assistant-turn";
  const roleEl = document.createElement("div");
  roleEl.className = "role";
  roleEl.textContent = m.role === "user" ? "你" : "助手";
  const body = document.createElement("div");
  body.className = "body";
  row.append(roleEl, body);
  if (m.role !== "assistant") {
    body.textContent = m.content || "";
    return row;
  }
  const meta = m.meta || {};
  const candidates = Array.isArray(m.hits) ? m.hits : [];
  const hits = meta.hits_source === "citations" ? [] : candidates;
  const report = paintRich(body, m.content || "", { hits });
  attachProof(row, hits, report, meta.interrupted || meta.stopped ? null : meta.evidence_v1);
  const warn = document.createElement("div");
  if (paintCitationWarning(warn, report, meta)) body.appendChild(warn);
  if (candidates.length) {
    row.classList.add("has-hits");
    row.addEventListener("click", (ev) => {
      if (ev.target.closest("button, .cite-invalid, summary")) return;
      selectTurnHits(row, candidates);
    });
  }
  return row;
}

export function selectTurnHits(row, hits) {
  const pool = Array.isArray(hits) ? hits : [];
  const proof = turnProofs.get(row) || null;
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

function buildAssistantTurn(run) {
  const turn = document.createElement("div");
  turn.className = "turn assistant-turn";
  const role = document.createElement("div");
  role.className = "role";
  role.textContent = run.label;
  const body = document.createElement("div");
  body.className = "body";

  const details = document.createElement("details");
  details.className = "think-block";
  details.open = true;
  const summary = document.createElement("summary");
  const label = document.createElement("span");
  label.className = "think-label";
  label.textContent = "正在检索";
  const dots = document.createElement("span");
  dots.className = "think-dots";
  dots.innerHTML = "<i></i><i></i><i></i>";
  summary.append(label, dots);
  const thinkText = document.createElement("div");
  thinkText.className = "think-text";
  details.append(summary, thinkText);

  const trace = document.createElement("details");
  trace.className = "trace-block";
  trace.open = true;
  const traceSummary = document.createElement("summary");
  const traceLabel = document.createElement("span");
  traceLabel.className = "trace-label";
  traceLabel.textContent = "检索过程";
  const traceCount = document.createElement("span");
  traceCount.className = "trace-count";
  traceSummary.append(traceLabel, traceCount);
  // 检索过程要能整段复制：步数多的时候，展开再手选根本不现实。
  const traceCopy = document.createElement("button");
  traceCopy.type = "button";
  traceCopy.className = "trace-copy";
  traceCopy.textContent = "复制";
  traceCopy.title = "复制完整检索过程";
  traceSummary.appendChild(traceCopy);
  const traceList = document.createElement("div");
  traceList.className = "trace-list";
  trace.append(traceSummary, traceList);
  // 点检索过程不要冒泡到"整轮"的点击（那会去刷新右栏）
  trace.addEventListener("click", (ev) => ev.stopPropagation());
  // 用户手动开合过，就别再自动收起（否则答完那一刻会被合上，看起来像"打不开"）。
  trace.addEventListener("toggle", () => {
    trace.dataset.userTouched = "1";
  });
  traceCopy.addEventListener("click", async (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    const text = (run.steps || [])
      .map((s) => (s.kind === "call" ? "› " : "✓ ") + (s.text || ""))
      .join("\n");
    try {
      await navigator.clipboard.writeText(text);
      traceCopy.textContent = "已复制";
    } catch (_) {
      traceCopy.textContent = "复制失败";
    }
    setTimeout(() => {
      traceCopy.textContent = "复制";
    }, 1600);
  });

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

  body.append(details, trace, answer, warning, actions);
  turn.append(role, body);
  return {
    turn,
    role,
    body,
    details,
    label,
    dots,
    thinkText,
    trace,
    traceSummary,
    traceLabel,
    traceCount,
    traceList,
    answer,
    warning,
    actions,
    stop,
    autoCollapsed: false,
    traceAutoCollapsed: false,
    painted: false,
  };
}

function paintTrace(ui, run) {
  const steps = run.steps || [];
  const count = steps.length;
  ui.trace.style.display = count ? "" : "none";
  ui.traceCount.textContent = count ? " · " + count + " 步" : "";
  if (!count) return;
  if (run.phase === "starting" || run.phase === "thinking") {
    ui.trace.open = true;
  } else if (!ui.traceAutoCollapsed && !ui.trace.dataset.userTouched) {
    ui.trace.open = false;
    ui.traceAutoCollapsed = true;
  }
  if (run.traceDirty) {
    ui.traceList.innerHTML = "";
    steps.forEach((s) => {
      const line = document.createElement("div");
      line.className = "trace-line " + (s.kind === "call" ? "call" : "result");
      const icon = document.createElement("span");
      icon.className = "trace-icon";
      icon.textContent = s.kind === "call" ? "›" : "✓";
      const text = document.createElement("span");
      text.className = "trace-text";
      text.textContent = s.text || "";
      line.append(icon, text);
      ui.traceList.appendChild(line);
    });
    ui.traceList.scrollTop = ui.traceList.scrollHeight;
    run.traceDirty = false;
  }
}

export function paintRun(run, scroll) {
  const ui = run.ui;
  if (!ui) return;
  const phase = run.phase;
  const labels = {
    starting: "正在检索",
    thinking: "正在整理",
    answering: "生成记录",
    done: "生成记录",
    error: "出错了",
    stopped: "已停止",
  };
  ui.turn.dataset.phase = phase;
  ui.role.textContent = run.label;
  ui.label.textContent = labels[phase] || "正在整理";
  const thinking = phase === "starting" || phase === "thinking";
  const hasThink = !!(run.think || "").trim();
  if (hasThink && (phase === "answering" || phase === "done")) {
    ui.label.textContent = "生成记录 · " + run.think.trim().length + " 字";
  }
  ui.dots.style.display = thinking ? "inline-flex" : "none";
  const showThink = hasThink || thinking;
  ui.details.style.display = showThink ? "" : "none";
  if (thinking) {
    ui.details.open = true;
  } else if (hasThink && !ui.autoCollapsed) {
    ui.details.open = false;
    ui.autoCollapsed = true;
  }
  ui.thinkText.textContent = run.think || "";
  paintTrace(ui, run);
  ui.stop.style.display = run.done ? "none" : "";
  if (!ui.painted) {
    const empty = run.done ? "（没有内容）" : phase === "starting" ? "正在检索书里相关内容…" : "";
    const report = paintRich(ui.answer, run.answer || empty, {
      hits: run.hits,
      warning: run.citeWarning,
      streaming: !run.done,
    });
    paintCitationWarning(ui.warning, run.done ? report : null, {}, run.citeWarning);
    if (run.done) {
      attachProof(ui.turn,run.hits || [],report,phase==="done"?run.evidence:null);
      if (run.sid===state.currentSessionId && state.lastHits===run.hits) {
        renderSourcesFor(run);
      }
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
  (run.base || []).forEach((m) => {
    thread.appendChild(historyTurn(m));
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
  state.lastQuestionText = run.question || "";
  state.lastAnswerText = run.answer || "";
}

export function syncLastAnswerFromMessages(msgs) {
  state.lastQuestionText = "";
  state.lastAnswerText = "";
  (msgs || []).forEach((m) => {
    if (m.role === "user") state.lastQuestionText = m.content || "";
    else if (m.role === "assistant") state.lastAnswerText = stripCiteNote(m.content);
  });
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

function attachProof(row,hits,report,record) {
  const proof=proofForAnswer(record,hits,report);
  turnProofs.set(row,proof);
  if (!proof.turn) return;
  const actions=document.createElement("div");
  actions.className="turn-tools";
  if (proof.sources.length) {
    const explore=document.createElement("button");
    explore.className="explore-turn";
    explore.textContent="查看依据与追问";
    explore.onclick=()=>{
      selectTurnHits(row,hits);
      const first=proof.sources.find(s=>s.links.length);
      if (first) openEvidence(first.hit);
      else document.dispatchEvent(new CustomEvent("desk-go",{detail:"sources"}));
    };
    actions.append(explore);
  }
  if (proof.parent) {
    const parent=document.createElement("button");
    parent.className="parent-link";
    const count=Array.isArray(proof.selections)?proof.selections.length:0;
    parent.textContent="回看原答"+(count?" · 选了 "+count+" 段":"");
    parent.onclick=()=>{
      const other=[...thread.querySelectorAll(".assistant-turn")].find(r=>turnProofs.get(r)?.turn===proof.parent);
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
      const sourceRow=[...thread.querySelectorAll(".assistant-turn")].find(r=>turnProofs.get(r)?.turn===proof.parent);
      const origin=turnProofs.get(sourceRow);
      for (const selection of proof.selections) {
        if (typeof selection?.quote!=="string") continue;
        const source=origin?.sources.find(item=>item.info?.id===selection.source_id)?.info;
        const el=document.createElement("blockquote");
        const title=document.createElement("strong");
        title.textContent=source ? (source.title || source.doc_id)+" · 第 "+source.page+" 页" : "原资料未载入";
        el.append(title,selection.quote);
        details.append(el);
      }
      actions.append(details);
    }
  }
  row.append(actions);
  document.dispatchEvent?.(new CustomEvent("proof-ready",{detail:row}));
}
