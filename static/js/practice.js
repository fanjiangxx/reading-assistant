import { currentUserEl, readerBody, state, thread, turnProofs, uniqueQuote } from "./state.js";
import { button, confirmAbandon, createPanel, node, renderPanel, sourceLabel } from "./practice-view.js";

const messages = {
  401: "请重新登录。", 403: "请从当前账号的页面进入练习。",
  404: "找不到这道练习，请返回书库。", 409: "出处或练习有变化，请返回核对最新进度。",
  413: "内容过长，请缩短后再试。", 415: "请刷新页面后再试。",
  422: "请检查选段和讲解内容后再试。", 429: "操作太频繁，请稍后再试。",
  503: "练习暂时无法保存，请稍后再试。"
};

async function request(id, payload, signal) {
  if (!navigator.onLine) throw new Error();
  const options = {signal, cache:"no-store", credentials:"same-origin", mode:"same-origin"};
  if (payload) Object.assign(options, {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload),
    keepalive:payload.action === "draft"
  });
  const response = await fetch(id ? "/practice/" + encodeURIComponent(id) : "/practice", options);
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(messages[response.status] || "暂时无法连接，请稍后重试。");
    error.status = response.status;
    throw error;
  }
  if (!data || typeof data !== "object") throw new Error();
  return data;
}

function eventId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint32Array(4)),n=>n.toString(16).padStart(8,"0")).join("");
}

function sourceFor(proof, current) {
  const info = current?.info;
  if (!proof?.turn || !proof.sid || proof.sid !== state.currentSessionId || !proof.sources.includes(current) ||
      info?.provided !== true || !info.id || typeof info.text !== "string" || !info.text.trim()) return null;
  return {sid:proof.sid, turn_id:proof.turn, source_id:info.id};
}

function located() {
  const proof = state.proof, current = proof?.current, mark = document.querySelector("#evidence-hit");
  if (!current?.located || !mark || mark.textContent !== current.info?.text) return null;
  return sourceFor(proof,current);
}

function summary(card) {
  const {id, version, status, due_at} = card;
  return {id, version, status, due_at};
}

export function bindPractice() {
  if (document.querySelector("dialog.practice")) return;
  const panel = createPanel();
  const {box, page, footer, notice} = panel;
  const start = button("start","试着讲一遍"), resume = button("resume","", "resume");
  start.hidden = resume.hidden = true;
  (document.querySelector("#proof-extras") || document.querySelector(".proof-tools")).append(start);
  document.querySelector("#books-pane").before(resume);
  let account, open, summaryRequest, selected = "", overview = {};
  const skipped = new Set(), drafts = new Map();

  function ready() {
    return !!account?.id && account === state.currentUser && navigator.onLine;
  }

  function available() {
    return [overview.active,overview.due].find(s => s?.id && !skipped.has(s.id));
  }

  function paintResume() {
    const row = available();
    resume.hidden = !row || !ready();
    resume.textContent = row ? (row.status === "scheduled" ? "复习一题" : "继续练习") : "";
  }

  async function refresh() {
    if (!ready() || open) return;
    summaryRequest?.abort();
    const ctl = summaryRequest = new AbortController();
    try {
      const data = await request(null, null, ctl.signal);
      if (!ctl.signal.aborted && account === state.currentUser) {
        overview = data;
        paintResume();
      }
    } catch {
      // Reading remains available when there is no practice storage.
    }
  }

  function syncAccount() {
    if (state.currentUser === account) return;
    account = state.currentUser;
    summaryRequest?.abort();
    close(false);
    selected = "";
    overview = {};
    drafts.clear();
    skipped.clear();
    syncEntries();
  }

  function openPanel(opener, row = null) {
    summaryRequest?.abort();
    const menu=opener?.closest?.(".reader-menu");
    if (menu) opener=menu.id==="proof-extras" ? document.getElementById("proof-more")
      : menu.closest(".turn-tools")?.querySelector(".answer-more") || opener;
    open = {opener, row, owner:account, book:state.selectedBook, scroll:readerBody.scrollTop,
      draft:"", card:null, timer:null, pending:null, rating:null};
    page.replaceChildren();
    footer.replaceChildren();
    busy("");
    box.showModal();
  }

  function close(restore = true) {
    if (!open) return;
    const session = open;
    open = null;
    clearTimeout(session.timer);
    session.pending?.abort();
    box.close();
    page.replaceChildren();
    footer.replaceChildren();
    notice.replaceChildren();
    if (!restore || session.owner !== state.currentUser) return;
    syncSelection();
    if (state.selectedBook === session.book) readerBody.scrollTop = session.scroll;
    const targets = [session.opener, readerBody, document.querySelector("#book-search"),
      document.querySelector('[data-shelf="notes"]')];
    targets.find(el=>el?.getClientRects().length)?.focus({preventScroll:true});
  }

  function remember(card) {
    if (overview.active?.id === card.id) overview.active = null;
    if (overview.due?.id === card.id) overview.due = null;
    if (["answering","feedback"].includes(card.status)) overview.active = summary(card);
    paintResume();
  }

  function show(card, action) {
    if (card.status === "abandoned") {
      drafts.delete(card.id);
      remember(card);
      close();
      return;
    }
    const session = open;
    session.row = summary(card);
    session.card = card;
    session.rating = null;
    session.confirming = false;
    skipped.delete(card.id);
    if (action === "retry" || action === "review" || card.status !== "answering") drafts.delete(card.id);
    session.draft = drafts.get(card.id) ?? card.draft ?? "";
    remember(card);
    renderPanel(panel,card,session.draft,action);
  }

  function busy(label) {
    const locked = !!label;
    page.inert = footer.inert = locked;
    box.setAttribute("aria-busy", String(locked));
    notice.textContent = label;
  }

  function stale(row) {
    open.card = null;
    open.draft = drafts.get(row.id) ?? "";
    notice.replaceChildren();
    page.replaceChildren(node("h2","question","暂时无法核对原文"),
      node("p","sub","出处有变化或已不可用。你可以先返回阅读，也可以放弃这题，从新的回答开始练习。"));
    if (open.draft) {
      const copy = node("p","written",open.draft);
      copy.tabIndex = 0;
      page.append(node("h3","caption","未保存的讲解 · 仅留在本页，可先复制"),copy);
    }
    footer.replaceChildren(button("abandon","放弃练习","quiet"),button("reload","重新读取"),
      button("back","回到阅读","main"));
    footer.lastElementChild.focus();
  }

  function errorState(error, retry) {
    const status = error.status, row = open.row;
    if (status === 409 && row) {
      stale(row);
      return;
    }
    if (status === 404 && row) {
      drafts.delete(row.id);
      remember({id:row.id});
      page.replaceChildren();
      footer.replaceChildren();
      open.card = null;
    }
    const message = messages[status] || "暂时没有收到结果，请稍后重试。";
    notice.textContent = message;
    if (!status || status >= 500 || status === 429) {
      const again = button("resend","重试");
      again.onclick = retry;
      notice.append(again);
    }
    if (open.card?.status === "answering" && open.card.draft !== open.draft) {
      const keep = button("keep","仅留在本页并返回");
      keep.onclick = () => close();
      notice.append(keep);
    }
  }

  function saved(session, card, leaveKind) {
    session.card = card;
    session.row = summary(card);
    remember(card);
    if (session.draft === card.draft) {
      drafts.delete(card.id);
      notice.textContent = "草稿已保存";
    }
    session.pending = null;
    const next = session.afterSave;
    session.afterSave = null;
    if (next) next();
    else if (leaveKind) leavePanel(leaveKind);
    else if (session.draft !== card.draft) {
      clearTimeout(session.timer);
      session.timer = setTimeout(saveDraft,5000);
    }
  }

  async function send(id, body, {leave, due} = {}) {
    const session = open;
    if (!session || session.pending || session.owner !== state.currentUser) return;
    clearTimeout(session.timer);
    const action = body?.action || (body ? "start" : "detail");
    const saving = action === "draft" && !leave;
    session.saving = saving;
    session.afterSave = null;
    const ctl = session.pending = new AbortController();
    const live = () => open === session && session.owner === state.currentUser && !ctl.signal.aborted;
    const retry = () => send(id,body,{leave,due});
    if (!saving) busy(({start:"正在准备题目…",submit:"正在核对讲解…",draft:"正在保存草稿…"})[action] || "正在读取练习…");
    const timeout = setTimeout(()=>ctl.abort(),45000);
    try {
      let card, refreshed = false;
      try {
        card = await request(id,body,ctl.signal);
      } catch (error) {
        if (!live() || error.status !== 409 || !body) throw error;
        if (!id) {
          const current = await request(null,null,ctl.signal);
          if (live()) {
            overview = current;
            paintResume();
          }
          throw error;
        }
        card = await request(id,null,ctl.signal);
        refreshed = true;
      }
      if (!live()) return;
      if (!card.id || !card.version || (id && id !== card.id) ||
          !["answering","feedback","scheduled","abandoned"].includes(card.status)) throw new Error();
      if (due && card.status === "scheduled" && card.version === due.version) {
        session.pending = null;
        session.row = summary(card);
        return change("review");
      }
      busy("");
      if (action === "draft" && !refreshed && card.status === "answering") {
        saved(session,card,leave);
        return;
      }
      const dirty = drafts.get(card.id);
      if (refreshed) drafts.delete(card.id);
      show(card, action);
      if (refreshed && open === session) {
        notice.textContent = "练习有更新，已读取最新进度。";
        if (dirty && dirty !== card.draft && card.status === "answering") {
          const restore = button("recover","找回刚才的讲解");
          restore.onclick = () => {
            drafts.set(card.id,dirty);
            show(card);
          };
          notice.append(restore);
        }
      }
    } catch (error) {
      if (open !== session || session.owner !== state.currentUser) return;
      busy("");
      errorState(error,retry);
    } finally {
      clearTimeout(timeout);
      if (session.pending === ctl) session.pending = null;
    }
  }

  function change(action, fields = {}, options) {
    const {id,version} = open.row;
    const signature = JSON.stringify([action,version,fields]);
    if (open.last?.signature !== signature) open.last = {signature, event_id:eventId()};
    return send(id,{action,version,event_id:open.last.event_id, ...fields},options);
  }

  function leavePanel(kind) {
    if (kind === "skip" && open.row) {
      skipped.add(open.row.id);
      paintResume();
    }
    close();
  }

  function leave(kind) {
    if (!open) return;
    if (open.pending && open.saving) {
      open.afterSave = () => leave(kind);
      busy("正在保存草稿…");
      return;
    }
    if (!open.pending && open.card?.status === "answering" && open.draft !== open.card.draft) {
      change("draft",{draft:open.draft},{leave:kind});
    } else {
      const canceled = !!open.pending;
      leavePanel(kind);
      if (canceled) refresh();
    }
  }

  function saveDraft() {
    if (!open || open.pending || open.card?.status !== "answering" || open.draft === open.card.draft) return;
    change("draft",{draft:open.draft});
  }

  function begin(source, quote) {
    const payload = {...source,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
      event_id:eventId()};
    if (quote) payload.quote = quote;
    send(null,payload);
  }

  function onStart() {
    const source = located();
    if (!source || !ready() || open) return;
    const quote = selected;
    openPanel(start);
    if (Array.from(quote).length > 6000) {
      page.append(node("h2","question","选句过长"),node("p","sub","请返回，选取 6000 字以内的一段再练习。"));
      return;
    }
    if (quote && !uniqueQuote(state.proof.current.info.text,quote)) {
      page.append(node("h2","question","选句无法唯一定位"),node("p","sub","可以用整段练习，或返回重新选择。"));
      const whole = button("whole","用整段练习","main");
      whole.onclick = () => {page.replaceChildren();footer.replaceChildren();begin(source);};
      footer.append(whole);
      return;
    }
    begin(source,quote);
  }

  function onResume() {
    const row = available();
    if (!row || !ready() || open) return;
    openPanel(resume,row);
    send(row.id,null,{due:row.status === "scheduled" ? row : null});
  }

  const actions = {
    finish: () => close(),
    skip: () => leave("skip"),
    reload: () => send(open.row.id,null),
    abandon: () => {
      open.confirming = true;
      clearTimeout(open.timer);
      confirmAbandon(panel, !open.card);
    },
    confirm: () => change("abandon"),
    cancel: () => {
      open.confirming = false;
      if (open.card) show(open.card);
      else stale(open.row);
    },
    locate: () => {
      const mark = page.querySelector("mark");
      mark.tabIndex = -1;
      mark.focus({preventScroll:true});
      mark.scrollIntoView({block:"center"});
    },
    submit: () => {
      if (open.draft.trim()) change("submit",{answer:open.draft});
    },
    rate: () => {
      if (open.rating) change("rate",{rating:open.rating});
    }
  };

  box.onclick = event => {
    const control = event.target.closest("button");
    if (!open || !control || control.disabled) return;
    const key = control.dataset.practice;
    if (key === "back") return leave("back");
    if (open.pending && open.saving && !open.afterSave) {
      open.afterSave = () => control.click();
      busy("正在保存草稿…");
      return;
    }
    if (open.pending) return;
    if (control.closest("fieldset")) {
      open.rating = key;
      for (const item of page.querySelectorAll("[aria-pressed]")) item.setAttribute("aria-pressed",item === control);
      footer.querySelector("[data-practice=rate]").disabled = false;
    } else if (Object.hasOwn(actions,key)) actions[key]();
    else if (["retry","dispute","hint","reveal"].includes(key)) change(key);
  };
  box.oninput = event => {
    if (event.target.dataset.practice !== "answer") return;
    open.draft = event.target.value;
    drafts.set(open.card.id,open.draft);
    notice.replaceChildren();
    clearTimeout(open.timer);
    open.timer = setTimeout(saveDraft,5000);
  };
  box.onkeydown = event => {
    event.stopPropagation();
    if (event.key === "Escape" && !event.isComposing) {
      event.preventDefault();
      if (open.confirming && !open.pending) actions.cancel();
      else leave("back");
    }
  };
  box.oncancel = event => {event.preventDefault();leave("back");};
  start.onmousedown = event => event.preventDefault();
  start.onclick = onStart;
  resume.onclick = onResume;
  function attachTurn(row) {
    const proof = turnProofs.get(row), tools = row.querySelector(".turn-tools");
    if (!tools || !proof?.turn) return;
    const choices = proof.sources.filter(item => item.links.length && sourceFor(proof,item));
    const existing = tools.querySelector("[data-practice=turn]");
    if (existing) {
      existing.hidden = !ready() || !choices.length;
      return;
    }
    if (!ready() || !choices.length) return;
    const launch = button("turn","练一题");
    launch.onclick = () => {
      if (!ready() || open || turnProofs.get(row) !== proof) return;
      const sources = choices.filter(item=>sourceFor(proof,item));
      if (!sources.length) return;
      openPanel(launch);
      if (sources.length === 1) return begin(sourceFor(proof,sources[0]));
      page.append(node("h2","question","选一处，试着讲一遍"));
      for (const item of sources) {
        const choice = button("source","引文 " + (item.index+1) + " · " + sourceLabel(item.info),"choice");
        choice.onclick = () => {
          const source = sourceFor(proof,item);
          if (!ready() || !source) return close();
          page.replaceChildren();
          begin(source);
        };
        page.append(choice);
      }
      page.querySelector("button").focus();
    };
    (tools.querySelector(".reader-menu") || tools).append(launch);
  }
  document.addEventListener("proof-ready",event=>attachTurn(event.detail));
  function syncEntries() {
    syncEntry();
    thread.querySelectorAll(".assistant-turn").forEach(attachTurn);
    paintResume();
    refresh();
  }
  window.addEventListener("online",syncEntries);
  window.addEventListener("offline",syncEntries);
  function syncEntry() {
    selected = "";
    start.hidden = !ready() || !located();
    start.textContent = "试着讲一遍";
  }
  for (const name of ["proof-change","proof-located","proof-clear"]) document.addEventListener(name,syncEntry);
  function syncSelection() {
    if (start.hidden || open) return;
    const mark = document.querySelector("#evidence-hit"), range = document.getSelection();
    selected = range?.rangeCount && mark?.contains(range.anchorNode) && mark.contains(range.focusNode)
      ? range.toString().trim() : "";
    start.textContent = selected ? "练这句话" : "试着讲一遍";
  }
  document.addEventListener("selectionchange",syncSelection);
  new MutationObserver(syncAccount).observe(currentUserEl,{childList:true});
  document.addEventListener("visibilitychange",()=>{
    if (document.hidden) saveDraft();
    else if (!open) refresh();
  });
  window.addEventListener("pagehide",saveDraft);
  syncAccount();
}
