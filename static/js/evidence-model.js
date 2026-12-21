import { projectRounds, sameRound, storedText } from "./rounds.js";
import {buildEvidenceModel,resolveCitations,uniqueQuote} from "../answer/evidence-model.js";
export {buildEvidenceModel,codePointOffsets,resolveCitations} from "../answer/evidence-model.js";

const sameWindow=["doc_id","chunk_id","page","version","chunk_version","boundary"];

// Source lists are navigable, but never manufacture a claim, quote or support edge.
// Use only the same exact Markdown prose and verified turn/source as inline citations.
export function indexSourceLists(view,input) {
  const {proof,raw,blocks}=view;
  if (!proof.turn || !input.record || !blocks) return;
  const bound=new Map(proof.sources.filter(s=>s.key && s.info?.provided===true).map(s=>[s.hit,s]));
  const obsolete=new Set();
  const listed=[];
  view.unverified=[];
  function visit(node) {
    if (node.type!=="paragraph" && node.type!=="heading") {
      for (const child of node.children??[]) visit(child);
      return;
    }
    const prose=[];
    function collect(n) {
      if (n.type==="text" && n.prose && n.exact) prose.push(n);
      if (["paragraph","heading","strong","emphasis"].includes(n.type)) n.children.forEach(collect);
    }
    collect(node);
    const original=raw.slice(node.from,node.to);
    for (const line of original.matchAll(/[^\r\n]+/gu)) {
      if (!/[\[［]/u.test(line[0])) continue;
      const tags=resolveCitations(line[0],input.hits).items;
      if (!tags.length) continue;
      let tail=0,title="";
      for (const t of tags) {
        title+=line[0].slice(tail,t.index);
        tail=t.index+t.raw.length;
      }
      title=(title+line[0].slice(tail)).replace(/[\s*_#>.,，、;；:：。/|\\-]/gu,"");
      if (title && !/^(来源|出处|资料来源|参考资料|参考来源|引用|参考文献|sources?|references?)$/iu.test(title)) continue;
      const start=node.from+line.index;
      for (const tag of tags) {
        const from=start+tag.index,to=from+tag.raw.length;
        if (!prose.some(c=>from>=c.from && to<=c.to)) continue;
        const source=bound.get(tag.hit);
        const warned=input.warning?.cites?.some(c=>c===tag.tag || c?.startsWith?.(tag.tag+"（实际 p."));
        const stored=resolveCitations(tag.raw,input.record.sources).items[0];
        const item={from,to,raw:tag.raw,link:{claim:null,label:tag.raw}};
        if (!source || warned || stored?.hit!==source.info) {
          view.unverified.push(item);
          continue;
        }
        source.listed=true;
        item.link.source=source;
        listed.push(item);
      }
      // Older histories represented a 'Sources:' heading as a factual claim.
      for (const span of proof.claims) {
        if (span.from>=start && span.to<=start+line[0].length) obsolete.add(span);
      }
    }
  }
  for (const block of blocks) visit(block);
  if (obsolete.size) {
    proof.claims=proof.claims.filter(s=>!obsolete.has(s));
    view.entries=view.entries.filter(e=>!obsolete.has(e.span));
    for (const source of proof.sources) source.links=source.links.filter(l=>!obsolete.has(l.claim));
  }
  proof.inline=proof.inline.filter(i=>i.link.claim && !obsolete.has(i.link.claim)).concat(listed)
    .sort((a,b)=>a.from-b.from);
  if (!proof.claims.length && view.status==="cited") view.status="uncited";
}

function bindsParent(entry,origin,selections) {
  const s=entry.info;
  if (!s || !origin || origin.info?.provided!==true || !Array.isArray(selections)) return false;
  const p=origin.info;
  if (!sameWindow.every(key=>p[key]===s[key]) || s.start<p.start || s.end>p.end ||
      (!selections.length && (p.start!==s.start || p.end!==s.end)) ||
      !uniqueQuote(p.text,s.text) || Array.from(p.text).slice(s.start-p.start,s.end-p.start).join("")!==s.text) return false;
  return true;
}

function unchangedSource(entry,verified) {
  const other=verified.sources.find(s=>s.key===entry.key && s.info?.provided===true);
  return other && JSON.stringify(entry.info.window_breaks)===JSON.stringify(other.info.window_breaks) &&
    [...sameWindow,"start","end","text","parent_source_id"].every(k=>other.info[k]===entry.info[k]);
}

export async function confirmHistory(proof,messages,selections) {
  const history=await projectRounds(messages);
  let ids=selections.map(s=>s.source_id), limit=messages.length;
  for (let turn=proof;turn;turn=turn.origin) {
    const rows=messages.filter(m=>m.role==="assistant" && m.meta?.evidence_v1?.turn_id===turn.turn);
    if (rows.length!==1 || messages.indexOf(rows[0])>=limit) return false;
    limit=messages.indexOf(rows[0]);
    const item=history[limit];
    if (item.blocked || !sameRound(turn.round,item.round)) return false;
    const {content,meta,hits}=rows[0], record=meta.evidence_v1;
    if (content!==(turn.round ? storedText(turn.raw) : turn.raw) || record.answer_version!==turn.version || (record.parent_turn_id ?? null)!==turn.parent) return false;
    const verified=await buildEvidenceModel({raw:content,meta,hits,record,status:"history",
      sid:turn.sid,turnId:turn.turn,proseRanges:[]});
    const selected=turn.sources.filter(s=>s.info?.provided && (!ids.length || ids.includes(s.info.id)));
    if (!selected.length || selected.some(s=>!unchangedSource(s,verified))) return false;
    ids=selected.map(s=>s.info.parent_source_id);
  }
  return true;
}

export async function verifyParents(view,job) {
  const {proof}=view;
  if (!proof.parent) return;
  const parent=await job?.done;
  const valid=parent?.turn===proof.parent && parent.sid===proof.sid && parent.currentTurn();
  if (valid) proof.origin=parent;
  const trusted=new Set();
  for (const entry of proof.sources) {
    const origin=valid && parent.sources.find(p=>p.info?.id===entry.info?.parent_source_id);
    if (entry.key && bindsParent(entry,origin,proof.selections)) {
      trusted.add(entry);
    } else {
      entry.info=null;
      entry.key=null;
      entry.links=[];
      view.status="partial";
    }
  }
  for (const entry of view.entries) {
    entry.links=entry.span.links=entry.links.filter(link=>trusted.has(link.source));
  }
  view.entries=view.entries.filter(e=>e.links.length);
  proof.claims=view.entries.map(e=>e.span);
  proof.inline=proof.inline.filter(i=>trusted.has(i.link.source));
  if (!trusted.size) {
    view.status="unverified";
    proof.origin=null;
  }
}
