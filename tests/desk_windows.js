// node tests/desk_browser.js --windows [--conflicts | --geometry | --live]
const assert=require("node:assert/strict");
const packet=require("./desk_record");
const title="滨海资料整理与区域监测点长期观测年度报告（合成对比资料）";
const docs=["东卷","西卷"].map(end=>title+end+".pdf");
const amount="本期金额为12元。另有补充。另有补充。\n含其他费用。";
const west="另一册记录不同。";
const slice=(s,a,b)=>Array.from(s).slice(a,b).join("");
const frame=(key,data)=>"event: "+key+"\ndata: "+(typeof data==="string"?data:JSON.stringify(data))+"\n\n";
let history,hits,sources,reason,release,live;
const reads=[];
const posts=[],unexpected=[];
function seed(text=amount,breaks=[19],quote=slice(text,0,5),claim=quote) {
  const first=packet.source({text,id:"A_001",page:3,doc_id:docs[0]},
    {title,boundary:"page_window",retrieved_text:slice(text,0,9)});
  if (breaks!=="legacy") first.window_breaks=breaks;
  sources=[first,packet.source({text:west,id:"B_001",page:3,doc_id:docs[1]},{title,window_breaks:[]})];
  hits=packet.hits(sources);
  const raw=claim+"[A_001 p.3]，"+west+"[B_001 p.3]。";
  const data=packet.record("root",raw,sources,[[raw,[quote,west]]]);
  history=[{role:"user",content:"两册对照"},{role:"assistant",content:raw,hits,meta:{evidence_v1:data}}];
  reason="";
}
function reply(res,body) {
  posts.push(body);
  if (reason) {
    const headers={"X-FinRAG-Evidence-Error":reason};
    if (reason==="account") Object.assign(headers,{"X-FinRAG-Account-Changed":"1","X-FinRAG-Evidence-Error":"stale"});
    const fail=()=>{res.writeHead(409,headers);res.end('{"detail":"must-not-render"}');};
    if (reason==="late") {
      headers["X-FinRAG-Evidence-Error"]="stale";
      release=fail;
    } else fail();
    return;
  }
  const children=body.selections.length ? body.selections.map(({source_id,quote},i)=>{
    const parent=sources.find(s=>s.id===source_id);
    return {...packet.selected(parent,quote,"A_"+(i+1)),window_breaks:[]};
  }) : sources.toReversed().map(s=>packet.selected(s,s.text));
  const raw="复核。"+children.map(s=>"["+s.id+" p.3]").join(" ");
  const data=packet.record("child",raw,children,[[raw]],body.turn_id);
  data.selections=body.selections;
  const refs=packet.hits(children);
  history.push({role:"user",content:body.question},{role:"assistant",content:raw,hits:refs,meta:{evidence_v1:data}});
  res.writeHead(200,{"Content-Type":"text/event-stream"});
  res.end(frame("sources",refs)+frame("token",raw)+frame("evidence",data)+frame("done","ok"));
}
exports.label="Evidence window coordinates";
exports.fixture=(url,req,res)=>{
  const path=url.pathname,doc=url.searchParams.get("doc_id");
  const json=data=>{res.writeHead(200,{"Content-Type":"application/json"});res.end(JSON.stringify(data));return true;};
  if(path==="/library")return json({books:docs.map(name=>({name,size:1024,suffix:".pdf"}))});
  if(path==="/sessions")return json({sessions:[{session_id:"one",title:"双册",messages:history.length},
    {session_id:"two",title:"另外一轮",messages:0}]});
  if(path==="/sessions/messages")return json({ok:true,messages:url.searchParams.get("session_id")==="one"?history:[]});
  const chunk=doc===docs[0]?slice(sources[0].text,0,9):west;
  if(path==="/book/text")return json({ok:true,doc_id:doc,text:chunk,char_count:Array.from(chunk).length});
  if(path==="/book/locate" && reason==="unavailable")return json({ok:false});
  if(path==="/book/locate")return json({ok:true,doc_id:doc,page:3,chunk_id:url.searchParams.get("chunk_id"),
    span_sha256:require("node:crypto").createHash("sha256").update(chunk).digest("hex"),
    start:0,end:Array.from(chunk).length,char_count:Array.from(chunk).length});
  if(path==="/ask/evidence"){
    assert.equal(req.method,"POST");
    assert.equal(req.headers["x-finrag-account"],encodeURIComponent("林川"));
    let body="";
    req.setEncoding("utf8");
    req.on("data",b=>body+=b);
    req.on("end",()=>reply(res,JSON.parse(body)));
    return true;
  }
  if(path==="/ask"||path==="/tutor") {
    if (!live) unexpected.push(path);
    else {
      reads.push(path);
      history.push(...live);
      const answer=live[1];
      live=null;
      res.writeHead(200,{"Content-Type":"text/event-stream"});
      res.end(frame("sources",hits)+frame("token",answer.content)+
        frame("evidence",answer.meta.evidence_v1)+frame("done","ok"));
      return true;
    }
  }
  return false;
};

function select(start,end) {
  const mark=document.getElementById("evidence-hit");
  function boundary(at) {
    let pos=Array.from(mark.textContent).slice(0,at).join("").length;
    const walk=document.createTreeWalker(mark,NodeFilter.SHOW_TEXT);
    while(walk.nextNode()){
      if (pos<=walk.currentNode.length) return [walk.currentNode,pos];
      pos-=walk.currentNode.length;
    }
    throw Error("out of bounds");
  }
  const s=getSelection(), r=document.createRange();
  r.setStart(...boundary(start));
  r.setEnd(...boundary(end));
  s.removeAllRanges();
  s.addRange(r);
  return r.toString();
}

exports.check=async ctx=>{
  const {load,js,click,until,settle,shot,text}=ctx;
  const q=s=>"document.querySelector("+JSON.stringify(s)+")";
  const prop=(s,k)=>js(q(s)+"."+k);
  const count=()=>js("document.querySelectorAll('#chosen-evidence button').length");
  const open=async(...args)=>{
    seed(...args);
    await load("windows",1440,900);
    await until("!!document.querySelector('.answer-citation')");
    await click("#problem");await text("普通草稿");
    await click(".answer-citation");
    await until("!!document.querySelector('#evidence-hit')");
    assert.equal(await prop("#evidence-hit","textContent"),sources[0].text);
  };
  const pick=async(a,b,valid=true)=>{
    const part=await js("("+select+")("+a+","+b+")");
    assert.equal(part,slice(sources[0].text,a,b));
    await settle();
    assert.equal(await prop("#add-excerpt","disabled"),!valid,"range "+a+".."+b);
    if(valid)await click("#add-excerpt");
  };
  const question=async()=>{
    if (!await js("document.querySelector('#send-followup').offsetWidth")) await click("#ask-proof");
    await text("请复核所选");
  };
  async function send(parts) {
    const before=posts.length;
    await question();
    await click("#send-followup");
    await until("document.querySelectorAll('.assistant-turn .answer-citation').length===4 || "+
      "document.querySelectorAll('.assistant-turn').length===2 && document.querySelectorAll('.answer-citation').length===3");
    assert.equal(posts.length,before+1);
    const body=posts.at(-1);
    assert.deepEqual(body.selections,parts.map(quote=>({source_id:"A_001",quote})));
    assert.equal(body.turn_id,"root");
    assert.equal(body.question,"请复核所选");
    assert(body.rid && body.sid==="one");
    assert.equal(history.length,4);
    assert.equal(await prop("#problem","value"),"普通草稿");
    await load("windows",1440,900);
    await until("document.querySelectorAll('.answer-citation').length==="+(2+(parts.length||2)));
    const expected=parts.length ? parts : [west,amount];
    const selected=history.at(-1).meta.evidence_v1;
    assert.deepEqual(selected.selections,body.selections);
    assert.equal(selected.parent_turn_id,body.turn_id);
    for(const [i,part] of expected.entries()) {
      await js("document.querySelectorAll('.answer-citation')["+(2+i)+"].click()");
      await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(part));
      const broken=!parts.length && i===1;
      assert.equal(await js("!!document.querySelector('#evidence-hit .window-break')"),broken);
    }
    assert.equal(posts.length,before+1);
    assert.equal(history.length,4);
    console.log("review",parts.map(s=>Array.from(s).length),"stored",history.length);
  }
  if (process.argv.includes("--fragments") || process.argv.includes("--bad-window")) {
    const setup=(claim,quote,stream)=>{
      seed(amount,[19],quote,claim);
      if (stream) {
        live=history;
        history=[];
      }
    };
    const tools={open,setup,pick,prop,count,question,amount,posts,unavailable:()=>{reason="unavailable";}};
    const checks=require("./desk_fragments");
    if (process.argv.includes("--fragments")) {
      await checks.phrases(ctx,tools);
      assert.deepEqual(reads,["/ask","/tutor"]);
    } else await checks.breaks(ctx,tools);
    assert.equal(posts.length,0);
    assert.equal(history.length,2);
  } else if (process.argv.includes("--live")) {
    for(const selector of ["#go","#deep-ask"]){
      seed();
      live=history;
      history=[];
      await load("windows",1440,900);
      await until("!document.querySelector('#go').disabled");
      await click("#problem");await text("两册对照");
      if(selector==="#deep-ask") await click(selector);
      await click("#go");
      await until("!!document.querySelector('.answer-citation')");
      await click(".answer-citation");
      await until("!!document.querySelector('#evidence-hit')");
      await pick(14,26,false);
      await click("#proof-more");await click("#add-paragraph");
      assert.equal(await count(),2);
      assert.equal(history.length,2);
      await load("windows",1440,900);
      await until("!!document.querySelector('.answer-citation')");
      await click(".answer-citation");
      await until("!!document.querySelector('#evidence-hit')");
      await pick(14,26,false);
      await click("#proof-more");await click("#add-paragraph");
      assert.equal(await count(),2);
      history[1].meta.evidence_v1.sources[0].window_breaks=[];
      await question();
      await click("#send-followup");
      await until("document.body.innerText.includes('资料已变化')");
      assert.equal(await prop("#problem","value"),"请复核所选");
      assert.equal(history.length,2);
    }
    assert.deepEqual(reads,["/ask","/tutor"]);
    assert.equal(posts.length,0);
  } else if (process.argv.includes("--geometry")) {
    await open();
    await geometry(ctx);
  } else if (process.argv.includes("--conflicts")) {
    for (const [code,hint] of [["discontinuous","分段"],["ambiguous","重选"],["stale","重问"]]){
      await open(amount,"legacy");
      await pick(0,9);
      await question();
      reason=code;
      const before=posts.length;
      await click("#send-followup");
      await until(q("#proof-hint")+".textContent.includes('"+hint+"')");
      assert.equal(await js("document.activeElement.id"),"problem");
      assert.equal(await prop("#problem","value"),"请复核所选");
      assert.equal(await count(),1);
      assert.equal(history.length,2);
      assert(!await js("document.body.innerText.includes('must-not-render')"));
      await shot(code);
      await click("#chosen-evidence button");
      assert.equal(await count(),0);
      await click("#cancel-follow");
      assert.equal(await prop("#problem","value"),"普通草稿");
      assert.equal(posts.length,before+1);
    }
    await open();
    await question();
    reason="late";
    await click("#send-followup");
    await until("!"+q("#send-followup")+".hidden");
    assert(release);
    await click("#close-proof");
    await click(".session-item:not(.active)");
    await until("!document.querySelector('.assistant-turn')");
    release();
    await until("performance.getEntriesByType('resource').some(e=>e.name.endsWith('/ask/evidence'))");
    await settle();
    assert(!await js("document.body.innerText.includes('重问')"));
    await click(".session-item:not(.active)");
    await until("!!document.querySelector('.answer-citation')");
    await open();
    await pick(0,9);await question();
    reason="account";
    await click("#send-followup");
    await until("!!document.querySelector('.auth-gate.open')");
    assert.equal(await prop("#problem","value"),"");
    assert.equal(await count(),0);
    assert(!await js("document.body.innerText.includes('重问')"));
    assert.equal(posts.length,5);
  } else {
    await open();
    await pick(14,26,false);
    assert.equal(await count(),0);
    assert.match(await prop("#proof-hint","textContent"),/分段/);
    assert.equal(await js("document.querySelectorAll('#evidence-hit .window-break').length"),1);
    await shot("boundary");
    await pick(0,9);await pick(20,26);
    await send([slice(amount,0,9),slice(amount,20)]);
    await open();
    await click("#proof-more");await click("#add-paragraph");await click("#proof-more");await click("#add-paragraph");
    assert.equal(await count(),2);
    await send([slice(amount,0,19),slice(amount,20)]);
    await open();
    await send([]);
    const lf="甲".repeat(520)+"🧭e\u0301"+"东".repeat(77)+"\n"+"西".repeat(79)+"。尾";
    await open(lf,[]);
    await pick(520,681);
    await send([slice(lf,520,681)]);
    const multi="🧭e\u0301前段。\n\n第二段。";
    await open(multi,[6,7]);
    await pick(3,10,false);
    await pick(0,6);
    await click("#proof-more");await click("#add-paragraph");
    await send([slice(multi,0,6),slice(multi,8)]);
    await open(amount,"legacy");
    assert(await prop("#add-paragraph","disabled"));
    await pick(0,26,false);
    await pick(0,9);
    await send([slice(amount,0,9)]);
    for(const invalid of [[4],[19,19],[-1],[20,19],[26],[1.5],null,["19"]]){
      await open(amount,invalid);
      assert(await prop("#add-paragraph","disabled"));
      await pick(0,9,false);
      assert.equal(await count(),0);
    }
    const many=Array.from({length:13},(_,i)=>String.fromCharCode(65+i)+"段。").join("\n");
    await open(many,Array.from({length:12},(_,i)=>4*i+3));
    await click("#proof-more");await click("#add-paragraph");
    assert.equal(await count(),0);
    assert.match(await prop("#proof-hint","textContent"),/12/);
    await open(amount,[19],slice(amount,14,26));
    assert.equal(await js("document.querySelectorAll('#evidence-hit mark').length"),0);
    await pick(14,26,false);
    await open("同文。\n同文。",[3],"同文。");
    assert(await prop("#add-paragraph","disabled"));
    assert.equal(posts.length,6);
  }
  assert.deepEqual(unexpected,[]);
  console.log("Window checks",posts.length,"requests, no other asks");
};

async function geometry({click,js,press,size,shot,settle,drag,send,until}) {
  await click("#relation-toggle");
  const reader=await js("document.querySelector('#reader-body').scrollTop");
  await drag("right",60);
  await click(".relation-head button[title=放大]");
  await click(".relation-head button[title=复位]");
  assert.equal(await js("document.querySelector('#reader-body').scrollTop"),reader);
  await click("#type-settings");await click("input[name=theme][value=night]");await press("Escape");
  for (const width of [320,390]) {
    await size(width,width===320?700:844);
    await click(".mobile-tabs [data-go=sources]");
    await settle();
    for(const mode of ["graph","list"]) {
      const i=mode==="graph"?0:1;
      await js("document.querySelectorAll('.source-node')["+i+"].focus()");
      for(const type of ["rawKeyDown","char","keyUp"]) {
        await send("Input.dispatchKeyEvent",{type,key:"Enter",code:"Enter",windowsVirtualKeyCode:13,
          text:type==="char"?"\r":""});
      }
      await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(sources[i].text));
      assert.equal(await js("document.querySelector('.source-node[aria-pressed=true]').dataset.source"),String(i));
      const result=await js('('+measure+')()');
      console.log(width,mode,result);
      assert.equal(result.overflow,0);
      assert(result.buttons.every(Boolean));
      assert(result.node && result.lines>=3);
      assert(result.full);
      await shot(mode+width);
      await click("#evidence-meta summary");
      assert((await js("document.querySelector('#evidence-meta details[open]').innerText")).includes(docs[i]));
      await click("#evidence-meta summary");
      assert.equal(await js("document.querySelector('#problem').value"),"普通草稿");
      await click(".relation-head button");
    }
  }
}

function measure(){
  const q=s=>document.querySelector(s);
  const body=q("#evidence-body"), css=getComputedStyle(body);
  const box=body.getBoundingClientRect(), panel=q("#sources").getBoundingClientRect();
  const usable=Math.min(panel.bottom,box.bottom,q("#evidence-actions").getBoundingClientRect().top)-
    Math.max(panel.top,box.top);
  const node=q(".source-node[aria-pressed=true]").getBoundingClientRect();
  const view=q(".relation-viewport").getBoundingClientRect();
  return {
    overflow:document.documentElement.scrollWidth-innerWidth,
    node:node.top>=view.top-1 && node.bottom<=view.bottom+1,
    lines:(usable-parseFloat(css.paddingTop)-parseFloat(css.paddingBottom))/parseFloat(css.lineHeight),
    full:[...document.querySelectorAll(".source-node")].every((n,i)=>n.title.includes(["东卷.pdf","西卷.pdf"][i])),
    buttons:["#challenge","#ask-proof","#add-paragraph"].map(s=>{
      const el=q(s), r=el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
    })
  };
}
