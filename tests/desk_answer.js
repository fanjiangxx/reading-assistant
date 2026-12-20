// node tests/desk_browser.js --answer [--missing-entry | --missing-math | --late]
const {createHash}=require("node:crypto");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const hash=s=>createHash("sha256").update(s).digest("hex");
const length=s=>Array.from(s).length;
const missing=process.argv.includes("--missing-entry")?"entry":process.argv.includes("--missing-math")?"math":"";
const delay=process.argv.includes("--late");
const docs=["东岸记录（第一卷）.pdf","西岸记录（第二卷）.pdf"];
const hits=docs.map((doc_id,i)=>({doc_id,id:"part_"+i,page:3,text:"🧭说明。"+(i?"西岸乙":"东岸甲")+"。"}));
const sources=hits.map(h=>({...h,title:h.doc_id,chunk_id:h.id,version:hash(h.text),chunk_version:hash(h.text),
  start:0,end:length(h.text),retrieved:true,provided:true,cited:true,origin:"search",boundary:"chunk"}));
const a="[part_0 p.3]",b="[part_1 p.3]";
const intro="🧭e\u0301开始    中间      结尾";
const row="| 东岸甲"+a+" | 1234567890.005 | 西岸乙"+b+" |";
const tail="甲".repeat(937)+a;
const code="同号仅作演示 \x60"+b+"\x60";
const raw=[intro,"","| 分项 | 金额 | 另册 |","|---|---:|---|",row,tail,"",code,"",
  "\\[part_0 p.3]","","[伪链接 "+b+"](https://example.invalid)","",
  "$$","\\frac{2}{3}+\\sqrt{5}","$$"].join("\n");
function claim(text,index,ids) {
  const start=length(raw.slice(0,raw.indexOf(text)));
  return {id:"c"+index,start,end:start+length(text),text,refs:ids.map(i=>({
    source_id:hits[i].id,label:i?b:a,quote:i?"西岸乙":"东岸甲",start:4,end:7,support:true}))};
}
const record={version:1,answer_version:hash(raw),turn_id:"root",sources,
  claims:[claim(row,1,[0,1]),claim(tail,2,[0]),claim(code,3,[1])]};
const initial={role:"assistant",content:raw,hits,meta:{evidence_v1:record}};
const history=[{role:"user",content:"对照两册"},initial];
const locates=[],calls=[],assets=[];
let release,answer,revoked=false;
let reads=0;
exports.label="Answer integration";
exports.fixture=(url,req,res)=>{
  const path=url.pathname, doc=url.searchParams.get("doc_id");
  const json=data=>{res.writeHead(200,{"Content-Type":"application/json"});res.end(JSON.stringify(data));return true;};
  if(path.startsWith("/static/answer/")){
    const m=JSON.parse(fs.readFileSync("static/answer/manifest.json"));
    const file=path.slice("/static/answer/".length);
    assert(Object.hasOwn(m.files,file));
    assets.push(file);
    if(file===m[missing]){res.writeHead(404);res.end();return true;}
    if(delay && file===m.math){
      release=()=>{res.writeHead(200,{"Content-Type":"text/javascript"});res.end(fs.readFileSync(path.slice(1)));};
      return true;
    }
  }
  if(path==="/library")return json({books:docs.map(name=>({name,size:1024,suffix:".pdf"}))});
  if(path==="/sessions")return json({sessions:[{session_id:"one",title:"双册",messages:history.length},
    {session_id:"two",title:"留空",messages:0}]});
  if(path==="/sessions/messages"){
    reads++;
    const records=structuredClone(history);
    if(revoked)records.at(-1).meta.evidence_v1.sources[1].provided=false;
    return json({ok:true,messages:url.searchParams.get("session_id")==="one"?records:[]});
  }
  if(path==="/ask/evidence"){
    calls.push(path);
    res.writeHead(409);res.end();return true;
  }
  const hit=hits.find(h=>h.doc_id===doc);
  if(path==="/book/text")return json({ok:true,doc_id:doc,text:hit.text,char_count:length(hit.text)});
  if(path==="/book/locate"){
    const chunk_id=url.searchParams.get("chunk_id");
    locates.push([doc,chunk_id]);
    return json({ok:true,doc_id:doc,page:3,chunk_id,span_sha256:hash(hit.text),start:0,end:length(hit.text),char_count:length(hit.text)});
  }
  if(["/ask","/tutor","/ask/evidence"].includes(path))calls.push(path);
  if(path==="/tutor" && answer) {
    const frame=(name,data)=>"event: "+name+"\ndata: "+(typeof data==="string"?data:JSON.stringify(data))+"\n\n";
    res.writeHead(200,{"Content-Type":"text/event-stream"});
    res.end(frame("sources",answer.hits)+frame("phase",{phase:"answering"})+frame("token",answer.content)+
      (answer.record?frame("evidence",answer.record):frame("cite_warning",{count:1,cites:["[A_001 p.3]"]}))+frame("done","ok"));
    return true;
  }
  return false;
};

exports.check=async({load,until,js,click,text,press,size,shot,settle,send})=>{
  const enter=async()=>{
    for (const type of ["rawKeyDown","char","keyUp"]) {
      await send("Input.dispatchKeyEvent",{type,key:"Enter",code:"Enter",windowsVirtualKeyCode:13,text:type==="char"?"\r":""});
    }
    await settle();
  };
  const loadDesk=async()=>{await load("answer",1440,920);await until("!!document.querySelector('.assistant-turn')");};
  const count=selector=>js("document.querySelectorAll("+JSON.stringify(selector)+").length");
  if(process.argv.includes("--references")){
    // Restored answers can include a source list but no sentence-level attribution.
    const content="两岸的记录都提到了这座桥。\n\n来源：**"+b+"** / "+a+"\n\n`"+a+"`\n\n[part_1 p.9]";
    const saved={...record,answer_version:hash(content),claims:[],
      sources:sources.map(s=>({...s,cited:false}))};
    history[1]={...initial,content,meta:{evidence_v1:saved}};
    await loadDesk();
    await until("!!document.querySelector('[data-typeset=ready]')");
    assert.equal(await count(".answer-citation"),2);
    assert.equal(await count(".cite-unverified"),1);
    assert.equal(await js("document.querySelector('.cite-unverified').textContent"),"出处未核实");
    assert.equal(await js("document.querySelector('.assistant-turn code').textContent"),a);
    assert.equal(await count(".answer-citation[data-claim-id]"),0);
    assert.equal(await js("document.querySelector('.cite').textContent"),"2");
    await js("document.querySelector('.cite').focus()");
    await enter();
    await until("!!document.querySelector('#evidence-hit')");
    assert.deepEqual(locates,[[docs[1],hits[1].id]]);
    assert.equal(await js("document.querySelector('#relation-status').textContent"),"");
    await shot("refs");
    await click("#close-proof");
    await click(".explore-turn");
    await until("!!document.querySelector('#evidence-hit')");
    assert.deepEqual(locates.at(-1),[docs[1],hits[1].id]);
    await size(320,760);
    await shot("refs-narrow");
    assert(await js("document.documentElement.scrollWidth<=innerWidth"));
    saved.sources[1].provided=false;
    await loadDesk();
    await until("!!document.querySelector('[data-typeset=ready]')");
    assert.equal(await count(".cite"),1);
    assert.equal(await js("document.querySelector('.cite').textContent"),"1");
    assert(!calls.length);
    return;
  }
  if(process.argv.includes("--backfill")){
    await backfill({load,click,text,until,js,count});
    return;
  }
  if(process.argv.includes("--titles")){
    for(const source of sources) source.title="沿岸记录";
    await loadDesk();
    await until("!!document.querySelector('.cite')");
    for(let i=0;i<2;i++){
      const selector=".cite[data-cite-id=part_"+i+"]";
      await js("document.querySelector('"+selector+"').focus()");
      await until("!document.querySelector('#cite-preview').hidden");
      assert((await js("document.querySelector('#cite-preview strong').textContent")).includes(docs[i]));
      await enter();
      await until("!!document.querySelector('#evidence-hit')");
      assert((await js("document.querySelector('#evidence-meta').textContent")).includes(docs[i]));
      assert((await js("document.querySelector('.hit.active button').ariaLabel")).includes(docs[i]));
      await click("#close-proof");
    }
    assert.deepEqual(locates,docs.map((doc,i)=>[doc,hits[i].id]));
    assert(!calls.length);
    return;
  }
  if(process.argv.includes("--broken")){
    const assistant={role:"assistant",content:"旧记录"+a,hits};
    history.length=0;
    history.push({...assistant,meta:{stopped:true}}, {...assistant,meta:{evidence_v1:{version:1}}},
      {...initial,meta:{evidence_v1:{...record,turn_id:"late",answer_version:"a".repeat(64)}}});
    await loadDesk();
    await until("!!document.querySelector('[data-typeset=ready]')");
    assert.equal(await count(".cite,.explore-turn,.hit button:not(:disabled)"),0);
    assert.equal(await count(".assistant-turn"),3);
    assert(!calls.length && !locates.length);
    return;
  }
  if(process.argv.includes("--late-parse")){
    await send("Page.addScriptToEvaluateOnNewDocument",{source:`
      const digest=crypto.subtle.digest.bind(crypto.subtle);
      crypto.subtle.digest=(name,data)=>new TextDecoder().decode(data)===${JSON.stringify(raw)} ?
        new Promise(resolve=>window.finish=()=>resolve(digest(name,data))) : digest(name,data);
    `});
    await loadDesk();
    await until("!!window.finish");
    await js("window.row=document.querySelector('.assistant-turn')");
    await click(".session-item:not(.active)");
    await until("!row.isConnected");
    await js("finish()");
    await settle();
    assert.equal(await count(".cite,.answer-table,.explore-turn"),0);
    assert.equal(await js("row.querySelectorAll('.cite,.answer-table,.explore-turn').length"),0);
    assert(!calls.length && !locates.length);
    return;
  }
  await loadDesk();
  if(missing==="entry"){
    await until("!!document.querySelector('[data-answer-status=unavailable]')");
    assert.equal(await js("document.querySelector('.assistant-turn .body').textContent"),raw);
    assert.equal(await count(".cite"),0);
    assert.equal(await count(".hit"),2);
    assert.deepEqual(calls,[]);
    return;
  }
  await until("!!document.querySelector('.answer-table')");
  const n=await js("[document.querySelectorAll('.cite').length,document.querySelectorAll('.answer-table th').length,document.querySelectorAll('#assistant textarea').length]");
  console.log("table, anchors, composer",n);
  assert.deepEqual(n,[3,3,1]);
  if(delay){
    assert(release);
    await js("window.old=document.querySelector('.assistant-turn');window.stale=old.querySelector('.cite')");
    await click(".session-item:not(.active)");
    await until("!old.isConnected");
    release();
    await js("stale.click()");
    await settle();
    assert.equal(await count(".cite,math"),0);
    assert.equal(await js("old.querySelectorAll('math').length"),0);
    assert.deepEqual(locates,[]);
    return;
  }
  if(missing==="math"){
    await until("!!document.querySelector('[data-typeset=ready]')");
    assert.equal(await count("math"),0);
    assert((await js("document.querySelector('.answer-math-block').textContent")).includes("\\frac"));
  } else await until("!!document.querySelector('math mfrac')");
  await click("#problem");await text("我的普通问题");
  await click("td:nth-child(3) .cite");
  await until("document.querySelector('#evidence-hit mark')?.textContent==='西岸乙'");
  assert.deepEqual(locates,[[docs[1],hits[1].id]]);
  await click("#proof-more");await click("#add-paragraph");await click("#ask-proof");
  await text("复核");
  const before=reads;
  revoked=true;
  await click("#send-followup");
  await until("!document.querySelector('#go').disabled");
  assert.equal(reads,before+1);
  assert.deepEqual(calls,[],"do not send after source permissions changed");
  revoked=false;
  assert.equal(await js("document.querySelector('#problem').value"),"复核");
  await click("#ask-proof");
  assert.equal(await js("document.querySelector('#problem').value"),"我的普通问题");
  await click("#relation-toggle");
  await until("!!document.querySelector('.relation-map path')");
  await click(".relation-head [aria-label=放大]");
  const prop=name=>js("document.querySelector('.relation-viewport')."+name);
  assert(await prop("scrollWidth")>await prop("clientWidth"));
  const at=await js("(()=>{const r=document.querySelector('.claim-node').getBoundingClientRect(),"+
    "v=document.querySelector('.relation-viewport').getBoundingClientRect();return {x:r.right+4,y:v.top+v.height/2}})()");
  for(const type of ["mousePressed","mouseMoved","mouseReleased"]) {
    await send("Input.dispatchMouseEvent",{type,x:at.x-(type==="mousePressed"?0:35),y:at.y,
      button:"left",buttons:type==="mouseReleased"?0:1,clickCount:1});
  }
  await settle();
  assert(await prop("scrollLeft")>0);
  await prop("focus()");
  await press("-","Minus");
  assert.equal(await js("document.querySelector('.relation-map').style.zoom"),"1");
  await click(".relation-head [aria-label=复位]");
  assert.equal(await prop("scrollLeft"),0);
  await click(".claim-node");
  await until("!!document.querySelector('#relations .answer-table th')");
  assert.equal(await count("#relations .answer-table tbody tr"),1);
  await shot("graph");
  await click(".relation-head button");
  assert.equal(await count(".relation-list [data-source]"),3);
  await js("document.querySelector('.relation-list .source-node:last-child').focus()");
  await enter();
  await until("document.querySelector('#evidence-hit mark')?.textContent==='西岸乙'");
  await click("#close-proof");
  const clip=await js("(()=>{let n=document.querySelector('.assistant-turn p').firstChild,r=document.createRange(),s=getSelection();r.selectNodeContents(n);s.removeAllRanges();s.addRange(r);let e=new ClipboardEvent('copy',{clipboardData:new DataTransfer(),bubbles:true,cancelable:true});n.parentNode.dispatchEvent(e);return e.clipboardData.getData('text/plain')})()");
  assert.equal(clip,intro);
  await js("getSelection().removeAllRanges()");
  await send("Emulation.setPageScaleFactor",{pageScaleFactor:1.3});
  await settle();
  assert(await js("visualViewport.scale>1.2 && document.documentElement.scrollWidth===innerWidth"));
  await send("Emulation.setPageScaleFactor",{pageScaleFactor:1});
  await loadDesk();
  await until("!!document.querySelector('.answer-table')");
  for(const w of [1440,390,320]){
    await size(w,w===320?700:842);
    if(w!==1440)await click(".mobile-tabs [data-go=chat]");
    const bounds=await js("(()=>{const t=document.querySelector('.answer-table');return [document.documentElement.scrollWidth,document.querySelector('#thread').scrollWidth-document.querySelector('#thread').clientWidth,Array.from(t.querySelectorAll('th'),c=>c.offsetWidth),t.scrollWidth,t.clientWidth]})()");
    console.log(w,bounds);
    assert.equal(bounds[0],w);assert(bounds[1]<=1);
    assert(bounds[2].every(n=>n>=72));
    assert(await js("(()=>{let r=document.createRange();r.selectNodeContents(document.querySelector('td:nth-child(2)'));return r.getClientRects().length===1})()"));
    if(w===320)assert(bounds[3]>bounds[4]);
    await js("document.querySelector('.answer-table').scrollIntoView({block:'start'})");
    await shot("table"+w);
  }
  assert.deepEqual(calls,[]);
  console.log("assets",assets,"model calls",calls.length);
};

async function backfill({load,click,text,until,js,count}){
  const content="本期金额为12元 [A_001 p.3]。",packet=require("./desk_record");
  const found=hits.map((h,i)=>({...h,id:i?"B_001":"A_001"}));
  const record=packet.record("positive",content,found.map(h=>packet.source(h)),[[content]]);
  for(const real of [false,true]){
    history.length=0;
    answer={content,hits:real?found:[],record:real?record:null};
    await load("answer",1280,880);
    await click("#problem");await text("核金额");await click("#deep-ask");await click("#go");
    await until("document.querySelector('.answer') && !document.querySelector('#go').disabled");
    const inspect=async stage=>{
      if(real)await until("!!document.querySelector('.cite')");
      else await until("!!document.querySelector('.cite-warning')");
      const values=await Promise.all([".hit",".cite",".explore-turn","#relations path"].map(count));
      console.log("tutor",real?5:4,stage,values);
      assert.deepEqual(values,real?[2,1,1,0]:[0,0,0,0]);
      if(real){
        await click(".cite");
        await until("!!document.querySelector('#evidence-hit')");
        await click("#relation-toggle");
        await until("document.querySelectorAll('#relations path').length===1");
        await click("#close-proof");
      } else {
        const n=locates.length;
        await click(".cite-invalid");
        await click("#assistant [data-go=sources]");
        assert(!await count(".hit, #evidence-hit"));
        assert(await js("document.querySelector('#evidence-actions').hidden && document.querySelector('#relation-toggle').hidden"));
        assert.equal(locates.length,n);
      }
    };
    await inspect("SSE");
    const meta=real?{cite_ok:true,evidence_v1:record}:{cite_ok:false,hits_source:"citations",unknown:1};
    history.push({role:"user",content:"核金额"},{role:"assistant",content,meta,hits:real?found:found.slice(0,1)});
    await load("answer",1280,880);
    await inspect("history");
  }
  assert.deepEqual(calls,["/tutor","/tutor"]);
  assert.deepEqual(locates,[[docs[0],"A_001"],[docs[0],"A_001"]]);
}
