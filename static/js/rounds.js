const validId=id=>typeof id==="string" && id.length>0 && id===id.trim();
const has=(obj,key)=>obj!=null && Object.hasOwn(obj,key);

function unique(index,key,value) {
  if (validId(key)) index.set(key,index.has(key)?null:value);
}

export async function answerDigest(text) {
  if (typeof text!=="string") return null;
  try {
    const bytes=new TextEncoder().encode(text);
    const hash=await crypto.subtle.digest("SHA-256",bytes);
    return Array.from(new Uint8Array(hash),n=>n.toString(16).padStart(2,"0")).join("");
  } catch {
    return null;
  }
}

function samePicks(left,right) {
  return Array.isArray(left) && Array.isArray(right) && left.length===right.length &&
    left.every((item,i)=>validId(item?.source_id) && item.source_id===right[i]?.source_id &&
      typeof item.quote==="string" && item.quote===right[i]?.quote);
}

function matches(graph,meta,version) {
  if (has(graph,"question_id") && graph.question_id!==meta?.question_id) return false;
  if (has(meta,"answer_version") && (!version || version!==meta.answer_version)) return false;
  if (has(meta,"turn_id") && meta.turn_id!==graph?.turn_id) return false;
  return !graph || validId(graph.turn_id) && version && graph.answer_version===version;
}

export async function projectRounds(messages) {
  const questions=new Map(), answers=new Map(), turns=new Map();
  let number=0;
  const rows=messages.map((message,index)=>{
    const {role,meta,content}=message;
    const id=meta?.question_id, graph=meta?.evidence_v1;
    const row={index,id,graph,message,legacy:!has(meta,"question_id")};
    if (role==="user") {
      row.number=++number;
      unique(questions,id,row);
    } else {
      unique(answers,id,row);
      unique(turns,graph?.turn_id,row);
      if (graph || has(meta,"answer_version")) row.digest=answerDigest(content);
    }
    return row;
  });
  for (const row of rows) {
    const {message,id,graph,legacy,index}=row;
    if (message.role!=="assistant") continue;
    const q=questions.get(id);
    const parent=graph?.parent_turn_id;
    const prior=turns.get(parent);
    const validParent=!has(graph,"parent_turn_id") || prior && !prior.blocked && prior.index<index;
    const version=await row.digest;
    const validGraph=(!graph || turns.get(graph.turn_id)===row) &&
      matches(graph,message.meta,version) && validParent;
    const question=q?.message;
    const paired=q && q.index<index && answers.get(id)===row && question.content?.trim() &&
      (!parent || prior && prior.index<q.index && samePicks(question.meta.selections,graph.selections)) &&
      (question.meta.parent_turn_id??null)===(parent??null);
    const hasAnswer=typeof message.content==="string" && storedText(message.content).length>0;
    row.blocked=!hasAnswer || !validGraph || (legacy ? has(message.meta,"actions_v1") : !paired);
    if (!legacy && !row.blocked) {
      row.round={id,question:question.content,...(question.meta.passage_v1 && {passage:question.meta.passage_v1}),number:q.number,actions:actionLines(message.meta.actions_v1)};
    }
  }
  return rows;
}

export function sameRound(a,b) {
  return !a && !b || !!a && !!b && a.id===b.id && a.question===b.question;
}

function unused(run,id,turn) {
  return !(run.base||[]).some(m=>m.meta?.question_id===id ||
    turn && m.meta?.evidence_v1?.turn_id===turn);
}

export function observeTurn(run,kind,body) {
  if (has(run,kind) || !validId(body?.question_id) ||
      body.rid!=null && body.rid!==run.rid || body.session_id!=null && body.session_id!==run.sid ||
      kind==="receipt" && !run.turn || run.turn && body.question_id!==run.turn.question_id)
    run.invalidRound=true;
  run[kind]=body;
}

function matchesRun(run,graph,identity,version) {
  return matches(graph,identity,version) &&
    (graph?.rid==null || graph.rid===run.rid) &&
    (graph?.parent_turn_id??null)===(run.parent??null) &&
    (!run.parent || samePicks(run.reviewPicks,graph.selections));
}

async function parentAvailable(run) {
  if (!run.parent) return true;
  const base=run.base?.rounds ?? await projectRounds(run.base || []);
  return base.some(r=>r.message.role==="assistant" && !r.blocked && r.graph?.turn_id===run.parent);
}

export function storedText(raw) {
  const space=/[\p{White_Space}\u001c-\u001f]/u;
  let start=0, end=raw.length;
  while (start<end && space.test(raw[start])) start++;
  while (start<end && space.test(raw[end-1])) end--;
  return raw.slice(start,end);
}

export async function receivedRound(run) {
  const {turn,receipt,evidence:graph}=run;
  const id=turn?.question_id;
  if (run.invalidRound || !id || id!==receipt?.question_id ||
      !unused(run,id,graph?.turn_id) || !await parentAvailable(run) ||
      graph && receipt.turn_id!==graph.turn_id ||
      has(receipt,"turn_id") && !graph ||
      run.committed && (run.stopId!==id || run.digest!==receipt.answer_version)) return null;
  // 231 stores Python str.strip() while retaining the original token text on screen.
  const stored=storedText(run.answer);
  const version=await answerDigest(stored);
  if (!stored || !version || receipt.answer_version!==version || !matchesRun(run,graph,receipt,version)) return null;
  return {id,question:run.question,...(run.passage && {passage:run.passage}),actions:actionLines(receipt.actions_v1)};
}

export async function finishedRound(run,messages) {
  const {receipt,turn}=run;
  const fromReceipt=run.disconnected && !run.committed && turn && receipt;
  const id=fromReceipt ? receipt.question_id : run.stopId;
  const digest=fromReceipt ? receipt.answer_version : run.digest;
  if (!validId(id) || !digest || run.invalidRound || turn && turn.question_id!==id ||
      receipt && (receipt.question_id!==id || receipt.answer_version!==digest)) return null;
  const rows=await projectRounds(messages);
  const row=rows.find(r=>r.round?.id===id);
  if (!row || row.round.question!==run.question || !unused(run,id,row.graph?.turn_id)) return null;
  const {graph,message}=row;
  const identity={question_id:id,turn_id:graph?.turn_id};
  if (message.meta.interrupted || message.meta.stopped ||
      receipt && receipt.turn_id!==identity.turn_id ||
      !matchesRun(run,graph,identity,digest) ||
      run.evidence && !matchesRun(run,run.evidence,identity,digest) ||
      !await parentAvailable(run) ||
      await answerDigest(message.content)!==digest) return null;
  if (receipt && !sameActions(row.round.actions,actionLines(receipt.actions_v1))) {
    row.round.actions=null;
  }
  return row;
}

function sameActions(left,right) {
  return left===right || left && right && left.length===right.length && left.every(({action,status},i)=>
    action===right[i].action && status===right[i].status);
}

const activities={
  search:{requested:"查阅资料",returned:"找到相关段落",empty:"未找到相关段落",unknown:"查阅结果待确认"},
  open:{requested:"核对原文",opened:"已打开原文",unavailable:"原文暂不可用",unknown:"原文状态待确认"},
  review:{selected:"复核选文"}
};

// Only public, known operations belong in the reading view. Never render tool arguments.
export function progressLabel(step) {
  const call=step.type==="tool_call";
  if (step.name==="search_book") {
    if (call) return activities.search.requested;
    if (step.label==="没有找到片段") return activities.search.empty;
    return step.label==="检索返回片段" ? activities.search.returned : "";
  }
  if (step.name==="open_passage") {
    if (call) return activities.open.requested;
    return step.label==="已打开原文" ? activities.open.opened : step.label==="未打开原文" ? activities.open.unavailable : "";
  }
  if (step.name==="list_notes" && call) return "查看笔记";
  if (step.name==="save_note" && call) return "保存笔记";
  if (step.name==="quiz_or_feynman" && call) return "整理要点";
  return "";
}

function actionLines(log) {
  const {items,truncated}=log ?? {};
  if (!Array.isArray(items) || !items.length || items.length>24 ||
      typeof truncated!=="boolean" || truncated && items.length!==24) return null;
  const lines=[];
  for (const item of items) {
    const {action,status}=item ?? {};
    if (typeof action!=="string" || !has(activities,action) ||
        typeof status!=="string" || !has(activities[action],status)) return null;
    lines.push({action,status,text:activities[action][status]});
  }
  if (truncated) lines.push({action:"notice",text:"仅显示前 24 项"});
  return lines;
}
