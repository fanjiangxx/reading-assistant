import { uniqueQuote } from "./state.js";

const prompts = {
  conflict: "你的讲解和标出的原文有出入吗？如果有，试着换个说法。",
  omission: "对照标出的原文，看看还有没有漏掉的条件。",
  aligned: "标出的原文能支持你的讲解吗？再看看两边的适用范围。"
};

export function comparison(card) {
  const note = card.feedback;
  if (!card.disputed && !card.retry && !card.self_check_only && Object.hasOwn(prompts, note?.kind)
      && typeof note.message === "string" && note.message.trim() && uniqueQuote(card.source?.text, note.quote)) {
    // 旧版会把摘录的半句话写成“你说…”，只沿用核对方向。
    const message = /^你说的?「/.test(note.message.trim()) ? prompts[note.kind] : note.message;
    return {label: "模型提示 · 请结合完整讲解判断", message, quote: note.quote};
  }
  return {
    label: "自己核对",
    message: card.disputed || card.retry || card.self_check_only
      ? "请对照原文，看看哪些地方讲清楚了，还有哪些条件需要补上。"
      : "找不到能核对这条反馈的原句，请对照下方材料自己判断。"
  };
}

export function nextVisit({due_at, timezone}, now = new Date()) {
  const date = new Date(due_at);
  if (!due_at || !Number.isFinite(date.getTime())) return "下次复习时间待确认";
  const parts = when => {
    const format = new Intl.DateTimeFormat("zh-CN", {
      timeZone: timezone, year: "numeric", month: "numeric", day: "numeric",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23"
    });
    return Object.fromEntries(format.formatToParts(when).map(p => [p.type,p.value]));
  };
  const due = parts(date), today = parts(now);
  const day = p => Date.UTC(+p.year, +p.month-1, +p.day);
  const relative = (day(due)-day(today))/86400000;
  const prefix = due.year === today.year ? "" : due.year + "年";
  const name = ["今天","明天","后天"][relative] || prefix + due.month + "月" + due.day + "日";
  return name + " " + due.hour + ":" + due.minute;
}

export function node(tag, name, text) {
  const el = document.createElement(tag);
  if (name) el.className = "practice-" + name;
  if (text) el.textContent = text;
  return el;
}

export function button(action, label, style) {
  const el = node("button", style, label);
  el.type = "button";
  el.dataset.practice = action;
  if (style === "main") el.classList.add("btn");
  return el;
}

export function createPanel() {
  const box = node("dialog");
  box.className = "practice";
  box.setAttribute("aria-labelledby", "practice-title");
  const header = node("header", "header");
  const title = node("strong", "title", "读后练习");
  title.id = "practice-title";
  header.append(title, button("back", "返回阅读"));
  const page = node("div", "page");
  const notice = node("div", "notice");
  notice.setAttribute("role","status");
  const footer = node("footer", "footer");
  box.append(header, page, notice, footer);
  document.body.append(box);
  return {box, page, notice, footer};
}

function heading(page, text) {
  const h = node("h2", "question", text);
  h.tabIndex = -1;
  page.append(h);
  return h;
}

export function sourceLabel(source) {
  const title = source.title || source.doc_id || "原文";
  if (!source.page || /\.(txt|md|markdown)$/i.test(source.doc_id)) return title;
  return title + " · 第 " + source.page + (/\.epub$/i.test(source.doc_id) ? " 部分" : " 页");
}

function material(source, quote) {
  const block = node("section", "source");
  block.append(node("h3", "caption", sourceLabel(source)));
  const passage = node("blockquote", "passage");
  passage.tabIndex = 0;
  const text = source.text;
  if (quote) {
    const start = text.indexOf(quote);
    passage.append(text.slice(0,start), node("mark", "", quote), text.slice(start+quote.length));
  } else {
    passage.textContent = text;
  }
  block.append(passage);
  return block;
}

function answering(page, card, draft, action) {
  page.append(node("p","eyebrow",card.retry ? "收起原文，再讲一次" : "先凭记忆，讲给自己听"));
  const title = heading(page, card.question);
  if (card.retry || card.self_check_only) page.append(node("p", "sub", "讲完后，自己对照原文。"));
  const answer = node("textarea", "writing");
  answer.id = "practice-answer";
  answer.dataset.practice = "answer";
  answer.placeholder = "用自己的话写下你的理解…";
  answer.rows = 5;
  answer.maxLength = 4000;
  answer.autocomplete = "off";
  answer.value = draft;
  title.id = "practice-question";
  answer.setAttribute("aria-labelledby", title.id);
  const toolbar = node("div", "toolbar");
  const hint = card.assisted === true && card.hint;
  const revealed = card.assisted === true && card.source.text;
  if (!hint) toolbar.append(button("hint","给点提示"));
  if (!revealed) toolbar.append(button("reveal","回看原文"));
  const count = node("span", "count");
  toolbar.append(count);
  const submit = button("submit", card.retry || card.self_check_only ? "对照原文" : "核对讲解", "main");
  const update = () => {
    submit.disabled = !answer.value.trim();
    count.textContent = answer.value.length + " / 4000";
  };
  answer.addEventListener("input",update);
  update();
  page.append(answer,toolbar);
  if (hint || revealed) {
    const help = node("div","help");
    help.id = "practice-help";
    if (hint) help.append(node("p","hint",hint));
    if (revealed) help.append(material(card.source));
    page.append(help);
    const label = hint && revealed ? "提示与原文" : hint ? "提示" : "原文";
    const fold = button("fold","");
    fold.setAttribute("aria-controls",help.id);
    function expand(visible) {
      help.hidden = !visible;
      fold.textContent = (visible ? "收起" : "查看") + label;
      fold.setAttribute("aria-expanded",String(visible));
    }
    fold.onclick = () => expand(help.hidden);
    toolbar.prepend(fold);
    expand(action === "hint" || action === "reveal");
  }
  return submit;
}

function feedback(page, card) {
  const note = comparison(card);
  page.append(node("p","eyebrow","回看这次讲解"));
  heading(page, card.question);
  const written = node("p","written",card.answer);
  written.tabIndex = 0;
  page.append(node("h3","caption","我的讲解"), written);
  const focus = node("section","focus");
  focus.append(node("h3","caption",note.label), node("p","observation",note.message));
  page.append(focus);
  if (!card.source?.text) {
    page.append(node("p","sub","暂时无法核对出处，请返回后重新打开。"));
    return null;
  }
  const original = material(card.source, note.quote);
  page.append(original);
  const tools = node("div", "tools");
  if (note.quote) tools.append(button("locate","定位原句"),button("dispute","我有异议"));
  if (!card.retry) tools.append(button("retry","再讲一次"));
  page.append(tools);
  const group = node("fieldset","ratings");
  group.append(node("legend","caption","这次讲得怎么样？"));
  for (const [action, label] of [["Again","还没想起"],["Hard","答对但费力"],["Good","讲清楚了"],["Easy","很轻松"]]) {
    const option = button(action,label);
    option.setAttribute("aria-pressed","false");
    group.append(option);
  }
  page.append(group);
  const rate = button("rate","安排复习","main");
  rate.disabled = true;
  return rate;
}

export function renderPanel(panel, card, draft, action) {
  const {page, footer, notice} = panel;
  page.replaceChildren();
  footer.replaceChildren();
  notice.replaceChildren();
  page.scrollTop = 0;
  let primary;
  if (card.status === "answering") primary = answering(page, card, draft, action);
  else if (card.status === "feedback") primary = feedback(page, card);
  else {
    page.append(node("p","eyebrow","下次复习"));
    heading(page, nextVisit(card));
    page.append(node("p","sub","到时在书库继续，不打断阅读。"));
    primary = button("finish","回到阅读","main");
  }
  footer.append(button("abandon","放弃练习","quiet"));
  if (card.status !== "scheduled") footer.append(button("skip","稍后再练"));
  if (primary) footer.append(primary);
  const passage = page.querySelector("blockquote");
  const mark = passage?.querySelector("mark");
  if (mark) passage.scrollTop = mark.offsetTop - passage.clientHeight/3;
  page.querySelector("h2").focus({preventScroll:true});
}

export function confirmAbandon({page, footer, notice}, unavailable) {
  page.replaceChildren();
  notice.replaceChildren();
  heading(page, "放弃这道练习？");
  page.append(node("p","sub","讲解和草稿将不再保留，也不再安排复习。"));
  const cancel = button("cancel",unavailable ? "暂不放弃" : "继续练习");
  footer.replaceChildren(cancel,button("confirm","确认放弃","danger"));
  cancel.focus();
}
