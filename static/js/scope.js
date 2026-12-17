import { form, input, reconcileDraftBooks, scopeChips, state } from "./state.js";

export function shortBookName(name) {
  const base = String(name || "").replace(/\.(epub|pdf|docx|pptx|txt|md|markdown)$/i, "");
  // 常见命名是「书名_作者_格式」：优先取第一段，读起来才像书名。
  const head = base.split("_")[0].trim();
  const label = head.length >= 2 ? head : base;
  return label.length > 16 ? label.slice(0, 16) + "…" : label;
}

function reconcileMentions(catalog) {
  if (!catalog || state.scopeBooks.every(name=>catalog.has(name))) return;
  state.scopeBooks = state.scopeBooks.filter(name=>catalog.has(name));
  renderScopeChips();
}

export function renderScopeChips() {
  if (!scopeChips) return;
  scopeChips.innerHTML = "";
  if (!state.scopeBooks.length) {
    scopeChips.hidden = true;
    return;
  }
  scopeChips.hidden = false;
  const hint = document.createElement("span");
  hint.className = "scope-hint";
  hint.textContent = "仅这次 · 发出后恢复当前书";
  scopeChips.appendChild(hint);
  state.scopeBooks.forEach((name) => {
    const chip = document.createElement("span");
    chip.className = "scope-chip";
    chip.textContent = shortBookName(name);
    chip.title = name;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "×";
    remove.title = "移除 " + name;
    remove.addEventListener("click", () => {
      if (!scopeChips.contains(remove)) return;
      const focused = document.activeElement === remove;
      state.scopeBooks = state.scopeBooks.filter((n) => n !== name);
      renderScopeChips();
      if (focused && !input.disabled && document.activeElement === document.body) {
        input.focus({preventScroll:true});
      }
    });
    remove.setAttribute("aria-label",remove.title);
    chip.appendChild(remove);
    scopeChips.appendChild(chip);
  });
}

function closeMentionPicker() {
  if (state.mentionPicker) state.mentionPicker.remove();
  state.mentionPicker = null;
  state.mentionButtons = [];
  state.mentionIndex = 0;
}

function mentionCandidates(query) {
  const q = String(query || "").trim().toLowerCase();
  return Array.from(document.querySelectorAll(".book-select[data-name]"))
    .map((btn) => btn.dataset.name)
    .filter((name) => name && name !== state.selectedBook && !state.scopeBooks.includes(name))
    .filter((name) => !q || name.toLowerCase().includes(q));
}

function paintMentionPicker(query, trigger = null) {
  closeMentionPicker();
  const names = mentionCandidates(query);
  state.mentionPicker = document.createElement("div");
  state.mentionPicker.className = "mention-picker";
  if (!names.length) {
    const empty = document.createElement("div");
    empty.className = "mention-empty";
    empty.textContent = query
      ? "未找到匹配的资料"
      : "没有其他可添加的资料";
    state.mentionPicker.appendChild(empty);
  } else {
    names.slice(0, 30).forEach((name, idx) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "mention-item" + (idx === 0 ? " active" : "");
      item.textContent = name.replace(/\.(epub|pdf|docx|pptx|txt|md|markdown)$/i, "");
      item.title = name;
      item.addEventListener("mousedown", (ev) => ev.preventDefault());
      item.addEventListener("click", () => pickMention(name, trigger));
      state.mentionPicker.appendChild(item);
      state.mentionButtons.push(item);
    });
  }
  const rect = input.getBoundingClientRect();
  state.mentionPicker.style.left = rect.left + "px";
  state.mentionPicker.style.width = rect.width + "px";
  state.mentionPicker.style.bottom = window.innerHeight - rect.top + 6 + "px";
  document.body.appendChild(state.mentionPicker);
  state.mentionIndex = 0;
}

function mentionQueryAtCursor() {
  const pos = input.selectionStart != null ? input.selectionStart : input.value.length;
  const before = input.value.slice(0, pos);
  // # 表示"把这本书加进本轮检索范围"。@ 留给以后的角色/人，避免两者语义打架。
  const m = before.match(/#([^\s#]{0,30})$/);
  return m ? m[1] : null;
}

function pickMention(name, trigger) {
  if (trigger) {
    const { text, end } = trigger;
    const start = end - text.length;
    if (input.selectionStart !== end || input.selectionEnd !== end || input.value.slice(start, end) !== text) {
      closeMentionPicker();
      return;
    }
    input.setRangeText("", start, end, "end");
  }
  if (!state.scopeBooks.includes(name)) state.scopeBooks.push(name);
  renderScopeChips();
  closeMentionPicker();
  input.focus();
}

function moveMention(delta) {
  if (!state.mentionButtons.length) return;
  state.mentionIndex = (state.mentionIndex + delta + state.mentionButtons.length) % state.mentionButtons.length;
  state.mentionButtons.forEach((btn, i) => btn.classList.toggle("active", i === state.mentionIndex));
  state.mentionButtons[state.mentionIndex].scrollIntoView({ block: "nearest" });
}

export function bindScopePicker() {
  let catalog;
  document.addEventListener("draft-changed",()=>reconcileMentions(catalog));
  document.addEventListener("account-clearing",()=>{catalog=null; closeMentionPicker();});
  document.addEventListener("view-catalog",({detail})=>{
    if (detail.kind !== "book") return;
    catalog = new Set(detail.items.map(item=>item.name));
    reconcileDraftBooks(catalog);
    reconcileMentions(catalog);
  });
  document.querySelector("#add-book").onclick = () => {
    input.focus({preventScroll:true});
    paintMentionPicker("");
  };
  document.addEventListener("book-changed",closeMentionPicker);
  window.addEventListener("resize",closeMentionPicker);
  input.addEventListener("input", () => {
    if (state.following) return closeMentionPicker();
    const q = mentionQueryAtCursor();
    if (q === null) {
      closeMentionPicker();
      return;
    }
    paintMentionPicker(q, {text: "#" + q, end: input.selectionStart});
  });
  input.addEventListener("keydown", (event) => {
    if (state.mentionPicker && event.key === "Escape") {
      event.preventDefault();
      closeMentionPicker();
      return;
    }
    if (state.mentionPicker && state.mentionButtons.length && !event.isComposing) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        moveMention(1);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        moveMention(-1);
        return;
      }
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        state.mentionButtons[state.mentionIndex].click();
        return;
      }
    }
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    if (state.mentionPicker) {
      closeMentionPicker();
      return;
    }
    if (form.requestSubmit) form.requestSubmit();
    else form.dispatchEvent(new Event("submit", { cancelable: true }));
  });
  document.addEventListener("mousedown", (ev) => {
    if (state.mentionPicker && !state.mentionPicker.contains(ev.target)) closeMentionPicker();
  });
}
