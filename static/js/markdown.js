import { selectTurnHits } from "./chat-render.js";
import { citeChipLabel, hitLocator, openEvidence, resolveCitations } from "./evidence.js";
import { closeNoteSheet } from "./notes.js";
import { shortBookName } from "./scope.js";
import { state, turnProofs } from "./state.js";

export function stripCiteNote(raw) {
  return String(raw || "").replace(/\n\n【引用校验】[\s\S]*$/, "");
}

export function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function inlineMarkdown(escapedLine) {
  return String(escapedLine || "").replace(
    /\*\*(.+?)\*\*/g,
    "<strong>$1</strong>"
  );
}

function renderMarkdownSubset(escaped) {
  const lines = String(escaped || "").split("\n");
  const parts = [];
  let listItems = [];
  let para = [];

  function flushPara() {
    if (!para.length) return;
    parts.push("<p>" + inlineMarkdown(para.join(" ")) + "</p>");
    para = [];
  }
  function flushList() {
    if (!listItems.length) return;
    parts.push(
      "<ul>" +
        listItems.map((it) => "<li>" + inlineMarkdown(it) + "</li>").join("") +
        "</ul>"
    );
    listItems = [];
  }
  function splitRow(line) {
    let s = line.trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    return s.split("|").map((c) => c.trim());
  }
  function isSeparator(line) {
    return /^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$/.test(line.trim());
  }

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) {
      flushPara();
      flushList();
      continue;
    }
    // GFM 表格：表头行 + |---|---| 分隔行 + 数据行
    if (
      trimmed.startsWith("|") &&
      i + 1 < lines.length &&
      isSeparator(lines[i + 1])
    ) {
      flushPara();
      flushList();
      const head = splitRow(trimmed);
      const rows = [];
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        rows.push(splitRow(lines[i]));
        i += 1;
      }
      i -= 1;
      let html = "<table><thead><tr>";
      head.forEach((c) => {
        html += "<th>" + inlineMarkdown(c) + "</th>";
      });
      html += "</tr></thead><tbody>";
      rows.forEach((r) => {
        html += "<tr>";
        head.forEach((_, idx) => {
          html += "<td>" + inlineMarkdown(r[idx] || "") + "</td>";
        });
        html += "</tr>";
      });
      html += "</tbody></table>";
      parts.push(html);
      continue;
    }
    const h3 = trimmed.match(/^###\s+(.+)$/);
    const h2 = trimmed.match(/^##\s+(.+)$/);
    const h1 = trimmed.match(/^#\s+(.+)$/);
    const li = trimmed.match(/^[-*]\s+(.+)$/);
    if (h3) {
      flushPara();
      flushList();
      parts.push("<h3>" + inlineMarkdown(h3[1]) + "</h3>");
      continue;
    }
    if (h2) {
      flushPara();
      flushList();
      parts.push("<h2>" + inlineMarkdown(h2[1]) + "</h2>");
      continue;
    }
    if (h1) {
      flushPara();
      flushList();
      parts.push("<h2>" + inlineMarkdown(h1[1]) + "</h2>");
      continue;
    }
    if (li) {
      flushPara();
      listItems.push(li[1]);
      continue;
    }
    flushList();
    para.push(trimmed);
  }
  flushPara();
  flushList();
  return parts.join("") || "<p></p>";
}

function citationSlots(text, items) {
  let escaped = "";
  let start = 0;
  items.forEach(({ index, raw }, i) => {
    escaped += escapeHtml(text.slice(start, index)) + '<span data-cite-slot="' + i + '"></span>';
    start = index + raw.length;
  });
  return escaped + escapeHtml(text.slice(start));
}

function renderCitation(slot, item, opts) {
  const { hit, raw, id, page, tag } = item;
  const rejected = opts.warning?.cites?.some(cite => cite === tag || cite.startsWith(tag + "（实际 p."));
  item.rejected=!!rejected;
  if (!hit || rejected || opts.streaming) {
    slot.textContent = raw;
    if (!hit || rejected) {
      slot.className = "cite-invalid";
      slot.title = "此处引用未能核实，无法定位原文";
      slot.setAttribute("role", "note");
      slot.setAttribute("aria-label", raw + "，未能核实");
    }
    return;
  }
  const button = document.createElement("button");
  button.type = "button";
  button.className = "cite";
  button.title = raw + " · " + hit.doc_id + " · " + hitLocator(hit);
  button.setAttribute("aria-label", raw);
  button.dataset.citeId = id;
  button.dataset.citePage = page;
  button.textContent = state.selectedBook && hit.doc_id !== state.selectedBook
    ? shortBookName(hit.doc_id) + " p." + page
    : citeChipLabel(hit, opts.hits);
  const entry=()=>turnProofs.get(button.closest(".turn"))?.sources.find(s=>s.hit===hit);
  const show=()=>previewCitation(button,hit,entry(),item.link);
  button.onpointerenter=e=>{if (e.pointerType==="mouse") show();};
  button.onfocus=show;
  button.onpointerleave=button.onblur=queueHide;
  button.addEventListener("click", () => {
    hidePreview();
    if (opts.closeNoteOnCite) closeNoteSheet();
    const turn = button.closest(".turn");
    if (turn) selectTurnHits(turn, opts.hits);
    openEvidence(hit,item.link);
  });
  slot.replaceWith(button);
}

export function paintRich(el, raw, opts = {}) {
  if (!el) return;
  const text = opts.streaming ? raw : stripCiteNote(raw);
  const report = resolveCitations(text, opts.hits);
  report.text=text;
  el.classList.add("md-body");
  if (opts.streaming && !report.items.length) {
    el.textContent = text;
    return report;
  }
  const escaped = citationSlots(text, report.items);
  el.innerHTML = opts.streaming ? escaped : (opts.stepsHtml || "") + renderMarkdownSubset(escaped);
  el.querySelectorAll("[data-cite-slot]").forEach(slot => {
    renderCitation(slot, report.items[slot.dataset.citeSlot], opts);
  });
  return report;
}

let previewButton, timer;
const preview = () => document.querySelector("#cite-preview");

function hidePreview() {
  clearTimeout(timer);
  previewButton?.removeAttribute("aria-describedby");
  previewButton=null;
  preview().hidden=true;
  preview().replaceChildren();
}

function queueHide() {
  clearTimeout(timer);
  timer=setTimeout(()=>{
    if (!preview().matches(":hover") && !previewButton?.matches(":hover,:focus") &&
        !preview().contains(document.getSelection()?.anchorNode)) hidePreview();
  },200);
}

function previewCitation(button,hit,entry,link) {
  if (previewButton===button) return;
  hidePreview();
  const box=preview();
  const title=document.createElement("strong");
  const excerpt=document.createElement("p");
  title.textContent=(entry?.info?.title || hit.doc_id)+" · "+hitLocator(hit);
  const focus=link || (entry?.links.length===1?entry.links[0]:null);
  const text=focus?.quote || entry?.info?.text || hit.text;
  excerpt.textContent=text ? text.slice(0,210)+(text.length>210?"…":"") : "未记录原文短摘";
  box.append(title,excerpt);
  previewButton=button;
  button.setAttribute("aria-describedby",box.id);
  box.hidden=false;
  positionPreview();
}

function positionPreview() {
  const box=preview();
  const r=previewButton.getBoundingClientRect();
  const left=Math.min(innerWidth-box.offsetWidth-10,Math.max(10,r.left+r.width/2-box.offsetWidth/2));
  const top=r.top>box.offsetHeight+12 ? r.top-box.offsetHeight-4 : r.bottom+4;
  box.style.left=left+"px";
  box.style.top=Math.max(6,Math.min(top,innerHeight-box.offsetHeight-6))+"px";
}

export function bindCitationPreview() {
  const box=preview();
  box.onpointerenter=()=>clearTimeout(timer);
  box.onpointerleave=queueHide;
  for (const name of ["proof-clear","proof-reset","book-changed","dismiss-preview"]) document.addEventListener(name,hidePreview);
  document.addEventListener("keydown",e=>{
    if (e.key==="Escape" && !box.hidden) {
      hidePreview();
      e.preventDefault();
    }
  },true);
  document.addEventListener("pointerdown",e=>{
    if (!box.contains(e.target) && !e.target.closest(".cite")) hidePreview();
  });
  document.addEventListener("scroll",e=>{
    if (box.hidden || box.contains(e.target)) return;
    const panel=previewButton?.closest("#thread")?.getBoundingClientRect();
    const rect=previewButton?.getBoundingClientRect();
    if (panel && previewButton.matches(":focus") && rect.top>=panel.top && rect.bottom<=panel.bottom) positionPreview();
    else hidePreview();
  },true);
  window.addEventListener("resize",hidePreview);
}
