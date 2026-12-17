const tags = {paragraph:"p",strong:"strong",emphasis:"em",delete:"del",blockquote:"blockquote",
  listItem:"li",tableRow:"tr",inlineCode:"code",break:"br",thematicBreak:"hr"};
const mathNames=new Set(("math semantics annotation mrow mi mn mo mtext mspace mstyle mfrac "+
  "msqrt mroot msup msub msubsup munder mover munderover mtable mtr mtd mpadded menclose "+
  "mphantom mmultiscripts mprescripts none").split(" "));
const mathAttrs=new Set(("xmlns display encoding mathvariant stretchy fence separator accent "+
  "accentunder movablelimits form lspace rspace mathsize scriptlevel displaystyle width height "+
  "depth voffset linethickness columnalign rowalign columnspacing rowspacing columnlines rowlines "+
  "columnspan rowspan notation largeop minsize maxsize symmetric").split(" "));

function safeMath(math) {
  if (!math) return false;
  const nodes=[math,...math.querySelectorAll("*")];
  return nodes.length<=4096 && nodes.every(node=>
    node.namespaceURI==="http://www.w3.org/1998/Math/MathML" &&
    mathNames.has(node.localName) &&
    Array.from(node.attributes??[]).every(attr=>mathAttrs.has(attr.name)));
}

function mathQueue(doc,options,current) {
  const pending=[];
  const supported=options.mathSupported??!!doc.defaultView?.MathMLElement;
  let renderer;
  function render(node,raw) {
    const displayMode=node.type==="math";
    const target=doc.createElement(displayMode?"div":"span");
    target.className=displayMode?"answer-math-block":"answer-math";
    const original=()=>doc.createTextNode(raw.slice(node.from,node.to));
    target.append(original());
    if (!supported || !options.loadMath || pending.length>=32 ||
        !node.value.trim() || node.value.length>2048) return target;
    renderer??=Promise.resolve().then(options.loadMath);
    pending.push(renderer.then(katex=>{
      if (!current()) return;
      const staging=doc.createElement("span");
      katex.render(node.value,staging,{output:"mathml",displayMode,throwOnError:true,
        strict:"error",trust:false,macros:{},maxExpand:250,maxSize:12});
      const math=staging.querySelector("math");
      if (safeMath(math) && current()) target.replaceChildren(math);
    }).catch(()=>{ /* Keep the original formula on load or typesetting failure. */ }));
    return target;
  }
  return {render,pending};
}

function selectedText(raw,positions,range) {
  const node=range?.startContainer;
  const at=positions.get(node);
  if (at===undefined || range.endContainer!==node) return null;
  const {startOffset:start,endOffset:end}=range;
  if (!Number.isInteger(start) || !Number.isInteger(end) || start<0 || start>=end ||
      end>node.data.length || raw.slice(at,at+node.data.length)!==node.data) return null;
  const from=at+start, to=at+end;
  if (raw.codePointAt(from-1)>0xffff || raw.codePointAt(to-1)>0xffff) return null;
  const quote=raw.slice(from,to);
  const rawStart=[...raw.slice(0,from)].length;
  return {from,to,quote,rawStart,rawEnd:rawStart+[...quote].length};
}

function inlineWriter(doc,view,options,current,positions) {
  const targets=new Map();
  const {onCite,entry}=options;
  if (onCite) {
    for (const item of view.proof.inline) {
      if (entry && item.link.claim!==entry.span) continue;
      if (item.raw===item.link.label && view.raw.slice(item.from,item.to)===item.raw) {
        targets.set(item.from,item);
      }
    }
  }
  return (parent,node)=>{
    if (!node.exact) {
      parent.append(doc.createTextNode(node.value));
      return;
    }
    function plain(start,end) {
      if (start>=end) return;
      const text=doc.createTextNode(view.raw.slice(start,end));
      positions.set(text,start);
      parent.append(text);
    }
    let cursor=node.from;
    if (node.prose && targets.size) {
      for (let at=node.from;at<node.to;at++) {
        const item=targets.get(at);
        if (!item || item.to>node.to || at<cursor) continue;
        plain(cursor,at);
        const button=doc.createElement("button");
        button.type="button";
        button.className="answer-citation";
        button.append(doc.createTextNode(item.raw));
        button.addEventListener("click",()=>{ if (current()) onCite(item.link,button); });
        parent.append(button);
        cursor=item.to;
      }
    }
    plain(cursor,node.to);
  };
}

export function renderAnswer(doc,view,options={}) {
  const {entry,isCurrent}=options;
  const current=()=>view.isCurrent() && (!isCurrent || isCurrent());
  const fragment=doc.createDocumentFragment();
  const positions=new WeakMap();
  const writeText=inlineWriter(doc,view,options,current,positions);
  const formulas=mathQueue(doc,options,current);
  function appendTable(parent,node) {
    const wrap=doc.createElement("div");
    wrap.className="answer-table";
    const table=doc.createElement("table");
    const head=doc.createElement("thead"), body=doc.createElement("tbody");
    for (const row of node.children) {
      const tr=doc.createElement("tr");
      for (const cell of row.children) {
        const td=doc.createElement(row.header?"th":"td");
        if (row.header) td.scope="col";
        for (const child of cell.children) append(td,child);
        tr.append(td);
      }
      (row.header?head:body).append(tr);
    }
    table.append(head,body);
    wrap.append(table);
    parent.append(wrap);
  }
  function append(parent,node) {
    if (node.type==="text") return writeText(parent,node);
    if (node.type==="table") return appendTable(parent,node);
    if (node.type==="math" || node.type==="inlineMath") {
      parent.append(formulas.render(node,view.raw));
      return;
    }
    if (node.type==="code") {
      const pre=doc.createElement("pre"), code=doc.createElement("code");
      code.append(doc.createTextNode(node.value));
      pre.append(code);
      parent.append(pre);
      return;
    }
    let tag=Object.hasOwn(tags,node.type) ? tags[node.type] : null;
    if (node.type==="list") tag=node.ordered?"ol":"ul";
    if (node.type==="heading") tag="h"+(node.depth??3);
    if (!tag) {
      parent.append(doc.createTextNode(view.raw.slice(node.from,node.to)));
      return;
    }
    const el=doc.createElement(tag);
    if (tag==="ol" && node.start!=null) el.start=node.start;
    if (node.checked!=null) el.append(doc.createTextNode(node.checked?"[x] ":"[ ] "));
    if (node.type==="inlineCode") el.append(doc.createTextNode(node.value));
    for (const child of node.children??[]) append(el,child);
    parent.append(el);
  }
  if (current() && (!entry || view.entries.includes(entry))) {
    for (const node of entry?.detail??view.blocks) append(fragment,node);
  }
  return {fragment,ready:Promise.all(formulas.pending),
    originalSelection:range=>current()?selectedText(view.raw,positions,range):null};
}
