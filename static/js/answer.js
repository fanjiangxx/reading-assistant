import {eligibleQuote,runs,state,thread} from "./state.js";

const jobs=new WeakMap();

function parentOf(row,turn) {
  const rows=Array.from(thread.querySelectorAll(".assistant-turn"));
  const parents=rows.filter(other=>jobs.get(other)?.turn===turn);
  return parents.length===1 && rows.indexOf(parents[0])<rows.indexOf(row) ? jobs.get(parents[0]) : null;
}

function nameSources(sources) {
  const documents=new Map();
  for (const entry of sources) {
    const info=entry.info;
    if (!info) continue;
    entry.title=info.title || info.doc_id;
    if (!documents.has(entry.title)) documents.set(entry.title,new Set());
    documents.get(entry.title).add(info.doc_id);
  }
  for (const entry of sources) {
    if (!entry.info) continue;
    const doc=entry.info.doc_id;
    if (documents.get(entry.title)?.size>1) {
      entry.title=doc.includes(entry.title) ? doc : entry.title+" · "+doc;
    }
    const chars=Array.from(entry.title.replace(/\.[a-z0-9]+$/i,""));
    if (chars.length>12) {
      const stem=chars.join("");
      const suffix=stem.startsWith(entry.info.title) && stem.slice(entry.info.title.length);
      const tail=suffix && Array.from(suffix).length<=4 ? suffix : chars.slice(-4).join("");
      entry.shortTitle=chars.slice(0,4).join("")+"…"+tail;
    }
  }
}

function decorate(root,proof,entry,onPreview) {
  const labels=proof.inline.filter(i=>!entry || i.link.claim===entry.span);
  const buttons=root.querySelectorAll(".answer-citation");
  buttons.forEach((button,i)=>{
    const item=labels[i];
    if (!item || button.textContent!==item.raw) {
      button.replaceWith(button.textContent);
      return;
    }
    const {source}=item.link;
    if (!source) {
      const label=document.createElement("span");
      label.className="cite-unverified";
      label.textContent="出处未核实";
      button.replaceWith(label);
      return;
    }
    const {hit,index}=source;
    const title=source.title+" · 第 "+hit.page+" 页";
    button.classList.add("cite");
    button.dataset.citeId=hit.id;
    button.dataset.citePage=hit.page;
    if (item.link.claim) button.dataset.claimId=item.link.claim.id;
    button.title=title;
    button.setAttribute("aria-label",(item.link.claim?"引文 ":"来源 ")+(index+1)+"，"+title);
    button.textContent=String(index+1);
    onPreview(button,item.link);
  });
  for (const wrapper of root.querySelectorAll(".answer-table, .answer-math-block, pre")){
    wrapper.tabIndex=0;
  }
  for (const cell of root.querySelectorAll("td")){
    if (cell.textContent.length>64) cell.classList.add("long");
    if (/^[−+-]?\d[\d.,]*\s*[%‰]?$/u.test(cell.textContent.trim())) cell.classList.add("number");
  }
}

function exactCopy(node,originalSelection) {
  node.oncopy=event=>{
    const selection=document.getSelection();
    if (!event.clipboardData || selection?.rangeCount!==1) return;
    const original=originalSelection(selection.getRangeAt(0));
    if (!original) return;
    event.clipboardData.setData("text/plain",original.quote);
    event.preventDefault();
  };
}

async function project(job,row,body,input,actions) {
  const [api,model]=await Promise.all([import("../answer/answer-NM6U7OPI.js"),import("./evidence-model.js")]);
  if (!job.current()) return;
  const view=await api.projectAnswer(input,row);
  if (!view || !job.current()) return;
  if (view.proof.parent) await model.verifyParents(view,parentOf(row,view.proof.parent));
  model.indexSourceLists(view,input);
  const {proof}=view;
  const current=()=>job.current() && view.isCurrent() && (!proof.origin || proof.origin.currentTurn());
  if (!current()) return;
  proof.currentTurn=current;
  proof.confirmHistory=(messages,selections)=>model.confirmHistory(proof,messages,selections);
  for (const source of proof.sources) {
    for (const link of source.links) {
      if (link.quote && !eligibleQuote(source.info,link.quote)) link.quote=null;
    }
  }
  nameSources(proof.sources);
  proof.record=input.record;
  proof.entries=view.entries;
  proof.row=row;
  proof.paint=(target,entry)=>{
    const valid=()=>current() && (!entry || state.proof===proof && target.isConnected);
    const display=!entry && view.unverified?.length ?
      {...proof,inline:proof.inline.concat(view.unverified).sort((a,b)=>a.from-b.from)} : proof;
    const painted=api.paintAnswer(document,{...view,proof:display},{entry,isCurrent:valid,onCite:(link,button)=>{
      if (button.isConnected && valid()) actions.open(link,button);
    }});
    decorate(painted.fragment,display,entry,actions.preview);
    target.replaceChildren(painted.fragment);
    exactCopy(target,painted.originalSelection);
    painted.ready.then(()=>{
      if (valid()) target.dataset.typeset="ready";
    });
  };
  body.classList.add("md-body","typeset");
  proof.paint(body);
  body.dataset.answerStatus=view.status;
  actions.ready(proof,model.resolveCitations(view.raw,input.hits));
  if (state.stickToBottom) thread.scrollTop=thread.scrollHeight;
  return proof;
}

export function queueAnswer(row,body,source,actions) {
  const {currentUser:user,currentSessionId:sid,sessionChoice:choice,bookSwitchToken:book}=state;
  const {raw,record,run,message,hits,status,meta,warning}=source;
  const turn=record?.turn_id,version=record?.answer_version,rid=run?.rid;
  const job={turn,current:()=>jobs.get(row)===job && row.isConnected && thread.contains(row) &&
    user===state.currentUser && sid===state.currentSessionId && choice===state.sessionChoice &&
    book===state.bookSwitchToken && state.sessionReady && turn===record?.turn_id && version===record?.answer_version &&
    (run ? runs.get(sid)===run && run.ui?.turn===row && run.rid===rid &&
      run.answer===raw && run.evidence===record && run.hits===hits && run.citeWarning===warning :
      message.content===raw && message.meta?.evidence_v1===record &&
      (!message.hits || message.hits===hits || meta.hits_source==="citations" || !Array.isArray(message.hits)))};
  jobs.set(row,job);
  body.textContent=raw;
  const owner=user?.id ?? user?.username;
  const mismatch=!owner || (record?.rid!=null && rid!=null && record.rid!==rid) ||
    (run && (run.parent ?? null)!==(record?.parent_turn_id ?? null)) ||
    (meta?.turn_id!=null && meta.turn_id!==turn) || (meta?.answer_version!=null && meta.answer_version!==version);
  const input={accountId:owner,sid,rid,turnId:mismatch?null:turn,raw,hits,record,status,meta,warning};
  job.done=project(job,row,body,input,actions).catch(()=>{
    if (!job.current()) return;
    body.textContent=raw;
    body.dataset.answerStatus="unavailable";
  });
}
