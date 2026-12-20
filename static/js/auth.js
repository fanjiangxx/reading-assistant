import { refreshLibrary } from "./library.js";
import { closeNoteSheet, refreshNotes } from "./notes.js";
import { closePageSheet } from "./page-preview.js";
import {
  authError,
  authForm,
  authGate,
  authPass,
  authSubmit,
  authUser,
  clearAccountState,
  currentUserEl,
  logoutBtn,
  state
} from "./state.js";

const accountHeader = "X-FinRAG-Account";
let locked = false;
let lifetime = new AbortController();

function confirmedAccount() {
  if (locked || !state.currentUser?.username) throw new Error("请重新进入研读台。");
  return encodeURIComponent(state.currentUser.username);
}

function leaveAccount() {
  lifetime.abort();
  lifetime = new AbortController();
  clearAccountState();
  closePageSheet();
  closeNoteSheet();
  document.querySelector("#settings")?.close();
  document.querySelector("#book-search").value = "";
  for (const overlay of document.querySelectorAll(".drawer.open,.drawer-backdrop.open,.confirm-backdrop.open")) {
    overlay.classList.remove("open");
    overlay.setAttribute("aria-hidden","true");
  }
}

export function accountChanged() {
  if (locked) return;
  locked = true;
  leaveAccount();
  authForm.querySelector(".auth-sub").textContent = "登录账号已更换，本页已停止。请重新进入研读台。";
  for (const el of authForm.querySelectorAll(".auth-field")) el.hidden=true;
  authUser.disabled = authPass.disabled = true;
  authError.textContent = "";
  authSubmit.disabled = false;
  authSubmit.textContent = "重新进入";
  authGate.classList.add("open");
  authGate.setAttribute("aria-hidden","false");
  if (!authGate.inert) authSubmit.focus({preventScroll:true});
}

function checkIdentity(status,changed) {
  if (status===409 && changed==="1") {
    accountChanged();
    throw new Error("登录账号已更换。");
  }
  if (status===401) {
    leaveAccount();
    showAuthGate("登录已过期，请重新登录。");
    throw new Error("请重新登录。");
  }
}

export function bindUploadAccount(xhr) {
  xhr.setRequestHeader(accountHeader,confirmedAccount());
  const signal=lifetime.signal;
  const cancel=()=>xhr.abort();
  signal.addEventListener("abort",cancel,{once:true});
  xhr.addEventListener("loadend",()=>signal.removeEventListener("abort",cancel));
  return ()=>checkIdentity(xhr.status,xhr.getResponseHeader("X-FinRAG-Account-Changed"));
}

function withAccount(nativeFetch) {
  return async (resource,init={})=>{
    const request = resource instanceof Request ? resource : null;
    const url = new URL(request?.url || resource,location.href);
    if (url.origin!==location.origin) return nativeFetch(resource,init);
    if (locked) throw new Error("请重新进入研读台。");
    if (url.pathname==="/auth/login") return nativeFetch(resource,init);
    const headers = new Headers(init.headers ?? request?.headers);
    headers.set(accountHeader,confirmedAccount());
    const account = lifetime.signal;
    const caller = init.signal ?? request?.signal;
    const signal = caller ? AbortSignal.any([account,caller]) : account;
    const response = await nativeFetch(resource,{...init,headers,signal,mode:"same-origin",redirect:"error"});
    account.throwIfAborted();
    checkIdentity(response.status,response.headers.get("X-FinRAG-Account-Changed"));
    return response;
  };
}

export function showAuthGate(message) {
  if (!authGate || locked) return;
  authGate.classList.add("open");
  authGate.setAttribute("aria-hidden", "false");
  if (message) authError.textContent = message;
  if (!authGate.inert && !authGate.contains?.(document.activeElement)) {
    authUser?.focus({preventScroll:true});
  }
}

function hideAuthGate() {
  if (!authGate) return;
  authGate.classList.remove("open");
  authGate.setAttribute("aria-hidden", "true");
  authError.textContent = "";
}

function setAuthError(message) {
  if (authError) authError.textContent = message || "";
}

async function checkAuth(initialFetch) {
  try {
    const res = await initialFetch("/auth/me",{cache:"no-store",redirect:"error"});
    if (!res.ok) throw new Error("未登录");
    const data = await res.json();
    state.currentUser = data.user || null;
    if (currentUserEl) {
      currentUserEl.textContent = state.currentUser ? state.currentUser.username : "";
    }
    hideAuthGate();
    await refreshLibrary();
    await refreshNotes();
  } catch (_) {
    state.currentUser = null;
    if (currentUserEl) currentUserEl.textContent = "";
    let changed=false;
    try {
      changed=sessionStorage.getItem("zhiye:relogin")==="1";
      sessionStorage.removeItem("zhiye:relogin");
    } catch {}
    showAuthGate();
    if (changed && authForm) {
      authForm.querySelector(".auth-sub").textContent="登录信息已更新，请使用新登录名和密码。";
    }
  }
}

export function bindAuth() {
  if (authForm) {
    authForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (locked) {
        location.reload();
        return;
      }
      const username = (authUser.value || "").trim();
      const password = authPass.value || "";
      if (!username || !password) {
        setAuthError("请输入用户名和密码。");
        return;
      }
      authSubmit.disabled = true;
      setAuthError("正在登录…");
      try {
        const res = await fetch("/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username, password }),
        });
        let data = {};
        try {
          data = await res.json();
        } catch (_) {}
        if (!res.ok) {
          throw new Error(data.detail || data.error || "登录失败");
        }
        state.currentUser = data.user || null;
        if (currentUserEl) {
          currentUserEl.textContent = state.currentUser ? state.currentUser.username : "";
        }
        authPass.value = "";
        hideAuthGate();
        await refreshLibrary();
        await refreshNotes();
      } catch (err) {
        setAuthError(err.message || "登录失败，请重试。");
        authPass.select();
      } finally {
        authSubmit.disabled = false;
      }
    });
  }
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async () => {
      try {
        await fetch("/auth/logout", { method: "POST" });
      } catch {
        if (locked || !state.currentUser) return;
      }
      location.reload();
    });
  }
  const nativeFetch = window.fetch.bind(window);
  window.fetch = withAccount(nativeFetch);
  checkAuth(nativeFetch);
}
