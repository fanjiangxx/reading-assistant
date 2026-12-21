// All layout coordinates address the immutable text, including whitespace and page breaks.
export function readingTables(text,tables) {
  if (!Array.isArray(tables) || !tables.length) return [];
  const offsets=new Map();
  let i=0,n=0;
  for (const {start,end,rows} of tables) {
    offsets.set(start,0);
    offsets.set(end,0);
    for (const row of rows) for (const cell of row) offsets.set(cell.end,0);
  }
  for (const point of text) {
    if (offsets.has(n)) offsets.set(n,i);
    n++;
    i+=point.length;
  }
  if (offsets.has(n)) offsets.set(n,i);
  return tables.filter(g=>g.start>=0 && g.end<=n && g.start<g.end).map(g=>({
    start:offsets.get(g.start),end:offsets.get(g.end),page:g.page,
    rows:g.rows.map(row=>row.map(c=>({...c,end:offsets.get(c.end)})))
  }));
}

function gridNode(text,grid) {
  const region=document.createElement("div");
  region.className="reading-grid";
  region.setAttribute("role","region");
  region.setAttribute("aria-label","第 "+grid.page+" 页表格");
  region.tabIndex=0;
  const table=document.createElement("table");
  let index=grid.start;
  const body=table.createTBody();
  for (const [i,row] of grid.rows.entries()) {
    const tr=body.insertRow();
    for (const c of row) {
      const cell=document.createElement(i===0?"th":"td");
      cell.colSpan=c.colspan;
      cell.rowSpan=c.rowspan;
      if (!i) cell.scope=c.colspan>1?"colgroup":"col";
      cell.textContent=text.slice(index,c.end);
      if (/^\s*[+-]?\d[\d.,:%：\s]*[%元人]?\s*$/u.test(cell.textContent)) cell.className="numeric";
      if (cell.textContent.trim().length>24) cell.classList.add("long");
      tr.append(cell);
      index=c.end;
    }
  }
  region.append(table);
  return region;
}

export function reflowDocument(doc) {
  return !!doc && /\.(?:pdf|docx|pptx)$/i.test(doc);
}

// Office PDF conversion may put the parts of a time on separate lines.
// Group the original text so selections still address the stored character offsets.
function appendClocks(fragment,value) {
  let cursor=0;
  const clock=/(?<!\d)(?:[01]?\d|2[0-3])[ \t\r\n\u3000]{0,8}时[ \t\r\n\u3000]{0,8}[0-5]?\d[ \t\r\n\u3000]{0,8}分/gu;
  for (const match of value.matchAll(clock)) {
    const raw=match[0];
    if (!raw.includes("\n") || /\n\r?\n/u.test(raw)) continue;
    const span=document.createElement("span");
    span.className="reading-clock";
    span.textContent=raw;
    fragment.append(value.slice(cursor,match.index),span);
    cursor=match.index+raw.length;
  }
  fragment.append(value.slice(cursor));
}

function flowingText(fragment,value,flow) {
  if (!flow || !value.includes("\n")) return fragment.append(value);
  // Retain the line break for range offsets. Collapse only a likely CJK line wrap visually.
  let cursor=0;
  for (const match of value.matchAll(/([^\n]{10,})\n(?=[\p{Script=Han}，。！？、])/gu)) {
    if (/[。；！？：」”]$/u.test(match[1]) || !/\p{Script=Han}/u.test(match[1])) continue;
    const pos=match.index+match[1].length;
    const soft=document.createElement("span");
    soft.className="reading-wrap";
    soft.textContent="\n";
    appendClocks(fragment,value.slice(cursor,pos));
    fragment.append(soft);
    cursor=pos+1;
  }
  appendClocks(fragment,value.slice(cursor));
}

export function layoutText(el,text,base,tables,flow) {
  if (!el.ownerDocument || (!tables.length && !flow)) return;
  const walker=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);
  const nodes=[];
  while (walker.nextNode()) {
    const node=walker.currentNode;
    if (node.parentElement.classList.contains("empty")) continue;
    nodes.push([node,base]);
    base+=node.length;
  }
  for (const [node,start] of nodes) {
    const end=start+node.length;
    const contained=tables.filter(g=>start<=g.start && g.end<=end);
    if (!contained.length && !flow || text.slice(start,end)!==node.data) continue;
    const content=document.createDocumentFragment();
    let cursor=start;
    for (const grid of contained) {
      flowingText(content,text.slice(cursor,grid.start),flow);
      content.append(gridNode(text,grid));
      cursor=grid.end;
    }
    flowingText(content,text.slice(cursor,end),flow);
    if (content.textContent===node.data) node.replaceWith(content);
  }
}

export function originalExcerpt(text) {
  return text.split(/\n【(?:表格结构|表格|图表说明|图表)】(?=\n|\|)/u,1)[0];
}

export function sourceGridFocus(mark,quote) {
  const nodes=document.createTreeWalker(mark,NodeFilter.SHOW_TEXT);
  if (quote) {
    while(nodes.nextNode()) {
      const node=nodes.currentNode, start=node.data.indexOf(quote);
      if (start<0) continue;
      const focus=document.createElement("mark");
      focus.textContent=quote;
      node.replaceWith(node.data.slice(0,start),focus,node.data.slice(start+quote.length));
      return focus;
    }
  }
  return mark;
}

export function tableMarkdown(grid) {
  const rows=Array.from(grid.querySelectorAll("tr"),row=>Array.from(row.cells,cell=>
    cell.textContent.trim().replace(/\s+/gu," ").replaceAll("|","\\|")));
  if (!rows.length || rows.some(row=>row.length!==rows[0].length) ||
      grid.querySelector("[rowspan]:not([rowspan='1']),[colspan]:not([colspan='1'])")) return "";
  rows.splice(1,0,rows[0].map(()=>"---"));
  return rows.map(row=>"| "+row.join(" | ")+" |").join("\n");
}

// Keep exact offsets for quoting. Tint only the enclosing sentence in this source fragment.
function contextualMark(chars,anchor,stop,lo,hi,focus) {
  const boundary=i=>/[。！？；!?;\r\n|]/u.test(chars[i]) ||
    (chars[i]==="." && (i+1===hi || /\s/u.test(chars[i+1])));
  let left=anchor,right=stop;
  while (left>lo && !boundary(left-1) && stop-left<=180) left--;
  while (right<hi && !boundary(right-1) && !boundary(right) && right-left<=180) right++;
  if (right-left>180 || (left===anchor && right===stop)) return [anchor,focus,stop];
  const context=document.createElement("span");
  context.className="quote-context";
  context.append(chars.slice(left,anchor).join(""),focus,chars.slice(stop,right).join(""));
  return [left,context,right];
}

export function markSource(mark,quote,points,exact) {
  const text=mark.textContent;
  if (mark.querySelector?.("table,.reading-wrap") && !points.length) return sourceGridFocus(mark,exact && quote);
  if (!exact && !points.length) return mark;
  const chars=Array.from(text);
  const anchor=exact ? Array.from(text.slice(0,text.indexOf(quote))).length : -1;
  const parts=[];
  let start=0, focus=mark;
  for (const end of [...points,chars.length]) {
    if (start<=anchor && anchor+Array.from(quote).length<=end) {
      focus=document.createElement("mark");
      focus.textContent=quote;
      const stop=anchor+Array.from(quote).length;
      const [from,node,to]=contextualMark(chars,anchor,stop,start,end,focus);
      parts.push(chars.slice(start,from).join(""),node);
      start=to;
    }
    if (start<end) parts.push(chars.slice(start,end).join(""));
    if (end<chars.length) {
      const separator=document.createElement("span");
      separator.className="window-break";
      separator.textContent=chars[end];
      separator.setAttribute("role","separator");
      separator.setAttribute("aria-label","分段");
      parts.push(separator);
    }
    start=end+1;
  }
  const restoreClocks=mark.querySelector?.(".reading-clock");
  mark.replaceChildren(...parts);
  if (restoreClocks) layoutText(mark,text,0,[],true);
  return focus;
}

// An indexed Office chunk may contain a verified suffix solely for retrieval.
// Display and selection are limited to its corresponding original page text.
export function indexedExcerpt(info,data,chunk,digest) {
  if (!info || !/\.(docx|pptx)$/i.test(info.doc_id) || data.doc_id!==info.doc_id ||
      data.span_sha256!==digest || data.indexed_sha256!==info.chunk_version ||
      !/^[a-f0-9]{64}$/.test(info.chunk_version) || info.chunk_id!==data.chunk_id ||
      Number(info.page)!==data.page || info.provided!==true || info.start!==0 ||
      !info.text.startsWith(chunk) || info.text.length>chunk.length &&
      !/^\n【(表格结构|图表)】/u.test(info.text.slice(chunk.length))) return;
  return {...info,text:chunk,end:Array.from(chunk).length,window_breaks:[]};
}

export function splitRow(line) {
  const row=line.trim().replace(/^\||\|$/g,"");
  return row.split(/(?<!\\)\|/u).map(c=>c.trim().replaceAll("\\|","|"));
}

export function paintPageBlocks(el,blocks) {
  el.replaceChildren();
  for (const item of blocks) {
    if (typeof item!=="string") continue;
    const content=item.replace(/^【(?:表格结构|表格|图表说明|图表)】\s*/u,"");
    const lines=content.trim().split(/\r?\n/);
    const block=document.createElement("div");
    const rows=lines.map(splitRow);
    if (/^【(?:表格结构|表格)】/u.test(item) && lines.length>=3 &&
        rows[1].every(c=>/^:?-{3,}:?$/u.test(c)) &&
        rows.every((r,i)=>r.length===rows[0].length && lines[i].trim().endsWith("|"))) {
      block.className="reading-grid";
      block.tabIndex=0;
      block.setAttribute("role","region");
      block.setAttribute("aria-label","表格");
      const table=document.createElement("table");
      rows.forEach((row,i)=>{
        if (i===1) return;
        const tr=table.insertRow();
        for (const value of row) {
          const cell=document.createElement(i?"td":"th");
          if (!i) cell.scope="col";
          cell.textContent=value;
          tr.append(cell);
        }
      });
      block.append(table);
    } else block.textContent=content;
    el.append(block);
  }
}
