const assert = require("node:assert/strict");

const A="流域观察.pdf", B="沿岸年鉴.pdf";
const hits=[
  {id:"s0",doc_id:A,page:7,text:"样点设在北岸。春季记录了 36 次通行。观测期为三个月。"},
  {id:"s1",doc_id:B,page:7,text:"渡船只在晴天开行。春季共开行 28 次。"},
  {id:"s2",doc_id:A,page:8,text:"水位回升。水位回升。"}
];
const first="春天有多少次通行？";
const second="这两个数字是否矛盾？";
const packet=require("./desk_record");
const answer="北岸记录为 36 次，渡船为 28 次。春季记录了 36 次通行。[s0 p.7] 春季共开行 28 次。[s1 p.7]\n\n两者统计范围不同，后者只计算晴天。渡船只在晴天开行。[s1 p.7]";
const sources=hits.map((h,i)=>packet.source(h,{retrieved:i!==2?true:null,provided:i!==2,cited:i!==2}));
const [p1,p2]=answer.split("\n\n");
const record=packet.record("turn-2",answer,sources,[
  [p1,["春季记录了 36 次通行。","春季共开行 28 次。"]],[p2,[null,"渡船只在晴天开行。"]]
]);
const claims=record.claims;
const priorText="北岸春季记录了 36 次通行。[s0 p.7]";
const history=[{role:"user",content:first},{role:"assistant",content:priorText,hits:[hits[0]],
  meta:{evidence_v1:packet.record("turn-1",priorText,[sources[0]],[[priorText,[claims[0].refs[0].quote]]])}}];
const posted=[],located=[];
let stream, failure=0;
function frame(name,data) {
  const value=typeof data==="string"?data:JSON.stringify(data);
  return "event: "+name+"\n"+value.split("\n").map(s=>"data: "+s+"\n").join("")+"\n";
}
exports.label="Explore";
exports.fixture=(url,req,res)=>{
  const path=url.pathname, doc=url.searchParams.get("doc_id");
  const json=(body,status=200)=>{
    res.writeHead(status,{"Content-Type":"application/json"});
    res.end(JSON.stringify(body));
    return true;
  };
  if(path==="/library")return json({books:[B,A].map(name=>({name,suffix:".pdf",size:3120}))});
  if(path==="/sessions")return json({sessions:[{session_id:"one",messages:history.length,title:first}]});
  if(path==="/sessions/messages")return json({messages:history,ok:true});
  const body="北岸行记\n\n"+("三月，河面渐宽，船只陆续从上游驶来。早班渡船会在日出前靠岸。\n\n").repeat(9)+
    hits.filter(h=>h.doc_id===doc).map(h=>h.text).join("\n\n")+"\n\n"+("沿河两岸的村落有不同的渡运习惯。\n\n").repeat(25);
  if(path==="/book/text")return json({text:body,char_count:body.length,ok:true});
  if(path==="/book/locate") {
    const id=url.searchParams.get("chunk_id");
    const h=hits.concat(exports.extraChunks || []).find(h=>h.id===id&&h.doc_id===doc);
    located.push([doc,id]);
    if(!h)return json({ok:false});
    const start=body.indexOf(h.text);
    return json({ok:true,doc_id:doc,chunk_id:id,page:h.page,start,end:start+h.text.length,
      char_count:body.length,span_sha256:require("node:crypto").createHash("sha256").update(h.text).digest("hex")});
  }
  if(path==="/ask"||path==="/tutor"){
    stream=res;
    res.writeHead(200,{"Content-Type":"text/event-stream"});
    res.write(frame("sources",hits)+frame("phase",{phase:"answering"})+frame("token",answer));
    return true;
  }
  if(path==="/ask/evidence"){
    let raw="";
    req.on("data",s=>raw+=s);
    req.on("end",()=>{
      const item=JSON.parse(raw);
      posted.push({item,method:req.method,search:url.search,account:req.headers["x-finrag-account"]});
      if(failure) {
        if(failure===401)res.setHeader("X-FinRAG-Account-Changed","1");
        return json({detail:"unsafe-upstream"},failure===401?409:failure);
      }
      const selected=item.selections.map(s=>packet.selected(sources.find(h=>h.id===s.source_id),s.quote));
      const reply="保留原判断。"+selected.map(h=>"["+h.id+" p."+h.page+"]").join(" ");
      const data=packet.record("turn-"+(posted.length+2),reply,selected,[[reply]],item.turn_id);
      const reviewHits=packet.hits(selected);
      history.push({role:"user",content:item.question},{role:"assistant",content:reply,hits:reviewHits,meta:{evidence_v1:data}});
      res.writeHead(200,{"Content-Type":"text/event-stream"});
      res.end(frame("sources",reviewHits)+frame("token",reply)+frame("evidence",data)+frame("done","ok"));
    });
    return true;
  }
  return false;
};

exports.check=async ctx=>{
  const {js,load,click,text,until,settle,shot,press,send,tab,size}=ctx;
  const issues=[];
  const roles=async stage=>{
    const rows=await js("Array.from(document.querySelectorAll('.turn'),r=>{const b=r.querySelector('.body');"+
      "return [r.querySelector('.role').textContent,getComputedStyle(r).textAlign,getComputedStyle(b).backgroundColor]})");
    console.log(stage, JSON.stringify(rows));
    for(const [label,align,bg] of rows) {
      const user=label==="你" || /^你 · 第 \d+ 问$/.test(label);
      if ((align==="right")!==user || (bg==="rgba(0, 0, 0, 0)")===user) issues.push(stage+" "+label);
    }
  };
  async function ask(q){
    await click("#problem");await text(q);await click("#go");
    await until("document.querySelector('.answer')?.textContent.includes('36 次')");
  }
  await load("explore",1280,800);
  await roles("prior");
  await ask(second);
  await roles("stream");
  stream.write(frame("evidence",record));
  stream.end(frame("done","ok"));
  history.push({role:"user",content:second},{role:"assistant",content:answer,hits,meta:{evidence_v1:record}});
  await until("!!document.querySelector('.answer .cite')");
  await roles("done");
  assert(await js("document.querySelector('#sources-list .source-status')?.textContent.includes('已提供')"));
  await shot("roles");
  await ask("再查一次。");
  stream.end(frame("done","error"));
  await until("Array.from(document.querySelectorAll('.assistant-turn')).at(-1)?.textContent.includes('出错')");
  await roles("error+prior");
  await shot("errors");
  await load("explore",1280,800);
  await roles("history");
  assert.deepEqual(issues,[]);
  assert.equal(await js("document.querySelector('.brand').textContent.trim()"),"知页");
  assert(await js("!!document.querySelector('#question-edge') && !!document.querySelector('#maximize-chat')"));
  const draft="保留这条草稿";
  await click("#problem");await text(draft);
  await text("#沿岸");await press("Enter");
  assert(await js("document.querySelector('#scope-chips').textContent.includes('沿岸年鉴')"));
  await js("document.querySelector('.scope-chip button').focus()");
  await click(".scope-chip button");
  assert.equal(await js("document.querySelector('#problem').value"),draft);
  assert(await js("document.querySelector('#scope-chips').hidden"));
  const h=()=>js("document.querySelector('#problem').offsetHeight");
  const edge=await js("(()=>{let r=document.querySelector('#question-edge').getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+4}})()");
  const initial=await h();
  for(const type of ["mousePressed","mouseMoved","mouseReleased"]) await send("Input.dispatchMouseEvent",
    {type,x:edge.x,y:edge.y-(type==="mousePressed"?0:50),buttons:type==="mouseReleased"?0:1,button:"left"});
  assert(await h()>=initial+40);
  await click("#maximize-chat");
  assert(await js("document.querySelector('#assistant').offsetWidth>=innerWidth*.95"));
  await click("#maximize-chat");
  const cite=".assistant-turn:last-child .cite", next=cite+":nth-of-type(2)";
  await js("document.querySelector('#reader-body').scrollTop=128; document.querySelector('"+cite+"').focus()");
  await until("document.querySelector('#cite-preview:not([hidden])')?.textContent.includes('36 次')");
  assert.equal(located.length,0);
  await js("(()=>{const s=getSelection(),r=document.createRange(); r.selectNodeContents(document.querySelector('#cite-preview p'));s.removeAllRanges();s.addRange(r)})()");
  const copied=await js("(()=>{let value='';document.addEventListener('copy',e=>{e.preventDefault();value=getSelection().toString()},{once:true});document.querySelector('#cite-preview p').dispatchEvent(new ClipboardEvent('copy',{bubbles:true,cancelable:true}));getSelection().removeAllRanges();return value})()");
  assert.equal(copied,claims[0].refs[0].quote);
  await press("Escape");
  const scroll=()=>js("[document.querySelector('#reader-body').scrollTop,document.querySelector('#thread').scrollTop]");
  const prior=await scroll();
  const point=await js("(()=>{const r=document.querySelector('"+cite+"').getBoundingClientRect();return {x:r.left+6,y:r.top+6}})()");
  await send("Input.dispatchMouseEvent",{type:"mouseMoved",...point});
  await until("!document.querySelector('#cite-preview').hidden");
  assert.deepEqual(await scroll(),prior);
  await press("Escape");
  const open=async(selector,book)=>{
    await js("document.addEventListener('click',e=>window.citeTarget=e.target.closest('.cite'),{once:true,capture:true})");
    await click(selector);
    assert(await js("citeTarget===document.querySelector("+JSON.stringify(selector)+")"),"hit the intended citation");
    await until("!!document.querySelector('#evidence-hit') && document.querySelector('#evidence-meta').textContent.includes('"+book+"')");
    assert(await js("document.querySelector('#thread').clientHeight>50"));
  };
  const width=()=>js("document.querySelector('#assistant').offsetWidth");
  const previousWidth=await width();
  await open(cite,"流域观察");
  assert(await width()>previousWidth,"temporary expansion");
  await until("document.querySelector('#evidence-hit mark')?.textContent.includes('36 次')");
  assert.equal(await js("document.querySelector('#evidence-hit').textContent"),hits[0].text);
  await shot("compare");
  await press("Escape");
  assert(await js("document.querySelector('#sources').hidden && document.activeElement.matches('.cite')"));
  assert.deepEqual(await scroll(),prior);
  assert.equal(await width(),previousWidth);
  await open(next,"沿岸年鉴");
  await click("#reader .bar h2");
  assert(await js("document.querySelector('#sources').hidden"));
  await open(cite,"流域观察");
  await click("#pin-proof");await click("#reader .bar h2");
  assert(await js("!document.querySelector('#sources').hidden"));
  await click("#close-proof");
  await open(cite,"流域观察");
  await click("#sources-list .hit:last-child button");
  await until("document.querySelector('#evidence-hit')?.textContent.includes('水位回升')");
  assert(await js("document.querySelector('#add-paragraph').disabled"));
  await open(cite,"流域观察");
  await click("#relation-toggle");
  await until("document.querySelectorAll('#relations path').length===3");
  assert.equal(await js("document.querySelectorAll('#relations .claim-node').length"),2);
  await shot("graph");
  await click("#relations .relation-head button");
  assert.equal(await js("document.querySelectorAll('#relations .relation-list button').length"),3);
  await click("#relations .relation-head button");
  await click("#relations .claim-node:last-child");
  await until("document.querySelector('#evidence-hit mark')?.textContent.includes('晴天开行')");
  await click("#relation-toggle");
  await open(".assistant-turn:last-child p:last-of-type .cite","沿岸年鉴");
  assert.equal(await js("document.querySelector('#evidence-hit mark')?.textContent"),claims[1].refs[0].quote);
  await open(next,"沿岸年鉴");
  assert.equal(await js("document.querySelector('#evidence-hit mark')?.textContent"),claims[0].refs[1].quote);
  await open(cite,"流域观察");
  await js("(()=>{const s=getSelection(),r=document.createRange();r.selectNodeContents(document.querySelector('#evidence-hit mark'));s.removeAllRanges();s.addRange(r)})()");
  assert.equal(await js("getSelection().toString()"),claims[0].refs[0].quote);
  await click("#add-excerpt");
  await open(next,"沿岸年鉴");
  await click("#proof-more");await click("#add-paragraph");
  assert.equal(await js("document.querySelectorAll('#chosen-evidence button').length"),2);
  assert(await js("document.querySelector('#chosen-evidence').textContent.includes('流域观察') && document.querySelector('#chosen-evidence').textContent.includes('沿岸年鉴')"));
  await click("#chosen-evidence button:last-child");
  await click("#proof-more");await click("#add-paragraph");
  await click("#proof-more");await click("#challenge");await shot("selected");
  await click("#send-followup");
  await until("document.querySelector('.answer')?.textContent.includes('保留原判断')");
  const post=posted[0];
  assert.equal(post.method,"POST");
  assert.equal(post.search,"");
  assert.equal(post.account,encodeURIComponent("林川"));
  assert(post.item.rid && post.item.question.length>0 && post.item.sid==="one" && post.item.turn_id===record.turn_id);
  assert.deepEqual(post.item.selections,[{source_id:"s0",quote:claims[0].refs[0].quote},{source_id:"s1",quote:hits[1].text}]);
  assert.equal(await js("document.querySelectorAll('.assistant-turn').length"),3);
  assert.equal(await js("document.querySelector('#problem').value"),draft);
  await load("explore",1600,920);
  await until("!!document.querySelector('.parent-link')");
  assert(await js("document.querySelector('.saved-selections')?.textContent.includes('36 次')"));
  await click(".saved-selections summary");
  await settle();
  assert(await js("document.querySelector('.saved-selections blockquote').getBoundingClientRect().bottom<=document.querySelector('#thread').getBoundingClientRect().bottom"),"opened selection is visible");
  await shot("wide");
  await click(".parent-link");
  assert(await js("document.activeElement.closest('.turn')?.textContent.includes('两者统计范围')"));
  for(const w of [390,320]){
    await size(w,w===390?844:700);await tab("chat");
    assert(await js("document.querySelector('#question-edge').offsetHeight>0"));
    const compact=await h();
    await js("document.querySelector('#question-edge').focus()");
    await press("ArrowUp");
    assert(await h()>=compact+12);
    await press("ArrowDown");
    await open(cite,"流域观察");
    await shot("phone"+w);
    assert(await js("['#thread','#sources','#assistant','.bar'].every(k=>{const n=document.querySelector(k);return n.scrollWidth<=n.clientWidth+1})"));
    await click("#proof-more");await click("#add-paragraph");
    await open(next,"沿岸年鉴");
    await click("#proof-more");await click("#add-paragraph");
    await click("#proof-more");await click("#challenge");
    assert(await js("(()=>{const b=document.querySelector('#send-followup'),r=b.getBoundingClientRect();return b.contains(document.elementFromPoint(r.x+10,r.y+10)) && !b.disabled})()"),"mobile follow-up");
    await send("Emulation.setTouchEmulationEnabled",{enabled:true});
    const target=await js("(()=>{const r=document.querySelector('#close-proof').getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()");
    await send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[target]});
    await send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
    await until("document.querySelector('#sources').hidden");
    await send("Emulation.setTouchEmulationEnabled",{enabled:false});
    assert(await js("document.querySelector('#go').getBoundingClientRect().bottom<=innerHeight"));
  }
  await size(1280,800);
  history.push({role:"assistant",content:"旧答 [s0 p.7]",hits:{},meta:{evidence_v1:{version:1}}},
    {role:"assistant",content:"没有足够的资料。"});
  await load("explore",1280,800);
  assert.equal(await js("document.querySelector('.assistant-turn:last-child .role')?.textContent"),"助手");
  assert.equal(await js("document.querySelector('.assistant-turn:last-child .body')?.textContent"),"没有足够的资料。");
  assert.equal(await js("document.querySelector('.assistant-turn:nth-last-child(2) .role').textContent"),"助手 · 归属待核");
  assert.equal(await js("document.querySelector('.assistant-turn:nth-last-child(2) .body').textContent"),"旧答 [s0 p.7]");
  assert(!await js("!!document.querySelector('.assistant-turn:nth-last-child(2) button, .assistant-turn:last-child .explore-turn')"));
  assert(await js("!!document.querySelector('.assistant-turn:last-child .clip-note')"));
  history.splice(-2);
  console.log("Verified #, touch close, missing evidence and old records");
  const raw=hits[0], extra="补记：水面稳定。";
  const combined=extra+"\n"+raw.text;
  const merge=packet.source({...raw,text:combined},{boundary:"page_window",window_breaks:[],retrieved_text:raw.text});
  const long="长句核对。".repeat(110);
  const partA=long+extra+"[s0 p.7]", partB="水位回升。[s2 p.8]";
  const full=partA+" "+partB;
  const bookTurn=packet.record("whole",full,[merge,{...sources[2],provided:true,cited:true}],
    [[partA,[extra]],[partB,[null,"水位回升。"]]]);
  history.push({role:"user",content:"水情"},{role:"assistant",content:full,
    hits:[{...raw,text:combined},hits[2]],meta:{evidence_v1:bookTurn}});
  await load("explore",1600,920);
  await open(cite,"流域观察");
  assert.equal(await js("document.querySelector('#evidence-hit mark')?.textContent"),extra);
  assert(!await js("document.querySelector('#add-paragraph').disabled"));
  await click("#proof-more");await click("#add-paragraph");
  await open(next,"流域观察");
  await until("document.querySelector('#evidence-hit')?.textContent==='水位回升。水位回升。'");
  assert(!await js("!!document.querySelector('#evidence-hit mark')"));
  await js("(()=>{let s=getSelection(),r=document.createRange(),n=document.querySelector('#evidence-hit').firstChild;r.setStart(n,0);r.setEnd(n,5);s.removeAllRanges();s.addRange(r)})()");
  await until("!document.querySelector('#add-excerpt').disabled");
  await click("#add-excerpt");
  assert.match(await js("document.querySelector('#proof-hint').textContent"),/整段/);
  await click("#proof-more");await click("#add-paragraph");
  assert.equal(await js("document.querySelectorAll('#chosen-evidence button').length"),2);
  const fragments=[packet.selected(sources[0],"样点设在北岸。","part1"),
    packet.selected(sources[0],"春季记录了 36 次通行。","part2")];
  const parts="两段 样点设在北岸。[part1 p.7] 春季记录了 36 次通行。[part2 p.7]";
  history.push({role:"user",content:"复查"},{role:"assistant",content:parts,hits:packet.hits(fragments),
    meta:{evidence_v1:packet.record("parts",parts,fragments,[[parts,fragments.map(s=>s.text)]],record.turn_id)}});
  await load("explore",1280,800);
  await open(next,"流域观察");
  assert.deepEqual(located.at(-1),[A,raw.id]);
  assert.equal(await js("document.querySelector('#evidence-hit mark')?.textContent"),fragments[1].text);
  console.log("Verified long answer, page context, ambiguous text and two IDs for a shared chunk");
  const makeWindows=async(count,length)=>{
    const windows=Array.from({length:count},(_,i)=>packet.source({...raw,id:"part"+i,text:String(i).padStart(length,"文")},
      {boundary:"page_window",window_breaks:[],retrieved_text:raw.text,cited:i===0}));
    exports.extraChunks=windows.map(s=>({...raw,id:s.id}));
    const content="核对 [part0 p.7]";
    history.push({role:"assistant",content,hits:packet.hits(windows),meta:{evidence_v1:
      packet.record("limits"+count,content,windows,[[content]])}});
    await load("explore",1280,800);
    await open(cite,"流域观察");
    for(let i=0;i<count;i++) {
      await click("#sources-list .hit:nth-child("+(i+1)+") button");
      await until("document.querySelector('#evidence-hit')?.textContent.endsWith('"+i+"')");
      await click("#proof-more");await click("#add-paragraph");
    }
    assert.match(await js("document.querySelector('#proof-hint').textContent"),/24000/);
    assert.equal(await js("document.querySelectorAll('#chosen-evidence button').length"),count-1);
    history.pop();
  };
  await makeWindows(13,20);
  await makeWindows(5,6000);
  assert.equal(posted.length,1);
  await load("explore",1280,800);
  await open(cite,"流域观察");
  await click("#ask-proof");await click("#problem");
  await text("文".repeat(4001));
  await click("#send-followup");
  await settle();
  assert.equal(posted.length,1);
  assert.match(await js("document.querySelector('#proof-hint').textContent"),/4000/);
  console.log("Verified 12 selections, 24000 characters and 4000-character question limit");
  await load("explore",1280,800);
  failure=409;
  await open(cite,"流域观察");
  await click("#proof-more");await click("#challenge");await click("#send-followup");
  await until("document.querySelector('.answer')?.textContent.includes('重新')");
  assert.equal(posted.at(-1).item.selections.length,0);
  assert(!await js("document.body.textContent.includes('unsafe-upstream')"));
  await load("explore",1280,800);
  failure=401;
  await open(cite,"流域观察");
  await click("#proof-more");await click("#add-paragraph");await click("#proof-more");await click("#challenge");await click("#send-followup");
  await until("!!document.querySelector('#auth-gate.open')");
  assert(await js("!document.querySelector('#thread').textContent && !document.querySelector('#chosen-evidence').textContent && !document.querySelector('#problem').value"));
  console.log("Verified three turns, evidence, graph, selections, account isolation and widths");
  failure=0;
  const turn="phone-pair";
  history.push({role:"user",content:second},{role:"assistant",content:answer,hits,
    meta:{evidence_v1:{...record,turn_id:turn}}});
  await require("./desk_followup").check(ctx,{open,cite,next,turn,hits,posted,located});
};
