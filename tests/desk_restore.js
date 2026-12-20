// node tests/desk_browser.js --restore
const assert=require("node:assert/strict");
const layout=require("./desk_layout");
const owner="南岸年鉴与航道观察.pdf";
const users=[{id:73165284,username:"观潮人甲"},{id:84591736,username:"观潮人乙"}];
const note={id:"note-key",title:"桥边札记",doc_id:owner,body:"小船停靠在老桥下。"};
const requests=[];
let user=users[0], catalog="ok", paused, dropped=false, delayBook=false, releaseBook, changed=false;
const sid=(doc,i)=>"s2-"+user.id+"-"+(doc===owner?"south":"north")+"-"+i+"-local";
const isBook=(doc,i)=>requests.filter(r=>r.kind==="/sessions/messages" && r.doc===doc && r.sid===sid(doc,i));

exports.label="Restore scope, manual reading and independent catalog";
exports.fixture=(url,req,res)=>{
  const kind=url.pathname;
  const json=(body,status=200)=>{
    res.writeHead(status,{"Content-Type":"application/json"});
    res.end(JSON.stringify(body));
    return true;
  };
  if(kind==="/auth/me")return json({user},user?200:401);
  if(["/","/favicon.ico"].includes(kind)||kind.startsWith("/static/"))return false;
  const doc=url.searchParams.get("doc_id"),actual=url.searchParams.get("session_id");
  requests.push({kind,doc,sid:actual,account:req.headers["x-finrag-account"],method:req.method});
  if(changed) {
    res.setHeader("X-FinRAG-Account-Changed","1");
    return json({},409);
  }
  if(kind==="/practice")return json({active:null,due:null});
  if(kind==="/notes"){
    const list=user===users[0] && catalog!=="absent"?[note]:[];
    if(catalog==="hold"){paused=()=>json({ok:true,notes:list,complete:true,skipped:0});return true}
    return catalog==="503"?json({},503):json({ok:true,notes:list,complete:true,skipped:0});
  }
  if(kind==="/notes/"+note.id)return json({ok:true,note});
  if(kind==="/sessions"){
    const sessions=(dropped?[0,2]:[0,1,2]).map(i=>({
      session_id:sid(doc,i),doc_id:doc,title:"会话 "+(i+1),messages:2
    }));
    if(delayBook && doc!==owner){releaseBook=()=>json({ok:true,sessions});return true}
    return json({ok:true,sessions});
  }
  return layout.fixture(url,req,res);
};

function anchorAt(index) {
  const body=document.querySelector("#evidence-body"),bounds=body.getBoundingClientRect();
  const scan=document.createTreeWalker(body,NodeFilter.SHOW_TEXT),range=new Range();
  let offset=0;
  while(scan.nextNode()) {
    const n=scan.currentNode;
    for(let i=0;i<n.length;i++,offset++){
      if(index!==undefined && offset!==index)continue;
      range.setStart(n,i);range.setEnd(n,i+1);
      const box=range.getBoundingClientRect();
      if(index!==undefined || box.width && box.top>=bounds.top)
        return {offset,inset:box.top-bounds.top,top:body.scrollTop};
    }
  }
  throw Error("missing character");
}

exports.check=async({js,send,settle,until,load,size,click,shot,asks})=>{
  const q=s=>"document.querySelector("+JSON.stringify(s)+")";
  const tick=async()=>{await settle();await settle()};
  const has=(s,prop="offsetHeight")=>until(q(s)+"?."+prop);
  const active=i=>js(q(".session-item.active .session-main")+".title==='会话 "+(i+1)+"'");
  const ownerTab=".view-tab[data-owner]",otherTab=".view-tab[data-kind=book]:not([data-owner])";
  const other=".companion[data-kind=book] article";
  const noteTab=".view-tab[data-kind=note]";
  const source=".book-node:first-child";
  let ready=".cite";
  const start=async()=>{
    await js("window.beforeNavigation=true");
    await load("restore",1440,900);
    await until("!window.beforeNavigation && !"+q("#problem")+".disabled && !!"+q(ready));
    await tick();
  };
  const open=async(selector,side)=>{
    await click(selector);
    await click("[data-open="+side+"]");
    await tick();
  };
  const scopes=async()=>{
    await start();
    const legacy="finrag_sessions_by_book";
    await js(`(()=>{
      for(const store of [localStorage,sessionStorage]){
        store.setItem("${legacy}",JSON.stringify({"${owner}":"${sid(owner,1)}"}));
        store.setItem("${legacy}:"+"b".repeat(64),JSON.stringify({another:"previous-private"}));
        store.setItem("${legacy}-unrelated","retain");
        store.setItem("other-app","retain");
      }
    })()`);
    await start();
    const privateFree=async()=>{
      const stored=await js("JSON.stringify([localStorage,sessionStorage])");
      for(const token of ["previous-private","s2-",note.title,note.id,note.body,...users.flatMap(u=>[u.username,String(u.id)])])
        assert(!stored.includes(token),"private identifiers in browser storage");
      assert(await js("[localStorage,sessionStorage].every(s=>s.getItem('other-app')==='retain' && s.getItem('"+legacy+"-unrelated')==='retain')"));
    };
    await privateFree();
    assert(await active(0));
    const select=async i=>{
      await click(".session-item:nth-child("+(i+1)+") .session-main");
      await has(ready);
      assert(await active(i));
    };
    await select(1);
    await privateFree();
    const mark=isBook(owner,1).length;
    await start();
    assert(await active(1),"non-first restored");
    assert(await js(`Object.entries(localStorage).some(([key,value])=>
      /^finrag-session-v2:[a-f0-9]{64}$/.test(key) && /^[a-f0-9]{64}$/.test(value))`));
    assert.equal(isBook(owner,1).length,mark+1);
    const authorized=requests.length;
    user=null;
    await js("window.beforeNavigation=true");
    await send("Page.reload",{ignoreCache:true});
    await until("!window.beforeNavigation && !!"+q("#auth-gate.open"));
    assert(!await js("!!document.querySelector('.session-main,.view-tab,.cite')"));
    assert.equal(requests.length,authorized);
    user=users[0];
    await start();assert(await active(1));
    await click(source+" .book-select");
    await has(".cite");assert(await active(0));
    await select(2);
    await start();assert(await active(2));
    await click(".book-node:last-child .book-select");
    await has(".cite");assert(await active(1));
    delayBook=true;
    const old=requests.length;
    await click(source+" .book-select");
    await has(".book-node:first-child.active");
    await click(".book-node:last-child .book-select");
    await has(".cite");
    assert(releaseBook);
    releaseBook();delayBook=false;
    await tick();
    assert(await active(1));
    assert(!requests.slice(old).some(r=>r.kind==="/sessions/messages" && r.doc!==owner));
    const noCrypto=await send("Page.addScriptToEvaluateOnNewDocument",{
      source:"Object.defineProperty(window.crypto,'subtle',{value:undefined})"
    });
    ready=".assistant-turn";
    await start();assert(await active(0));await select(2);await privateFree();
    // A missing digest prevents binding the pair at all. Preserve the answer, never attach another turn's sources.
    await has(".assistant-turn .role","textContent.includes('归属待核')");
    await has(".assistant-turn","textContent.includes('两岸的记录')");
    assert(!await js("!!document.querySelector('.cite,.explore-turn,.hit')"));
    ready=".cite";
    await send("Page.removeScriptToEvaluateOnNewDocument",noCrypto);
    await start();assert(await active(1),"temporary fallback cannot overwrite account choice");
    const foreign=requests.length;
    await js(`Object.keys(localStorage).filter(k=>k.startsWith("finrag-session-v2:"))
      .forEach(k=>localStorage.setItem(k,"outside-the-list"))`);
    await start();assert(await active(0));
    assert(requests.slice(foreign).every(r=>!r.sid || r.sid===sid(owner,0)));
    await select(1);
    dropped=true;
    const count=isBook(owner,1).length;
    await start();assert(await active(0));
    assert.equal(isBook(owner,1).length,count);
    dropped=false;
    await start();
    assert(await active(0));
    await select(1);
    user=users[1];
    const turn=requests.length;
    await start();
    assert(await active(0));
    assert(requests.slice(turn).every(r=>!r.sid || r.sid===sid(owner,0)));
    await select(2);
    user=users[0];
    await start();assert(await active(1));
    await privateFree();
    console.log("two books, two users, legacy cleanup, non-first, missing identity, no crypto, unrelated reference, unavailable and late list passed");
  };
  const anchors=async()=>{
    await start();
    const cite=".cite[data-cite-id=sample_1]";
    await click(cite);
    await has("#evidence-hit");
    const count=requests.length;
    const measure=i=>js("("+anchorAt+")("+(i??"")+")");
    const initial=await measure();
    const wheel=async deltaY=>{
      const point=await js("(()=>{const r="+q("#evidence-body")+".getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()");
      const before=(await measure()).top;
      await send("Input.dispatchMouseEvent",{type:"mouseWheel",...point,deltaX:0,deltaY});
      await until(q("#evidence-body")+".scrollTop!=="+before);
      await tick();
    };
    for(const step of [63,601]){
      await wheel(step);
      const start=await measure();
      for(const [w,h] of [[1023,768],[740,768],[739,768],[390,844],[320,700],[801,768],[1440,900]]){
        await size(w,h);await tick();
        const next=await measure(start.offset);
        assert(Math.abs(next.inset-start.inset)<=1,"manual character "+step+" at "+w);
        if(w===1440)assert.equal(next.top,start.top);
      }
      console.log("manual anchor",step,start.offset,start.inset,start.top);
      if(step===63)await shot("manual-return");
    }
    assert.equal(requests.length,count);
    await click(".cite[data-cite-id=sample_0]");
    await has("#evidence-hit","textContent.includes('渡口')");
    await click(cite);
    await has("#evidence-hit","textContent.includes('南岸')");
    assert.equal((await measure()).top,initial.top);
    await size(390,844);await tick();await size(1440,900);await tick();
    assert.equal((await measure()).top,initial.top);
  };
  const catalogs=async()=>{
    await start();
    await click("[data-shelf=notes]");
    await open("#notes-list .open-view","tab");
    await has(".companion[data-kind=note] .book-stream");
    await click(ownerTab);
    await click("[data-shelf=books]");
    await open(source+" .open-view","right");
    await has(other,"textContent.includes('三月渡口')");
    const two=()=>until(q("#reading-stage")+".classList.contains('parallel') && "+q(other)+"?.scrollTop>0");
    const positions=()=>js("["+q("#reader-body")+".scrollTop,"+q(other)+".scrollTop]");
    const readCount=()=>requests.filter(r=>r.kind==="/book/text").length;
    const noteCount=()=>requests.filter(r=>r.kind.startsWith("/notes/")).length;
    await js(q("#reader-body")+".scrollTop=1240;"+q(other)+".scrollTop=870");
    await tick();
    const pair=await positions();
    const reads=readCount(),notes=noteCount();
    catalog="hold";
    await start();
    await two();
    assert.deepEqual(await positions(),pair);
    assert.equal(await js("!!"+q(noteTab)),false);
    assert.equal(noteCount(),notes);
    await shot("delayed-books");
    await click(ownerTab);
    await js(q("#reader-body")+".scrollTop=1530");
    await tick();
    const ownerFocused=q(ownerTab)+"===document.activeElement";
    assert(await js(ownerFocused));
    paused();await has(noteTab);await tick();
    assert(await js(ownerFocused),"late list must keep focus on selected book");
    assert(await js(q(ownerTab)+".getAttribute('aria-pressed')==='true'"));
    assert.deepEqual(await positions(),[1530,pair[1]]);
    assert.equal(readCount(),reads+2);
    assert.equal(noteCount(),notes);
    catalog="503";
    await start();await two();
    await has("#notes-list","textContent.includes('笔记加载失败')");
    assert.equal(await js("!!"+q(noteTab)),false);
    await click("[data-shelf=notes]");
    await shot("catalog-retry");
    catalog="ok";
    await click("#notes-list .retry-notes");
    await has(noteTab);
    assert.equal(readCount(),reads+4);
    assert.deepEqual(await positions(),[1530,pair[1]]);
    assert.equal(noteCount(),notes);
    catalog="absent";
    await start();await two();
    await has("#notes-list","textContent.includes('还没有笔记')");
    assert(!await js("!!"+q(noteTab)));
    catalog="hold";
    await start();await two();
    await click(otherTab+" + .close-view");
    await click("[data-shelf=notes]");
    paused();await has("#notes-list .open-view");
    assert(!await js("!!"+q(otherTab)),"late catalog cannot undo close");
    await open("#notes-list .open-view","tab");
    await has(".companion[data-kind=note] .book-stream");
    await click(ownerTab);
    await click("[data-shelf=books]");
    await open(source+" .open-view","right");
    await two();
    await start();await two();
    const prior=noteCount();
    changed=true;
    await click(source+" .book-select");
    await has("#auth-gate.open");
    paused();await tick();
    assert(!await js("!!document.querySelector('.companion,.view-tab,#notes-list .open-view')"));
    assert.equal(noteCount(),prior);
    user=users[1];changed=false;catalog="ok";
    await start();await has("#notes-list","textContent.includes('还没有笔记')");
    assert(!await js("!!document.querySelector('.companion,.view-tab[data-kind=note]')"));
    assert.equal(noteCount(),prior);
    console.log("held catalog, 503, retry, absent, manual choice, account change, verified books",pair);
  };
  const runs={scopes,anchors,catalogs};
  const chosen=Object.keys(runs).filter(k=>process.argv.includes(k));
  for(const k of chosen.length?chosen:Object.keys(runs))await runs[k]();
  assert.equal(asks.length,0);
  assert(requests.every(r=>r.method==="GET" && users.some(u=>r.account===encodeURIComponent(u.username))));
  console.log("unexpected sends 0");
};
