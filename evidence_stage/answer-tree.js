import {buildEvidenceModel, CITE_RE} from "./evidence-model.js";

const containers = new Set(["root","paragraph","heading","strong","emphasis","delete","blockquote",
  "list","listItem","table","tableRow","tableCell"]);
const literals = new Set(["text","inlineCode","code","math","inlineMath","break","thematicBreak"]);
const edge = (raw,i) => Number.isSafeInteger(i) && i>=0 && i<=raw.length &&
  !(i>0 && raw.codePointAt(i-1)>0xffff);
const invalid = () => { throw new RangeError("Invalid source coordinates"); };

function normalize(raw, tree) {
  let count=0;
  function visit(node, start, end, depth) {
    const from=node?.position?.start?.offset;
    const to=node?.position?.end?.offset;
    if (++count>30000 || depth>64 || !edge(raw,from) || !edge(raw,to) ||
        from<start || to>end || from>=to) invalid();
    const type=node.type;
    const block={type,from,to};
    if (type==="text" && node.children!==undefined) invalid();
    if (!containers.has(type)) {
      if (!literals.has(type) || typeof node.value!=="string" && !["break","thematicBreak"].includes(type)) {
        return {type:"literal",from,to,html:type==="html",value:raw.slice(from,to)};
      }
      if (type==="math" || type==="inlineMath") {
        const source=raw.slice(from,to).trim();
        if (node.meta || !source.startsWith("$") || !source.endsWith("$")) {
          return {type:"literal",from,to,value:raw.slice(from,to)};
        }
      }
      block.value=node.value;
      return block;
    }
    if (!Array.isArray(node.children)) invalid();
    let cursor=from;
    block.children=node.children.map(child=>{
      const next=visit(child,cursor,to,depth+1);
      cursor=next.to;
      return next;
    });
    if (type==="list") {
      block.ordered=node.ordered===true;
      if (Number.isSafeInteger(node.start) && node.start>=0 && node.start<1e9) block.start=node.start;
    }
    if (type==="heading" && Number.isInteger(node.depth) && node.depth>=1 && node.depth<=6) {
      block.depth=node.depth;
    }
    if (type==="listItem" && typeof node.checked==="boolean") block.checked=node.checked;
    if (type==="table") {
      if (!block.children.length || block.children.some(r=>r.type!=="tableRow" ||
          r.children.some(c=>c.type!=="tableCell"))) invalid();
      block.children[0].header=true;
    }
    block.html=block.children.some(c=>c.html);
    return block;
  }
  if (tree?.type!=="root") invalid();
  const top=visit(tree,0,raw.length,0);
  if (raw.slice(0,top.from).trim() || raw.slice(top.to).trim()) invalid();
  const ranges=[];
  function collect(node, blocked=false, prose=false) {
    if (node.type==="text") {
      if (!prose) invalid();
      const original=raw.slice(node.from,node.to);
      node.exact=original===node.value;
      const ambiguous=original.search(/\$(?!\d)/u);
      node.prose=node.exact && !blocked && ambiguous<0;
      // A plain prefix can describe a claim, but this whole leaf stays ineligible for clicks.
      if (node.exact && !blocked && ambiguous>0) node.prefixEnd=node.from+ambiguous;
      if (node.prose) ranges.push({from:node.from,to:node.to});
    }
    const inline=["paragraph","heading","tableCell"].includes(node.type);
    const nested=prose && ["strong","emphasis","delete"].includes(node.type);
    const exclude=blocked || (inline && node.html) || node.header;
    for (const child of node.children??[]) collect(child,exclude,inline || nested);
  }
  collect(top);
  return {blocks:top.children,ranges};
}

function intersect(nodes,from,to) {
  let low=0, high=nodes.length;
  while (low<high) {
    const mid=(low+high)>>>1;
    if (nodes[mid].to<=from) low=mid+1;
    else high=mid;
  }
  const parts=[];
  for (let i=low;i<nodes.length && nodes[i].from<to;i++) parts.push(nodes[i]);
  return parts;
}

function fragments(nodes, span, raw) {
  return intersect(nodes,span.from,span.to).map(node=>{
    if (node.type==="table") {
      const rows=intersect(node.children,span.from,span.to).filter(r=>!r.header);
      return {...node,children:[node.children[0],...rows]};
    }
    if (node.from>=span.from && node.to<=span.to) return node;
    const from=Math.max(node.from,span.from), to=Math.min(node.to,span.to);
    if (node.children) return {...node,from,to,children:fragments(node.children,span,raw)};
    const value=raw.slice(from,to);
    return node.exact ? {...node,from,to,value} : {type:"literal",from,to,value};
  });
}

const concise = s => s.replace(/\s+/gu," ").replace(/ +([、，。！？；：])/gu,"$1").trim();
function describe(parts,span) {
  let hasContent=false;
  function read(node) {
    if (node.type==="text") {
      const words=node.value.replace(CITE_RE,"");
      const prefix=node.prefixEnd>node.from ? node.value.slice(0,node.prefixEnd-node.from) : "";
      if (/[\p{L}\p{N}]/u.test(node.prose ? words : prefix.replace(CITE_RE,""))) hasContent=true;
      return words;
    }
    if (node.type==="table") {
      const [head,...rows]=node.children;
      const labels=head.children.map(c=>concise(read(c)));
      return rows.map(row=>row.children.map((cell,i)=>{
        if (cell.to<=span.from || cell.from>=span.to) return "";
        const value=concise(read(cell));
        return value && labels[i] ? labels[i]+"："+value : value;
      }).filter(Boolean).join(" · ")).join(" / ");
    }
    return node.children?.map(read).join("") ?? " ";
  }
  const value=concise(parts.map(read).join(" "));
  if (!hasContent) return "";
  const chars=Array.from(value);
  return chars.length>80 ? chars.slice(0,79).join("")+"…" : value;
}

function projectClaims(proof,blocks) {
  const entries=[];
  for (const span of proof.claims) {
    const detail=fragments(blocks,span,proof.raw);
    const summary=describe(detail,span);
    if (!summary) {
      proof.rejected.push({id:span.id,reason:"no-prose"});
      span.links=[];
      continue;
    }
    entries.push({key:span.key,id:span.id,span,summary,detail,links:span.links});
  }
  const eligible=new Set(entries.flatMap(e=>e.links));
  proof.claims=entries.map(e=>e.span);
  proof.inline=proof.inline.filter(i=>eligible.has(i.link)).sort((a,b)=>a.from-b.from);
  for (const source of proof.sources) source.links=source.links.filter(l=>eligible.has(l));
  return entries;
}

function outcome(proof,parsed,input) {
  if (input.meta?.interrupted || input.meta?.stopped ||
      ["stopped","aborted","error","rate_limited"].includes(input.status)) return "interrupted";
  if (input.status==="streaming") return "pending";
  if (input.status==="refused" && input.record==null && Array.isArray(input.hits) &&
      input.hits.length===0 && input.raw.trim()) return "no-evidence";
  if (!parsed || !proof.turn) return "unverified";
  const missing=proof.rejected.length || proof.spans.some(s=>s.unresolved.length);
  if (proof.claims.length) return missing ? "partial" : "cited";
  if (missing || proof.sources.some(s=>s.info?.cited) || proof.unbound.length) return "unverified";
  return "uncited";
}

function syntax(parse,raw,complete) {
  if (complete && raw.trim() && raw.length<=250000) {
    try {
      return normalize(raw,parse(raw));
    } catch {
      // A partial or invalid tree cannot authorize individual ranges.
    }
  }
  return {blocks:[{type:"literal",from:0,to:raw.length,value:raw}],ranges:[],failed:true};
}

function identity(input) {
  return [input.accountId,input.sid,input.rid,input.turnId,input.raw,input.record?.answer_version];
}

export function createAnswerProjector(parse) {
  const rows=new WeakMap();
  return async function project(input,owner=input) {
    const raw=typeof input.raw==="string" ? input.raw : "";
    const complete=["ok","history"].includes(input.status) && !input.meta?.interrupted && !input.meta?.stopped;
    const previous=rows.get(owner);
    const key=identity(input);
    const same=previous?.complete===complete && key.every((part,i)=>previous.key[i]===part);
    const tree=same ? previous.tree : syntax(parse,raw,complete);
    const ticket={key,tree,complete};
    rows.set(owner,ticket);
    const snapshot={...input,raw,proseRanges:tree.ranges};
    const proof=await buildEvidenceModel(snapshot);
    const isCurrent=()=>rows.get(owner)===ticket && identity(input).every((v,i)=>v===key[i]) &&
      ["status","record","hits","meta","warning"].every(k=>input[k]===snapshot[k]);
    if (!isCurrent()) return null;
    const entries=projectClaims(proof,tree.blocks);
    const status=outcome(proof,!tree.failed,snapshot);
    return {raw,status,proof,entries,blocks:tree.blocks,isCurrent};
  };
}
