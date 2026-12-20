// Invoked by node tests/desk_browser.js --reflow against the same loopback fixture.
const assert = require("node:assert/strict");

const requests = [];
let stream;

exports.fixture = (url, req, res, messages) => {
  const request = {path:url.pathname,method:req.method,...Object.fromEntries(url.searchParams)};
  requests.push(request);
  if (request.path === "/ask") {
    stream = res;
    res.writeHead(200,{"Content-Type":"text/event-stream"});
    res.write("event: token\ndata: 开篇\n\n");
    messages.push({role:"user",content:request.problem});
    return true;
  }
  if (request.path === "/sessions/stop") {
    messages.push({role:"assistant",content:"开篇"});
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({ok:true,status:"stopped"}));
    stream.end();
    return true;
  }
  return false;
};

function note(label,detail) {
  console.log(label,JSON.stringify(detail));
}

async function citations({js,send,size,until,settle,drag,click,selected,tab,shot},failures) {
  const count = () => requests.filter(r=>r.path.startsWith("/book/")).length;
  const clickHit = async () => {
    const n = count();
    await click(".hit:first-child button");
    await until("!!document.querySelector('#evidence-hit')");
    assert.equal(count(),n+1);
  };
  async function expectMark(label, shouldSee=true) {
    await settle();
    const m = await js(`(()=>{
      const box=document.querySelector('#evidence-body'),area=box.getBoundingClientRect();
      const mark=document.querySelector('#evidence-hit'),r=mark.getBoundingClientRect();
      const body=document.querySelector('#reader-body');
      return {width:innerWidth,right:area.width,height:area.height,top:Math.round(r.top-area.top),
        bottom:Math.round(r.bottom-area.top),scroll:box.scrollTop,reader:body.scrollTop,
        identity:mark.textContent===${JSON.stringify(selected)} && !!document.querySelector('.hit.active:first-child'),
        untouched:!document.querySelector('#mid-hit')};
    })()`);
    note(label,m);
    assert(m.identity && m.untouched && m.height>0);
    if (shouldSee && (m.top < -1 || m.bottom>m.height+1)) failures.push(label);
    if (!shouldSee && (m.top<m.height || m.scroll>1)) failures.push(label);
    return m;
  }
  await js("document.querySelector('#reader-body').scrollTop=126");
  await settle();
  await click(".cite[data-cite-page='8']");
  await until("!!document.querySelector('#evidence-hit')");
  const original=await expectMark("first");
  const firstCount=count();
  await size(1023,768);
  await expectMark("1024→1023");
  await shot("narrow");
  assert.equal(count(),firstCount);
  await clickHit();
  await expectMark("click at 1023");
  await size(1024,768);
  const back=await expectMark("1023→1024");
  assert(Math.abs(original.reader-back.reader)<=2);
  assert.equal(count(),firstCount+1);
  await size(1023,768);
  await size(1024,768);
  await expectMark("round trip");
  assert.equal(count(),firstCount+1);
  await size(1440,900);
  await drag("right",-155);
  await clickHit();
  const wide=await expectMark("click at 520");
  assert.equal(wide.right,520);
  const wideCount=count();
  await drag("right",210);
  const narrow=await expectMark("520→312");
  assert.equal(narrow.right,312);
  await shot("slim");
  await drag("right",-210);
  const again=await expectMark("312→520");
  assert(Math.abs(wide.reader-again.reader)<=2);
  await drag("right",210);
  assert.equal(count(),wideCount);
  await clickHit();
  await expectMark("click at 312");
  await drag("right",-210);
  await expectMark("312→520 after click");
  await drag("right",210);
  await clickHit();
  const prior=count();
  const at=await js("(()=>{const r=document.querySelector('#evidence-body').getBoundingClientRect();return {x:r.left+80,y:r.top+100}})()");
  await send("Input.dispatchMouseEvent",{type:"mouseWheel",...at,deltaY:-3000,deltaX:0});
  await until("document.querySelector('#evidence-body').scrollTop===0");
  await expectMark("scrolled away",false);
  await drag("right",-210);
  await expectMark("stay away",false);
  await drag("right",210);
  await expectMark("stay away again",false);
  assert.equal(count(),prior);
  await clickHit();
  await expectMark("reselect");
  await click("#sync-to-mid");
  await until("document.querySelector('#reader-body').scrollTop>400 && !!document.querySelector('#mid-hit')");
  assert.equal(await js("document.querySelector('#mid-hit').textContent"),selected);
  await size(1023,768);
  await tab("reader");
  await size(1440,900);
  await drag("right",-60);
  const widths=[];
  for(const width of [1200,1201]) {
    await size(width,800);
    widths.push(await js("(()=>{const b=document.querySelector('#reader-body');return b.clientWidth-parseFloat(getComputedStyle(b).paddingLeft)*2})()"));
  }
  note("1200/1201",widths);
  if(Math.abs(widths[1]-widths[0])>2) failures.push("padding step");
}

async function resizeQuestion({js,send,settle},distance,steps=1) {
  const at=await js("(()=>{const r=document.querySelector('#problem').getBoundingClientRect();return {x:r.right-5,y:r.bottom-5}})()");
  const event=(type,y,buttons)=>send("Input.dispatchMouseEvent",
    {type,x:at.x,y,button:"left",buttons,clickCount:1});
  await event("mouseMoved",at.y,0);
  await event("mousePressed",at.y,1);
  for(let i=1;i<=steps;i++) await event("mouseMoved",at.y+distance*i/steps,1);
  await event("mouseReleased",at.y+distance,0);
  await settle();
}

async function composer(ctx,failures) {
  const {js,size,tab,click,text,settle,until,asks,shot}=ctx;
  const draft=Array.from({length:7},(_,i)=>"第"+(i+1)+"问，结合前文说明理由。").join("\n");
  const field="document.querySelector('#problem')";
  async function check(label,value) {
    await settle();
    const m=await js(`(()=>{
      const input=${field},r=input.getBoundingClientRect(),btn=document.querySelector('#go'),b=btn.getBoundingClientRect();
      const thread=document.querySelector('#thread').getBoundingClientRect();
      return {width:innerWidth,h:r.height,content:input.scrollHeight,bottom:b.bottom,thread:thread.height,
        visible:b.bottom<=innerHeight && btn.contains(document.elementFromPoint(b.x+8,b.y+8)),
        editable:!input.disabled && !input.readOnly && r.top>=thread.bottom && r.bottom<=b.top};
    })()`);
    note(label,m);
    assert.equal(await js(field+".value"),value);
    assert(m.editable && m.visible && m.thread>=72);
    return m.h;
  }
  await size(1440,900);
  await click("#assistant [data-go=chat]");
  await click("#problem");
  await text("  ");
  const blank=requests.length;
  await click("#go");
  await settle();
  assert.equal(requests.length,blank);
  await js(field+".select()");
  await text(draft);
  for(const [w,h] of [[1440,900],[1280,800]]) {
    await size(w,h);
    const start=await check("compact",draft);
    await resizeQuestion(ctx,45);
    const tall=await check("drag +45",draft);
    if(Math.abs(tall-start-45)>2) failures.push("expand "+w);
    await resizeQuestion(ctx,-45,5);
    if(Math.abs(await check("drag -45",draft)-start)>2) failures.push("shrink "+w);
  }
  await resizeQuestion(ctx,60,8);
  const extended=await check("continuous drag",draft);
  if(extended<125 || extended>140) failures.push("continuous drag");
  await resizeQuestion(ctx,400);
  const capped=await check("ceiling",draft);
  if(capped<190 || capped>360) failures.push("ceiling");
  await shot("tall");
  await resizeQuestion(ctx,-500);
  const small=await check("floor",draft);
  if(small<42 || small>76) failures.push("floor");
  await size(390,844);
  await tab("chat");
  if(!await js("!!document.querySelector('#question-size')")) {
    failures.push("mobile expand");
    return;
  }
  for(const [w,h] of [[390,844],[320,700],[320,440]]) {
    await size(w,h);
    const start=await check("narrow compact",draft);
    await click("#question-size");
    const height=await check("narrow expanded",draft);
    if(height<start+32) failures.push("expand "+w+"x"+h);
    if(w===320&&h===700) await shot("small");
    await js(field+".focus();"+field+".setSelectionRange(1,1)");
    await text("甲");
    await check("edit",draft.slice(0,1)+"甲"+draft.slice(1));
    await js(field+".setSelectionRange(1,2)");
    await sendDelete(ctx);
    await click("#question-size");
    assert.equal(await check("collapse",draft),start);
  }
  await size(320,700);
  await tab("reader");
  await js("document.querySelector('#mid-hit').scrollIntoView({block:'center'})");
  await settle();
  await js("getSelection().selectAllChildren(document.querySelector('#mid-hit'))");
  await until("document.querySelector('#ask-from-selection').offsetWidth && !document.querySelector('#ask-from-selection').disabled");
  await click("#ask-from-selection");
  await js(field+".setSelectionRange("+draft.length+","+draft.length+")");
  await click("#add-book");
  await click(".mention-item");
  const withBook=await readDraft(js);
  assert(withBook.startsWith(draft+"#《"));
  await click("#question-size");
  await check("passage and scope",withBook);
  await size(320,440);
  await check("short with passage and scope",withBook);
  await shot("context");
  await size(320,700);
  await click("#clear-passage");
  await js("document.querySelector('.scope-chip button').focus()");await click(".scope-chip button");
  await check("cleared",draft);
  await click("#go");
  await until("document.querySelector('.answer')?.textContent==='开篇'");
  await click("#problem");
  await text("改问相关章节");
  await click(".stop-btn");
  await until("!document.querySelector('#go').disabled");
  assert.equal(asks.length,0);
  assert.equal(await js(field+".value"),"改问相关章节");
  const stop=requests.filter(r=>r.path==="/sessions/stop");
  const sent=requests.filter(r=>r.path==="/ask");
  assert.equal(sent.length,1);
  assert.equal(sent[0].problem,draft);
  assert.equal(stop.length,1);
  assert.equal(stop[0].method,"POST");
  assert(stop[0].rid && stop[0].rid===sent[0].rid && stop[0].session_id===sent[0].session_id);
  await click("#deep-ask");await click("#go");
  await until("!!document.querySelector('.answer .cite')");
  assert.equal(asks.length,1);
  const [route,q]=asks[0];
  assert.equal(route,"/tutor");
  assert.equal(q.problem,"改问相关章节");
  assert.equal(q.session_id,sent[0].session_id);
  assert(q.rid && q.rid!==sent[0].rid);
  note("send/stop/resend",{length:draft.length,blank:0,stops:stop.length,manual:asks.length});
}

async function sendDelete({send}) {
  for(const type of ["keyDown","keyUp"]) await send("Input.dispatchKeyEvent",
    {type,key:"Backspace",code:"Backspace",windowsVirtualKeyCode:8});
}

const question = "document.querySelector('#problem')";
const readDraft = js => js(question+".value");

async function choosePassage({js,send,until,click,tab},width) {
  if(width<1024) await tab("reader");
  const area=await js(`(()=>{
    const title=document.querySelector('#reader-body .opening');
    title.scrollIntoView({block:"center"});
    const range=document.createRange();
    range.selectNodeContents(title);
    const r=range.getBoundingClientRect();
    return {left:r.left+1,right:r.right-1,y:r.top+r.height/2,text:title.textContent};
  })()`);
  const mouse=(type,x,buttons)=>send("Input.dispatchMouseEvent",
    {type,x,y:area.y,button:"left",buttons,clickCount:1});
  await mouse("mousePressed",area.left,1);
  await mouse("mouseMoved",area.right,1);
  await mouse("mouseReleased",area.right,0);
  await until("!document.querySelector('#ask-from-selection').disabled");
  assert.equal(await js("getSelection().toString().trim()"),area.text);
  await click("#ask-from-selection");
  return area.text;
}

async function preserveDraft(ctx,failures) {
  const {load,tab,text,click,js,asks,until,size}=ctx;
  const lines=Array.from({length:7},(_,i)=>(i?"请":"")+"对照两本书解释第"+(i+1)+"段").join("\n");
  for(const [w,h] of [[1280,800],[390,844],[320,700],[320,440]]) {
    const draft=w===320?lines:"请对照两本书解释客流变化";
    const n=asks.length;
    await load("draft",w,h);
    if(w<1024) await tab("chat");
    await click("#problem");
    await text(draft);
    const passage=await choosePassage(ctx,w);
    const range=await js("["+question+".selectionStart,"+question+".selectionEnd]");
    await click("#add-book");
    const opened=await readDraft(js);
    const book=await js("document.querySelector('.mention-item').title");
    await click(".mention-item");
    const picked=await readDraft(js);
    note("passage then add",{w,h,length:draft.length,range,opened:opened.length,picked:picked.length,requests:asks.length-n});
    assert.equal(asks.length,n);
    assert.equal(await js("document.querySelector('#passage-preview').textContent"),passage);
    assert.equal(await js("document.querySelector('.scope-chip').title"),book);
    if(opened!==draft || picked!==draft.slice(0,range[1])+"#《"+book+"》"+draft.slice(range[1]) || range[0]!==range[1]) {
      failures.push("lost draft or selected text "+w+"x"+h);
      continue;
    }
    if(w===320 && h===700) await size(320,440);
    const current=await js("document.querySelector('#current-book-title').title");
    await click("#go");
    await until("!document.querySelector('#go').disabled && !!document.querySelector('.answer .cite')");
    assert.equal(asks.length,n+1);
    const [route,sent]=asks[n];
    assert.equal(route,"/ask");
    assert.equal(sent.problem,picked);
    assert.equal(sent.passage,passage);
    assert.equal(sent.doc_ids,current+","+book);
    assert.equal(sent.doc_id,current);
    await click("#problem");
    await text("这本书的开头");
    await click("#go");
    await until("!document.querySelector('#go').disabled && !!document.querySelector('.answer .cite')");
    assert.equal(asks.length,n+2);
    const next=asks[n+1][1];
    assert.equal(next.problem,"这本书的开头");
    assert.equal(next.doc_id,current);
    assert.equal(next.passage,undefined);
    assert.equal(next.doc_ids,undefined);
    note("two turns",{w,h,first:sent.problem.length,extra:1,nextExtra:0});
  }
}

async function pickerEdits(ctx) {
  const {js,send,load,text,click,asks,settle}=ctx;
  const n=asks.length;
  await load("draft",1280,800);
  async function key(key,code,command) {
    const modifiers=command?2:0;
    await send("Input.dispatchKeyEvent",{type:"rawKeyDown",key,code,modifiers,commands:command?[command]:[]});
    await send("Input.dispatchKeyEvent",{type:"keyUp",key,code,modifiers});
    await settle();
  }
  const literal="保留问题和#原文";
  await click("#problem");
  await text(literal);
  await key("Escape","Escape");
  await click("#add-book");
  await key("Escape","Escape");
  assert(await js("document.querySelector('.mention-picker,.scope-chip')===null"));
  assert.equal(await readDraft(js),literal);
  await click("#add-book");
  await click(".mention-item");
  assert.equal(await readDraft(js),literal+"#《河道与聚落.pdf》");
  await js("document.querySelector('.scope-chip button').focus()");await click(".scope-chip button");
  await click("#problem");
  await key("a","KeyA","selectAll");
  assert.equal(await js(question+".selectionEnd-"+question+".selectionStart"),literal.length);
  await click("#add-book");
  await click(".mention-item");
  assert.equal(await readDraft(js),literal+"#《河道与聚落.pdf》");
  await key("z","KeyZ","undo");
  assert.equal(await readDraft(js),literal);
  assert(await js("document.querySelector('#scope-chips').hidden"));
  await key("a","KeyA","selectAll");
  await sendDelete(ctx);
  await click("#add-book");
  await click(".mention-item");
  assert.equal(await readDraft(js),"#《河道与聚落.pdf》");
  await sendDelete(ctx);
  assert.equal(await readDraft(js),"");
  await choosePassage(ctx,1280);
  assert.equal(await readDraft(js),"请解释我选中的这段话");
  await click("#add-book");
  await click(".mention-item");
  assert.equal(await readDraft(js),"请解释我选中的这段话#《河道与聚落.pdf》");
  await js("document.querySelector('.scope-chip button').focus()");await click(".scope-chip button");
  await click("#problem");
  await key("a","KeyA","selectAll");
  await text("对比水道");
  assert.equal(await readDraft(js),"对比水道");
  await choosePassage(ctx,1280);
  await text("。");
  await text("#");
  await text("河道");
  assert.equal(await js("document.querySelectorAll('.mention-item').length"),1);
  await key("Enter","Enter");
  assert.equal(await readDraft(js),"对比水道。#《河道与聚落.pdf》");
  assert.equal(await js("document.querySelector('.scope-chip').title"),"河道与聚落.pdf");
  assert.equal(asks.length,n);
  note("picker controls",{cancel:true,undo:true,empty:true,manual:true,sends:0});
}

exports.check=async ctx=>{
  const failures=[];
  await ctx.load("reflow",1024,768);
  await citations(ctx,failures);
  await composer(ctx,failures);
  await preserveDraft(ctx,failures);
  await pickerEdits(ctx);
  assert.deepEqual(failures,[]);
};
