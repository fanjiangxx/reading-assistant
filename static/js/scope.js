import { form, input, reconcileDraftBooks, scopeChips, state } from "./state.js";

export function shortBookName(name) {
  const base = String(name || "").replace(/\.(epub|pdf|docx|pptx|txt|md|markdown)$/i, "");
  // 常见命名是「书名_作者_格式」：优先取第一段，读起来才像书名。
  const head = base.split("_")[0].trim();
  const label = head.length >= 2 ? head : base;
  return label.length > 16 ? label.slice(0, 16) + "…" : label;
}

const token = name => "#《" + name + "》";
const historyBooks = new Set();
let catalog;
let composing = false;
let choosing = false;
let pendingEdit;
let marks;
let check;

function ranges() {
  if (state.following) return [];
  const spans = [];
  for (const name of state.scopeBooks) {
    const text = token(name);
    const anchor=state.bookOffsets.get(name);
    const start=Number.isInteger(anchor) && input.value.startsWith(text,anchor) ? anchor : input.value.indexOf(text);
    if (start >= 0) spans.push({name, start, end:start+text.length});
  }
  return spans.sort((a,b)=>a.start-b.start);
}

// Keep the editable text, wrapping and selection in the browser's native textarea.
function alignMarks() {
  if (!marks || marks.hidden) return;
  const style = getComputedStyle(input);
  for (const key of ["fontFamily","fontSize","fontWeight","lineHeight","letterSpacing","tabSize","wordSpacing"]) {
    marks.style[key] = style[key];
  }
  marks.style.width = input.clientWidth+"px";
  marks.style.height = input.clientHeight+"px";
  marks.scrollTop = input.scrollTop;
}

function paintMarks() {
  if (!marks) return;
  marks.replaceChildren();
  const spans = ranges();
  marks.hidden = !spans.length;
  if (!spans.length) return;
  let offset = 0;
  for (const {start,end} of spans) {
    const mark = document.createElement("mark");
    mark.textContent = input.value.slice(start,end);
    marks.append(input.value.slice(offset,start),mark);
    offset = end;
  }
  marks.append(input.value.slice(offset)+"\u200b");
  alignMarks();
}

function replace(start,end,text) {
  input.focus({preventScroll:true});
  input.setSelectionRange(start,end);
  // Keep the replacement in the same undo stack as ordinary typing when available.
  if (!document.execCommand?.(text ? "insertText" : "delete",false,text)) {
    input.setRangeText(text,start,end,"end");
  }
}

function removeBook(name) {
  const span = ranges().find(item=>item.name===name);
  if (span) replace(span.start,span.end,"");
  state.scopeBooks = state.scopeBooks.filter(n=>n!==name);
  renderScopeChips();
}

export function renderScopeChips() {
  if (check) check.hidden = true;
  paintMarks();
  if (!scopeChips) return;
  scopeChips.innerHTML = "";
  scopeChips.hidden = !!state.following || !state.scopeBooks.length;
  if (scopeChips.hidden) return;
  for (const name of state.scopeBooks) {
    historyBooks.add(name);
    const chip = document.createElement("span");
    chip.className = "scope-chip";
    chip.title = name;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "移除《"+name+"》";
    remove.addEventListener("click", () => {
      if (!scopeChips.contains(remove)) return;
      const focused = document.activeElement === remove;
      removeBook(name);
      if (focused && !input.disabled && document.activeElement===document.body) input.focus({preventScroll:true});
    });
    chip.appendChild(remove);
    scopeChips.appendChild(chip);
  }
}

function reconcileMentions(history=false) {
  if (state.following) return;
  const before = state.scopeBooks;
  state.scopeBooks = [...(history ? historyBooks : before)].filter(name =>
    name!==state.selectedBook && (!catalog || catalog.has(name)) && input.value.includes(token(name)));
  if (state.scopeBooks.length!==before.length || before.some((n,i)=>n!==state.scopeBooks[i])) renderScopeChips();
  else paintMarks();
}

function atomicEdit(event) {
  if (state.following || event.isComposing || composing) return;
  const replacing=[];
  let start=input.selectionStart, end=input.selectionEnd;
  const back=event.inputType==="deleteContentBackward";
  const forward=event.inputType==="deleteContentForward";
  for (const span of ranges()) {
    if ((start<span.end && end>span.start) ||
        (start===end && ((back && start===span.end) || (forward && start===span.start)))) {
      replacing.push(span.name);
      start=Math.min(start,span.start);
      end=Math.max(end,span.end);
    }
  }
  if (start!==input.selectionStart || end!==input.selectionEnd) input.setSelectionRange(start,end);
  pendingEdit={replacing,end,length:input.value.length,spans:ranges()};
}

function closeMentionPicker() {
  state.mentionPicker?.remove();
  state.mentionPicker = null;
  state.mentionButtons = [];
  state.mentionIndex = 0;
  input.removeAttribute?.("aria-activedescendant");
  input.removeAttribute?.("aria-controls");
}

function mentionCandidates(query) {
  const q = String(query || "").trim().toLowerCase();
  return Array.from(document.querySelectorAll(".book-select[data-name]"))
    .map(btn=>btn.dataset.name)
    .filter(name=>name && name!==state.selectedBook && !state.scopeBooks.includes(name))
    .filter(name=>!q || name.toLowerCase().includes(q));
}

function paintMentionPicker(query, trigger = null) {
  closeMentionPicker();
  const names = mentionCandidates(query);
  const picker = state.mentionPicker = document.createElement("div");
  picker.className = "mention-picker";
  picker.id = "book-options";
  picker.setAttribute("role","listbox");
  picker.setAttribute("aria-label","添加资料");
  input.setAttribute("aria-controls",picker.id);
  if (!names.length) {
    const empty = document.createElement("div");
    empty.className = "mention-empty";
    empty.textContent = query ? "未找到匹配的资料" : "没有其他可添加的资料";
    picker.appendChild(empty);
  }
  names.slice(0,30).forEach((name,idx) => {
    const item = document.createElement("button");
    item.type = "button";
    item.tabIndex = -1;
    item.id = "book-option-"+idx;
    item.className = "mention-item";
    item.setAttribute("role","option");
    item.textContent = item.title = name;
    item.addEventListener("mousedown",event=>event.preventDefault());
    item.addEventListener("click",()=>{
      if (state.mentionPicker===picker) pickMention(name,trigger);
    });
    picker.appendChild(item);
    state.mentionButtons.push(item);
  });
  const rect = input.getBoundingClientRect();
  picker.style.left = rect.left+"px";
  picker.style.width = rect.width+"px";
  picker.style.bottom = window.innerHeight-rect.top+6+"px";
  picker.style.maxHeight = "min(240px,35dvh,"+Math.max(48,rect.top-14)+"px)";
  document.body.appendChild(picker);
  moveMention(0);
}

function mentionQueryAtCursor() {
  const pos = input.selectionStart;
  if (pos!==input.selectionEnd || ranges().some(span=>pos>span.start && pos<=span.end)) return null;
  const before = input.value.slice(0,pos);
  const m = before.match(/#([^\s#]{0,30})$/);
  return m && !m[1].includes("》") ? m[1] : null;
}

function pickMention(name, trigger) {
  const end = input.selectionEnd;
  let start=end;
  if (trigger) {
    start=end-trigger.text.length;
    if (input.selectionStart!==trigger.end || end!==trigger.end || input.value.slice(start,end)!==trigger.text) {
      closeMentionPicker();
      return;
    }
  }
  closeMentionPicker();
  if (state.following || state.scopeBooks.includes(name) || name===state.selectedBook) return;
  const inside = ranges().find(span=>start>span.start && start<span.end);
  if (inside) return;
  choosing=true;
  try {
    replace(start,end,token(name));
    if (input.value.slice(start,start+token(name).length)===token(name)) {
      state.scopeBooks.push(name);
      state.bookOffsets.set(name,start);
    }
  } finally { choosing=false; pendingEdit=null; }
  renderScopeChips();
}

function moveMention(delta) {
  const buttons=state.mentionButtons;
  if (!buttons.length) return;
  state.mentionIndex = (state.mentionIndex+delta+buttons.length)%buttons.length;
  buttons.forEach((btn,i)=>{
    btn.classList.toggle("active",i===state.mentionIndex);
    btn.setAttribute("aria-selected",String(i===state.mentionIndex));
  });
  const active=buttons[state.mentionIndex];
  input.setAttribute("aria-activedescendant",active.id);
  active.scrollIntoView({block:"nearest"});
}

function update(event) {
  if (choosing || composing || event.isComposing || state.following) return;
  const history=/^history/.test(event.inputType);
  check.hidden=true;
  if (pendingEdit && !history) {
    const {replacing,end,length,spans}=pendingEdit;
    for (const span of spans) {
      if (replacing.includes(span.name)) state.bookOffsets.delete(span.name);
      else if (end<=span.start) state.bookOffsets.set(span.name,span.start+input.value.length-length);
    }
    if (replacing.length) {
      state.scopeBooks=state.scopeBooks.filter(name=>!replacing.includes(name));
      renderScopeChips();
    }
  }
  pendingEdit=null;
  reconcileMentions(history);
  const q = history || event.inputType==="insertFromPaste" ? null : mentionQueryAtCursor();
  if (q===null) closeMentionPicker();
  else paintMentionPicker(q,{text:"#"+q,end:input.selectionStart});
}

function navigate(event) {
  if (event.isComposing || composing || event.keyCode===229) return;
  if (state.mentionPicker) {
    if (event.key==="Escape") {
      event.preventDefault();
      closeMentionPicker();
      return;
    }
    if (["ArrowDown","ArrowUp"].includes(event.key)) {
      event.preventDefault();
      moveMention(event.key==="ArrowDown" ? 1 : -1);
      return;
    }
    if (event.key==="Tab" || event.key.startsWith("Arrow")) closeMentionPicker();
  }
  if (event.key==="Enter" && !event.shiftKey) {
    event.preventDefault();
    if (state.mentionPicker) {
      const item=state.mentionButtons[state.mentionIndex];
      if (item) item.click();
      else closeMentionPicker();
    } else if (input.value.trim()) form.requestSubmit();
  }
}

// Ask for clarification only for an explicit number of documents, never expand scope implicitly.
function requestedCount(question) {
  const counts={两:2,二:2,三:3,四:4,五:5,六:6,七:7,八:8,九:9,十:10};
  const match=question.match(/(?<![\d第])([两二三四五六七八九十]|[2-9]|10)\s*(?:份|本|篇|个|册)\s*(?:资料|文件|文档|书籍?|文章|论文|材料|报告|著作)/);
  return match ? counts[match[1]] || Number(match[1]) : 0;
}

export function bindScopePicker() {
  marks=document.getElementById("book-marks");
  check=document.getElementById("scope-check");
  const add=document.getElementById("add-book");
  const choose=document.getElementById("choose-more");
  const single=document.getElementById("use-current");
  let confirmed=false;
  state.prepareScope=problem=>{
    if (composing || state.mentionPicker) {
      input.focus({preventScroll:true});
      return false;
    }
    reconcileMentions();
    const text=state.scopeBooks.reduce((value,name)=>value.replace(token(name),""),problem).trim();
    if (!text) {
      input.focus();
      return false;
    }
    const count=1+state.scopeBooks.length;
    if (!confirmed && requestedCount(text)>count) {
      check.querySelector("span").textContent=count===1 ? "只选了《"+shortBookName(state.selectedBook)+"》" : "已选 "+count+" 份资料";
      single.textContent=count===1 ? "仅问本书" : "使用已选资料";
      check.hidden=false;
      choose.focus({preventScroll:true});
      return false;
    }
    check.hidden=true;
    return true;
  };
  single.onclick=()=>{
    confirmed=true;
    try { form.requestSubmit(); } finally { confirmed=false; }
  };
  choose.onclick=add.onclick=()=>{
    check.hidden=true;
    input.focus({preventScroll:true});
    const end=input.selectionStart;
    paintMentionPicker("",end===input.selectionEnd && input.value[end-1]==="#" ? {text:"#",end} : null);
  };
  function reset() {
    composing=false;
    pendingEdit=null;
    check.hidden=true;
    closeMentionPicker();
    historyBooks.clear();
  }
  document.addEventListener("draft-changed",()=>{
    reset();
    renderScopeChips();
  });
  document.addEventListener("account-clearing",()=>{
    catalog=null;
    reset();
    marks.replaceChildren();
  });
  document.addEventListener("view-catalog",({detail})=>{
    if (detail.kind!=="book") return;
    catalog=new Set(detail.items.map(item=>item.name));
    reconcileDraftBooks(catalog);
    for (const name of historyBooks) if (!catalog.has(name)) historyBooks.delete(name);
    state.scopeBooks=state.scopeBooks.filter(name=>catalog.has(name));
    closeMentionPicker();
    renderScopeChips();
  });
  document.addEventListener("book-changed",closeMentionPicker);
  window.addEventListener("resize",closeMentionPicker);
  new ResizeObserver(alignMarks).observe(input);
  input.addEventListener("scroll",alignMarks);
  input.addEventListener("compositionstart",()=>{composing=true;closeMentionPicker();});
  input.addEventListener("compositionend",event=>{composing=false;update(event);});
  input.addEventListener("beforeinput",atomicEdit);
  input.addEventListener("input",update);
  input.addEventListener("keydown",navigate);
  input.addEventListener("click",()=>{
    if (input.selectionStart!==input.selectionEnd) return;
    const span=ranges().find(s=>input.selectionStart>s.start && input.selectionStart<s.end);
    if (span) input.setSelectionRange(span.start,span.end);
  });
  document.addEventListener("mousedown",event=>{
    if (state.mentionPicker && !state.mentionPicker.contains(event.target) &&
        !event.target.closest("#go,#deep-ask")) closeMentionPicker();
  });
}
