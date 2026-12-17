import { projectRounds, sameRound, storedText } from "./rounds.js";
import {buildEvidenceModel,uniqueQuote} from "../answer/evidence-model.js";
export {buildEvidenceModel,codePointOffsets,resolveCitations} from "../answer/evidence-model.js";

const sameWindow=["doc_id","chunk_id","page","version","chunk_version","boundary"];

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
