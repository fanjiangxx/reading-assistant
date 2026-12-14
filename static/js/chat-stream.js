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
import { refreshSessionTree } from "./sessions.js";
import { discardFollowDraft, input, runs, state } from "./state.js";

function stopUrl(run) {
  return "/sessions/stop?session_id=" + encodeURIComponent(run.sid) +
    "&rid=" + encodeURIComponent(run.rid);
}

const failures = new Set(["rate_limited", "aborted", "error"]);

function live(run) {
  return run && !run.done && runs.get(run.sid) === run;
}

async function boundedRequest(url, method) {
  const controller = new AbortController();
  let timer;
  try {
    const request = fetch(url, {method, signal: controller.signal})
      .then(async (response) => {
        if (!response.ok) throw new Error();
        return {body: await response.json(), headers: response.headers};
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
  if (run.sid === state.currentSessionId) {
    showToast("未确认停止，草稿已保留。请再次点停止重试。", "err");
  }
}

export async function stopRun(run) {
  if (!live(run) || run.stopping) return;
  if (run.committed) {
    if (run.sid === state.currentSessionId) showToast("回答已保存，正在接收剩余内容");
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
  const {body, headers} = result;
  if (failures.has(body?.status)) {
    settleRun(run, body.status);
  } else if (body?.ok === true && body.status === "finished") {
    // 持久化先于最后一个事件的交付。仍由本轮流收尾。
    run.committed = true;
    run.stopping = run.stopFailed = false;
    run.digest = headers?.get?.("X-Answer-SHA256");
    if (run.disconnected) recoverTail(run);
    else run.tailTimer = setTimeout(() => recoverTail(run), 8000);
  } else if (body?.ok === true && (body.status === "stopped" || body.status === undefined)) {
    settleRun(run, "stopped");
  } else {
    retryStop(run);
  }
}

async function verifiedAnswer(run) {
  if (!run.digest || !window.crypto?.subtle) return null;
  const params = new URLSearchParams({session_id:run.sid, doc_id:run.docId});
  const {body} = await boundedRequest("/sessions/messages?" + params, "GET");
  if (!Array.isArray(body?.messages) || body.ok === false) return null;
  const encoder = new TextEncoder();
  for (let i = body.messages.length - 1; i >= 0; i--) {
    const row = body.messages[i];
    if (!live(run)) return null;
    if (row?.role !== "assistant" || typeof row.content !== "string") continue;
    const hash = await crypto.subtle.digest("SHA-256", encoder.encode(row.content));
    const hex = Array.from(new Uint8Array(hash), x => x.toString(16).padStart(2, "0")).join("");
    if (hex === run.digest) {
      run.evidence=row.meta?.evidence_v1;
      if (Array.isArray(row.hits) && !row.meta?.hits_source) run.hits=row.hits;
      return row.content;
    }
  }
  return null;
}

function recoverTail(run) {
  if (!live(run) || run.recovery) return;
  run.recovery = verifiedAnswer(run).catch(() => null).then((answer) => {
    if (!live(run)) return;
    if (answer !== null) {
      run.answer = answer;
      settleRun(run, "ok");
    } else {
      run.answer += "\n\n（回答未收全，请刷新页面查看已保存的内容）";
      finalizeRun(run, "error");
    }
  });
}

function settleRun(run, status) {
  if (status === "stopped") {
    run.stopped = true;
    run.answer = run.answer.trim() ? run.answer + "\n\n（已停止）" : "";
    finalizeRun(run, "stopped");
  } else if (failures.has(status)) {
    if (status === "rate_limited") {
      run.answer ||= "请求太频繁，请稍后再试。";
    } else if (status === "aborted") {
      run.answer += "\n\n（本轮已中断）";
    } else {
      run.answer += "\n\n（本轮出错，请重试）";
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

function finalizeRun(run, status) {
  if (run.done) return;
  clearTimeout(run.tailTimer);
  run.stopping = run.stopFailed = false;
  run.done = true;
  run.endedAt = Date.now();
  run.phase = status;
  if (status==="done" && run.parent) discardFollowDraft(run.sid,run.parent);
  if (status === "stopped" && !run.answer && !run.parent) {
    run.answer = "（已停止：这一轮还没有生成内容）";
    if (run.sid === state.currentSessionId && !input.value.trim()) {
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
  if (run.sid === state.currentSessionId) {
    paintRun(run, true);
    syncLastAnswer(run);
    syncComposer();
  }
  updateJumpButton();
  refreshSessionTree();
  refreshNotes();
  pruneRuns();
}

export function bindRun(run, url, payload) {
  const es = openStream(url, payload);
  run.es = es;
  const isCurrent = () => run.sid === state.currentSessionId;
  const listen = (name, handler) => {
    es.addEventListener(name, (event) => {
      if (!live(run) || run.es !== es) return;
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
  listen("open", refreshSessionTree);
  listenJson("phase", (meta) => {
    if (meta?.phase) run.phase = meta.phase;
    if (isCurrent()) paintRun(run, true);
    if (!run.listRefreshed) {
      run.listRefreshed = true;
      refreshSessionTree();
    }
  });
  listenJson("think", (piece) => {
    if (typeof piece !== "string") return;
    run.think += piece;
    if (isCurrent()) schedulePaint(run);
  });
  listen("token", (piece) => {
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
  listenJson("step", (step) => {
    if (!step) return;
    const kind = step.type === "tool_call" ? "call" : "result";
    let text = String(step.label || "").trim();
    if (!text) {
      if (kind === "call") {
        const args = step.args || {};
        const name = step.name || "工具";
        if (name === "search_book") text = "检索：" + (args.query || "");
        else if (name === "open_passage") text = "打开原文：" + (args.chunk_id || "");
        else if (name === "save_note") text = "保存笔记：" + (args.title || "");
        else if (name === "list_notes") text = "查看已有笔记";
        else if (name === "quiz_or_feynman") text = "准备要点：" + (args.topic || "");
        else text = name;
      } else {
        text = step.preview || step.name || "完成";
      }
    }
    run.steps.push({ kind, text });
    run.traceDirty = true;
    if (isCurrent()) schedulePaint(run);
  });
  listenJson("rewrite", (meta) => {
    const q = String(meta?.retrieve_query || "").trim();
    if (!q) return;
    const m = String(meta.method || "").trim();
    run.rewriteNote = (m === "rewrite" ? "检索改写： " : "检索问句： ") + q;
    if (isCurrent()) renderSourcesFor(run);
  });
  listenJson("evidence", data=>{run.evidence=data;});
  listen("rejected", status=>{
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
    run.hits = Array.isArray(hits) ? hits : [];
    if (isCurrent()) {
      renderSourcesFor(run);
      if (run.answer) schedulePaint(run);
    }
  });
  listen("notes", () => refreshNotes());
  listenJson("near_miss", (hits) => {
    run.nearMiss = Array.isArray(hits) ? hits : [];
    if (isCurrent()) renderSourcesFor(run);
  });
  listen("aborted", () => settleRun(run, "aborted"));
  listen("done", (status) => settleRun(run, status));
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
    run.answer += "\n\n（连接中断，请重试）";
    finalizeRun(run, "error");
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
