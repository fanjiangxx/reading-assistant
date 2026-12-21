import { finishedRound, observeTurn, progressLabel, receivedRound } from "./rounds.js";
import { showAuthGate } from "./auth.js";
import { openStream, stopOnUnload } from "./account-stream.js";
import {
  paintRun,
  pruneRuns,
  renderSourcesFor,
  schedulePaint,
  syncComposer,
  syncLastAnswer,
  updateJumpButton
} from "./chat-render.js";
import { showToast } from "./library.js";
import { refreshNotes } from "./notes.js";
import { receiptFailure, reconcileRun, refreshSessionTree } from "./sessions.js";
import { discardFollowDraft, input, returnQuestion, runs, state } from "./state.js";

function stopUrl(run) {
  return "/sessions/stop?session_id=" + encodeURIComponent(run.sid) +
    "&rid=" + encodeURIComponent(run.rid);
}

const failures = new Set(["rate_limited", "aborted", "error"]);

function visible(run) {
  return run.sid===state.currentSessionId && run.docId===state.selectedBook;
}

function live(run) {
  return run && !run.done && !run.closing && runs.get(run.sid) === run;
}

async function boundedRequest(url, method) {
  const controller = new AbortController();
  let timer;
  try {
    const request = fetch(url, {method, cache:"no-store", signal: controller.signal})
      .then(async (response) => {
        return {ok:response.ok,body: await response.json(), headers: response.headers};
      });
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => {
        controller.abort();
        reject(new Error());
      }, 4000);
    });
    return await Promise.race([request, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

function retryStop(run) {
  run.stopping = false;
  run.stopFailed = true;
  if (visible(run)) {
    showToast("未确认停止，草稿已保留。请再次点停止重试。", "err");
  }
}

export async function stopRun(run) {
  if (!live(run) || run.stopping || run.recovery) return;
  if (run.committed) {
    if (visible(run)) showToast("回答已保存，正在接收剩余内容");
    return;
  }
  run.stopping = true;
  let result;
  try {
    result = await boundedRequest(stopUrl(run), "POST");
  } catch (_) {
    if (live(run)) retryStop(run);
    return;
  }
  if (!live(run)) return;
  const {body, headers, ok} = result;
  if (body?.session_id!=null && body.session_id!==run.sid || body?.rid!=null && body.rid!==run.rid)
    return retryStop(run);
  const issue=receiptFailure(body);
  if (issue) return failStorage(run,issue);
  if (!ok) return retryStop(run);
  const accepted=body && (body.ok===true || body.ok===undefined);
  if (failures.has(body?.status)) {
    settleRun(run, body.status);
  } else if (accepted && body.status === "finished") {
    // 持久化先于最后一个事件的交付。仍由本轮流收尾。
    run.committed = true;
    run.stopping = run.stopFailed = false;
    run.stopId = headers?.get?.("X-Question-Id");
    run.digest = headers?.get?.("X-Answer-SHA256");
    if (run.disconnected) recoverTail(run);
    else run.tailTimer = setTimeout(() => recoverTail(run), 8000);
  } else if (accepted && (body.status==="stopped" || body.ok===true && body.status===undefined)) {
    settleRun(run, "stopped");
  } else {
    retryStop(run);
  }
}

async function verifiedAnswer(run) {
  if (!window.crypto?.subtle || run.invalidRound) return null;
  if (run.committed && (!run.stopId || !run.digest)) return null;
  const params = new URLSearchParams({session_id:run.sid, doc_id:run.docId});
  const {body,ok} = await boundedRequest("/sessions/messages?" + params, "GET");
  if (!ok || !Array.isArray(body?.messages) || "ok" in body && body.ok!==true ||
      body.session_id!=null && body.session_id!==run.sid ||
      body.doc_id!=null && body.doc_id!==run.docId) return null;
  if (!body.messages.every(m=>["user","assistant"].includes(m?.role) && typeof m.content==="string"))
    return null;
  return finishedRound(run,body.messages);
}

function recoverTail(run) {
  if (!live(run) || run.recovery) return;
  run.recovery = verifiedAnswer(run).catch(() => null).then((answer) => {
    if (!live(run)) return;
    if (answer !== null) {
      run.answer=answer.message.content;
      run.round=answer.round;
      run.evidence=answer.graph;
      run.hits=answer.message.meta?.hits_source!=="citations" && Array.isArray(answer.message.hits)
        ? answer.message.hits : [];
      if (visible(run)) renderSourcesFor(run);
      settleRun(run, "ok");
    } else {
      run.answer += "\n\n（回答未收全，请刷新页面查看已保存的内容）";
      failStorage(run,"unconfirmed");
    }
  });
}

function settleRun(run, status) {
  run.outcome=status;
  if (status === "stopped") {
    run.stopped = true;
    run.answer = run.answer.trim() ? run.answer + "\n\n（已停止）" : "";
    finalizeRun(run, "stopped");
  } else if (failures.has(status)) {
    if (status === "rate_limited") {
      run.answer ||= "请求太频繁，请稍后再试。";
    }
    finalizeRun(run, "error");
  } else if (status === "ok" || status === "refused") {
    finalizeRun(run, "done");
  } else if (run.committed) {
    recoverTail(run);
  } else if (!run.stopping && !run.stopFailed) {
    retryStop(run);
  }
}

async function complete(run,status) {
  if (!["ok","refused"].includes(status) ||
      !("turn" in run || "receipt" in run || run.stopId)) return settleRun(run,status);
  run.closing=true;
  const round=await receivedRound(run).catch(()=>null);
  if (runs.get(run.sid)!==run || run.done) return;
  run.closing=false;
  if (!round) {
    run.invalidRound=true;
    return failStorage(run,"unconfirmed");
  }
  run.round=round;
  run.hits=run.pendingHits || run.hits;
  if (visible(run)) renderSourcesFor(run);
  settleRun(run,status);
}

function failStorage(run,issue) {
  run.sessionIssue=issue;
  run.outcome="error";
  // A retry could repeat a tool write even when the chat transcript is unavailable.
  if (!run.noteWriteReported) returnQuestion(run);
  finalizeRun(run,"error");
}

function finalizeRun(run, status) {
  if (run.done) return;
  if (run.pendingNoteNotice) {
    const saved = run.noteStatus === "saved" ? "笔记已保存，" : "";
    run.answer += "\n\n" + saved + "请先查看笔记列表，避免重复保存。";
  }
  clearTimeout(run.tailTimer);
  run.stopping = run.stopFailed = false;
  run.done = true;
  run.endedAt = Date.now();
  run.phase = status;
  run.think = "";
  run.steps = [];
  if (status!=="done" || run.sessionIssue || run.invalidRound) run.progress=[];
  if (!run.progressTouched) run.progressOpen=false;
  if (run.sessionIssue || status!=="done" && ("turn" in run || "receipt" in run)) {
    run.evidence=null;
    run.hits=[];
    if (visible(run)) renderSourcesFor(run);
  }
  if (status==="done" && run.parent) discardFollowDraft(run.sid,run.parent);
  if (status === "stopped" && !run.answer && !run.parent) {
    run.answer = "（已停止：这一轮还没有生成内容）";
    if (run.draft) returnQuestion(run);
    else if (visible(run) && !input.value.trim()) {
      input.value = run.question || "";
      showToast("已停止，问题已放回输入框，可以直接重发");
    }
  }
  if (run.es) {
    run.es.close();
    run.es = null;
  }
  if (run.raf) {
    cancelAnimationFrame(run.raf);
    run.raf = 0;
  }
  if (visible(run)) {
    paintRun(run, true);
    syncLastAnswer(run);
    syncComposer();
  }
  updateJumpButton();
  if (run.sessionIssue) reconcileRun(run,run.sessionIssue);
  else if (run.docId===state.selectedBook) refreshSessionTree({detail:false,soft:!visible(run)});
  refreshNotes();
  pruneRuns();
}

const reviewMessages=new Map([
  ["discontinuous","请分段选择。"],
  ["ambiguous","请重选一段不重复的文字。"],
  ["stale","原文有变，请重问。"]
]);

export function bindRun(run, url, payload, pending) {
  if (payload) run.reviewPicks=payload.selections;
  const es = openStream(url, payload, run.passageVersion, run.thinking);
  run.es = es;
  const isCurrent = () => visible(run);
  const listen = (name, handler) => {
    es.addEventListener(name, (event) => {
      if (!live(run) || run.es !== es) return;
      if (pending) {
        const message=name==="rejected" && reviewMessages.get(event.data?.conflict);
        const review=pending;
        pending=null;
        if (message) {
          es.close();
          review.rejected(message);
          return;
        }
        review.begin();
      }
      handler(event.data);
    });
  };
  const listenJson = (name, handler) => {
    listen(name, (data) => {
      let value = null;
      try {
        value = JSON.parse(data);
      } catch (_) {}
      handler(value);
    });
  };
  listen("open",()=>{if (isCurrent()) refreshSessionTree({soft:true});});
  listenJson("turn",data=>observeTurn(run,"turn",data));
  listenJson("receipt",data=>observeTurn(run,"receipt",data));
  listenJson("session_error",body=>{
    const issue=receiptFailure(body);
    if (issue && body.rid===run.rid && body.session_id===run.sid) {
      if ("question_id" in body) observeTurn(run,"issueTurn",body);
      failStorage(run,issue);
    }
  });
  listenJson("phase", (meta) => {
    if (meta?.phase) run.phase = meta.phase;
    if (isCurrent()) paintRun(run, true);
    if (!run.listRefreshed) {
      run.listRefreshed = true;
      if (isCurrent()) refreshSessionTree({soft:true});
    }
  });
  listenJson("reasoning_delta",piece=>{
    if (run.thinking!==true || !piece || typeof piece!=="string" || run.invalidRound || run.receipt) return;
    const remaining=24000-(run.thoughtLength || 0);
    if (remaining<=0) return;
    const items=run.progress ??= [];
    const text=piece.slice(0,remaining);
    run.thoughtLength=(run.thoughtLength || 0)+text.length;
    if (items.at(-1)?.kind==="reason") items.at(-1).text+=text;
    else items.push({kind:"reason",text});
    if (text.length<piece.length || remaining===text.length) items.push({kind:"notice",text:"思考内容已截短"});
    if (isCurrent()) schedulePaint(run);
  });
  listenJson("think",piece=>{
    if (!run.turn && typeof piece==="string") run.think+=piece;
  });
  listen("token", (piece) => {
    run.pendingNoteNotice = false;
    run.answer += piece;
    if (isCurrent()) {
      schedulePaint(run);
      syncLastAnswer(run);
    }
  });
  listen("replace", (piece) => {
    run.answer = piece;
    if (isCurrent()) {
      if (run.ui) run.ui.painted = false;
      paintRun(run, true);
      syncLastAnswer(run);
    }
  });
  listenJson("cite_warning", (warning) => {
    run.citeWarning = warning || { count: 0, cites: [] };
    if (isCurrent()) paintRun(run, true);
  });
  listenJson("rate_limited", (meta) => {
    const info = meta || {};
    const sec = Number(info.retry_after || 0) || Number(info.window || 60);
    run.answer =
      "请求太频繁：每分钟最多 " +
      (info.limit || "?") +
      " 次，请约 " +
      sec +
      " 秒后再试。";
    if (isCurrent()) showToast("请求太频繁，请稍后再试", "err");
    settleRun(run, "rate_limited");
  });
  listenJson("step",step=>{
    if (!step || run.invalidRound || run.receipt || run.steps.length>=24) return;
    const kind=step.type==="tool_call" ? "call" : "result";
    const lookup=step.name==="search_book" || step.name==="open_passage";
    const fallback=kind==="result" ? step.preview : lookup ? "请求查阅原文" : "";
    const text=step.label || fallback;
    run.steps.push({kind,text:typeof text==="string" ? text : ""});
    if (run.research && (step.type==="tool_call" || step.type==="tool_result")) {
      const label=progressLabel(step);
      if (!label) return;
      const items=run.progress ??= [];
      const last=items.at(-1);
      if (last?.kind==="tool" && last.text===label) last.count++;
      else items.push({kind:"tool",text:label,count:1});
      if (isCurrent()) schedulePaint(run);
    }
  });
  listenJson("rewrite", (meta) => {
    const q = String(meta?.retrieve_query || "").trim();
    if (!q) return;
    const m = String(meta.method || "").trim();
    run.rewriteNote = (m === "rewrite" ? "检索改写： " : "检索问句： ") + q;
    if (isCurrent()) renderSourcesFor(run);
  });
  listenJson("evidence",data=>{
    if (run.evidence || !data) run.invalidRound=true;
    run.evidence=data;
  });
  listen("rejected", response=>{
    if (run.passageVersion) {
      run.answer=response.status===403
        ? "暂时无法访问这本书，请核对阅读权限。"
        : "所选原文已失效，请重新选取或移除后再发送。";
      returnQuestion(run,response.status);
      settleRun(run,"error");
      return;
    }
    const issue=receiptFailure(response?.session);
    if (issue) return failStorage(run,issue);
    const status=response?.status ?? response;
    const messages={
      404:"没有找到原回答，请重新打开会话。",
      409:"依据已变化，请重新打开原回答并选择材料。",
      422:"材料无法核对，请重新选取完整段落。",
      429:"追问次数较多，请稍后重新尝试。"
    };
    run.answer=messages[status] || "追问未能发送，请重新打开原回答重试。";
    finalizeRun(run,"error");
  });
  listenJson("sources", (hits) => {
    const pool=Array.isArray(hits)?hits:[];
    if ("turn" in run) {
      run.pendingHits=pool;
      return;
    }
    run.hits=pool;
    if (isCurrent()) {
      renderSourcesFor(run);
      if (run.answer) schedulePaint(run);
    }
  });
  listenJson("note_result", result => {
    if (run.noteStatus || !["unconfirmed", "incomplete", "failed", "invalid", "saved"].includes(result?.status)) return;
    run.noteStatus = result.status;
    run.pendingNoteNotice = ["unconfirmed", "incomplete", "saved"].includes(result.status);
    if (run.pendingNoteNotice) run.noteWriteReported = true;
  });
  listen("notes", () => {
    run.noteWriteReported = true;
    refreshNotes();
  });
  listenJson("near_miss", (hits) => {
    run.nearMiss = Array.isArray(hits) ? hits : [];
    if (isCurrent()) renderSourcesFor(run);
  });
  listen("aborted", () => settleRun(run, "aborted"));
  listen("done", (status) => complete(run, status));
  listen("error", (status) => {
    if (failures.has(status)) {
      settleRun(run, status);
      return;
    }
    run.disconnected = true;
    es.close();
    if (run.committed) {
      recoverTail(run);
      return;
    }
    if (run.stopping || run.stopFailed) return;
    // The server persists before receipt. A lost final event still needs history confirmation.
    if (run.turn && run.receipt?.answer_version && !run.invalidRound) {
      recoverTail(run);
      return;
    }
    run.answer += run.noteStatus === "saved"
      ? "\n\n（连接中断，回答记录尚未确认）"
      : "\n\n（连接中断，保存未确认）";
    failStorage(run,"unconfirmed");
    fetch("/auth/me")
      .then((res) => {
        if (res.status === 401 && runs.get(run.sid) === run && isCurrent()) {
          showAuthGate("登录已过期，请重新登录。");
        }
      })
      .catch(() => {});
  });
}

export function bindRunUnload() {
  window.addEventListener("beforeunload", () => {
    runs.forEach((run) => {
      if (!run.done) {
        stopOnUnload(stopUrl(run));
      }
    });
  });
}
