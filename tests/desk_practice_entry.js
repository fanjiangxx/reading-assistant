const assert = require("node:assert/strict");

let mode;
const assets=[], asks=[];
const hits = [
  {id:"a_01",doc_id:"流域观察.pdf",page:7,text:"样点设在北岸。春季记录了 36 次通行。观测期为三个月。"},
  {id:"b_01",doc_id:"沿岸年鉴.pdf",page:7,text:"渡船只在晴天开行。春季共开行 28 次。"},
  {id:"a_02",doc_id:"流域观察.pdf",page:8,text:"水位回升。水位回升。"}
];
function liveAnswer(token) {
  const packet=require("./desk_record");
  const chunks=hits.map((h,i)=>({...h,id:"m"+i}));
  require("./desk_explore").extraChunks=chunks;
  const text=token+" [m0 p.7] [m1 p.7] [m2 p.8]";
  const sources=chunks.map((h,i)=>packet.source(h,{provided:i!==2}));
  const record=packet.record("mixed",text,sources,[[text]]);
  return "event: sources\ndata: "+JSON.stringify(chunks)+"\n\nevent: token\ndata: "+text+
    "\n\nevent: evidence\ndata: "+JSON.stringify(record)+"\n\n";
}
exports.respond=(req,res,path,json)=>{
  if (/^\/static\/(js|css)\/practice/.test(path)) assets.push(path);
  if (path==="/auth/me" && mode==="visitor") {json({},401);return true;}
  if (path==="/auth/me" && mode==="readonly") {json({user:{username:"离线演练"}});return true;}
  if (!["/ask","/tutor"].includes(path)) return false;
  const params=new URL(req.url,"http://127.0.0.1").searchParams;
  asks.push({path,problem:params.get("problem"),mode:params.get("mode")});
  res.writeHead(200,{"Content-Type":"text/event-stream"});
  const token="已读完第"+asks.length+"问";
  const content=params.get("mode")==="feynman"?liveAnswer(token):"event: token\ndata: "+token+"\n\n";
  res.end(content+"event: done\ndata: ok\n\n");
  return true;
};

exports.check=async({origin,send,navigate,js,until,click,requests,shown,load,done,press,shot,size,expect,card})=>{
  const network=offline=>send("Network.overrideNetworkState",{offline,latency:0,
    downloadThroughput:-1,uploadThroughput:-1});
  for (mode of ["visitor","readonly","offline"]) {
    if (mode==="offline") await network(true);
    await navigate(origin+"/");
    await until(mode==="visitor"?"document.querySelector('#auth-gate.open')":"document.querySelector('.explore-turn')");
    if(mode==="offline") assert(!await js("navigator.onLine"));
    if(mode!=="visitor") {
      await click(".explore-turn");
      await until("document.querySelector('#evidence-hit')");
    }
    assert.deepEqual(requests,[],mode);
    assert.deepEqual(assets,[],mode);
    assert(!await js("!!document.querySelector('[data-practice]')"));
  }
  mode="online";
  await network(false);
  await until("!!document.querySelector('dialog.practice')");
  await shown("start");
  assert.deepEqual(requests.map(r=>r.action),["overview"]);
  console.log("Visitor, read-only session and offline reading have no practice traffic; reconnect works");
  await load();
  assert(!await js("!!document.querySelector('#tutor-mode,#feynman-mode,#ask-form input[type=checkbox]')"));
  assert.match(await js("document.querySelector('#deep-ask').innerText"),/^深入查证$/);
  await shot("entry");
  const count=requests.length;
  await click(".assistant-turn .answer-more");
  await js("document.querySelector('[data-practice=turn]').focus()");
  await press("Enter",13);
  await shown("resend");
  assert.equal(requests.length,count+1);
  const {action,body}=requests.at(-1);
  assert.equal(action,"start");
  assert.equal(body.source_id,"s0");
  assert.equal(body.turn_id,"turn-1");
  assert.equal(body.sid,"one");
  assert.deepEqual(Object.keys(body).sort(),["event_id","sid","source_id","timezone","turn_id"]);
  await press("Escape",27);
  await done();
  assert(await js("document.activeElement.matches('.answer-more')"));
  for(const [index,[text,path,task]] of [
    ["核对春季依据","/tutor",null], ["后续问题","/ask",null], ["考考我","/ask",null],
    ["请考考我这段内容","/tutor","quiz"], ["请帮我出题","/tutor","quiz"],
    ["费曼的观点有依据吗","/tutor",null], ["让我讲一遍这章","/tutor","feynman"]
  ].entries()){
    await click("#problem");
    await send("Input.insertText",{text});
    if (await js("document.querySelector('#deep-ask').getAttribute('aria-pressed')==='true'")!==(path==="/tutor")) await click("#deep-ask");
    if(index===1)await press("Enter",13);
    else await click("#go");
    await until("document.querySelector('#thread').innerText.includes('已读完第"+(index+1)+"问') && !document.querySelector('#go').disabled");
    assert.deepEqual(asks[index],{path,problem:text,mode:task});
  }
  assert.equal(asks.length,7);
  assert.equal(requests.length,count+1);
  console.log("Trusted answer shortcut, keyboard, 503 isolation, deliberate tutor and ordinary follow-ups passed");
  await until("document.querySelectorAll('.assistant-turn:last-child .cite').length===2");
  assert(!await js("document.querySelector('.assistant-turn:last-child .cite[data-cite-id=m2]')"));
  await click(".assistant-turn:last-child .explore-turn");
  await click("#sources-list .hit:last-child button");
  await until("document.querySelector('#evidence-hit')?.textContent.includes('水位回升')");
  assert(await js("document.querySelector('[data-practice=start]').hidden"));
  await click("#close-proof");
  await size(320,700);
  await click(".mobile-tabs [data-go=chat]");
  await until("document.querySelector('#deep-ask').getBoundingClientRect().bottom<=innerHeight");
  await shot("smallEntry");
  await click(".assistant-turn:last-child .answer-more");
  await click(".assistant-turn:last-child [data-practice=turn]");
  await shown("source");
  const names=await js("Array.from(document.querySelectorAll('[data-practice=source]'),b=>b.textContent)");
  assert.equal(names.length,2);
  for(const [i,title] of ["流域观察","沿岸年鉴"].entries()){
    assert(names[i].includes(title) && names[i].includes("7"));
    assert(!names[i].includes(hits[i].text));
  }
  assert.equal(requests.length,count+1);
  expect("start",{...card,source:{...card.source,turn_id:"mixed",source_id:"m1",doc_id:hits[1].doc_id}});
  await click(".practice-choice:last-child");await shown("answer");
  const request=requests.at(-1).body;
  assert.equal(request.turn_id,"mixed");
  assert.equal(request.source_id,"m1");
  assert(!("quote" in request));
  await click("back");await done();
  await click(".assistant-turn:last-child .cite:nth-of-type(2)");
  await shown("start");
  await click("#proof-more");await click("#add-paragraph");await click("#proof-more");await click("#challenge");
  await until("document.querySelector('#chosen-evidence').innerText.includes('沿岸年鉴')");
  assert(await js("(()=>{const b=document.querySelector('#send-followup'),r=b.getBoundingClientRect();return b.contains(document.elementFromPoint(r.x+10,r.y+10))&&!b.disabled})()"));
  await shot("sideBySide");
  assert.equal(requests.length,count+2);
  console.log("Live source choice, two books on page 7, unprovided citation and 320px challenge passed");
  await size(1280,800);
};
