// Run from the repository root with Node 22+ and a local Chrome installation.
// The only HTTP server is a disposable loopback fixture. No project backend is used.
const fs = require("node:fs");
const {start} = require("./desk_chrome");
const http = require("node:http");
const assert = require("node:assert/strict");
const scenario=["notebook","clips","notes","thinking","composer","reflow","model","account","replay","stream","cites","explore","position","theme","layout","layout_return","workbench","cross_reading","splits","restore","selection","receipts","answer","packets","windows"].find(name=>process.argv.includes("--"+name));
const suite=scenario && require("./desk_"+scenario);
const books = ["河道与聚落.pdf","月光下的田野笔记.epub","城市街巷形态研究.pdf","北岸建筑图谱与测绘方法第二版.docx","木构与石作.md","风与水的地理学.epub","山川之间.pdf"];
const title = books.at(-1);
const line = "沿溪而行，可以看见一条小路从山脚缓缓转向东边，路边是细密的竹林。早年的石桥还在，几道水痕印在桥墩上，记录着每年春天的涨水。";
const selected = "村落的边界并不止于院墙。人们从一座桥走到另一座桥，日常的往来为山与水画出了新的尺度。";
const story = "第一章　水边的村落\n\n清晨，河面上浮起一层很薄的雾。站在老渡口望去，远处的青山像是一页没有完全展开的书。\n\n" +
  line + "\n\n从这里开始，河流离开了狭窄的谷地，在一片平坦的沙洲旁放慢了脚步。房屋依着地势错落排开，临水的一面几乎都有一座小小的埠头。人们在这里洗菜、系船，也在这里等候远行的家人。\n\n" +
  "一座村庄为什么会在这里出现？如果只去寻找一张旧地图，很容易把那些沿着山势起伏的路径当成一根根静止的线。\n\n小路在树荫下向前延伸。午后，竹匠提着新编的筐从那头走过来，遇到撑船的人，便停下来问一问明天的水位。\n\n" +
  (line+"\n\n").repeat(7) + selected + "\n\n" + (line+"\n\n").repeat(64);
const hit = {id:"shore-01",doc_id:title,page:8,text:selected};
const history = [
  {role:"user",content:"河流如何影响了村落的形成？"},
  {role:"assistant",content:"文中从两个角度描写了河流与村落的关系。\n\n- **空间布局**　房屋沿着水岸依次展开，埠头成为每户连接河流的入口。[shore-02 p.3]\n- **日常往来**　渡口和石桥把分散的住处连成一个共同生活的区域。[shore-01 p.8]\n\n河流既塑造了村落的形态，也影响了人与人相遇的方式。",
    hits:[hit,{...hit,id:"shore-02",page:3,text:line}]}
];
const packet=require("./desk_record");
function evidence(message,id) {
  const raw=message.content;
  const refs=message.hits.map(hit=>packet.source(hit));
  return packet.record(id,raw,refs,[[raw,refs.map(ref=>ref.text)]]);
}
history[1].meta={evidence_v1:evidence(history[1],"desk-history")};
let mode="home", asks=[], messages=history.slice(), errors=[];
const server = http.createServer((req,res)=>{
  const url=new URL(req.url,"http://127.0.0.1");
  const route=url.pathname, doc=url.searchParams.get("doc_id");
  const json=(data,code=200)=>{res.writeHead(code,{"Content-Type":"application/json"});res.end(JSON.stringify(data));};
  if(mode===scenario && suite.fixture(url,req,res,messages)) return;
  if(route==="/" || require("./desk_assets").has(route) || /^\/static\/(?:js\/|css\/)?[\w.-]+\.(js|css)$/.test(route)){
    const f=route==="/"? "static/index.html":route.slice(1);
    if(!fs.existsSync(f)) return json({},404);
    const type={html:"text/html",js:"text/javascript",css:"text/css"}[f.split(".").pop()];
    res.writeHead(200,{"Content-Type":type+"; charset=utf-8","Cache-Control":"no-store"});
    return res.end(fs.readFileSync(f));
  }
  if(route==="/auth/me") return mode==="login"?json({},401):json({user:{username:"林川"}});
  if(route==="/library") return mode==="failure"?json({},503):json({ok:true,publication_protocol:1,books:mode==="empty"?[]:books.map((name,i)=>({name,version:"a".repeat(64),size:590700*(i+1),suffix:"."+name.split(".").pop()}))});
  if(route==="/book/text") {
    const text=doc===title?story:doc+"\n\n"+(line+"\n\n").repeat(50);
    res.setHeader("X-Document-Version","a".repeat(64));
    return json({ok:true,doc_id:doc,text,char_count:text.length});
  }
  if(route==="/book/locate"){
    const first=url.searchParams.get("chunk_id")===hit.id;
    const book=doc===title?story:doc+"\n\n"+(line+"\n\n").repeat(50);
    const span=first?selected:line;
    const start=book.indexOf(span);
    return json({ok:true,doc_id:doc,start,end:start+span.length,page:first?8:3,chunk_id:url.searchParams.get("chunk_id"),
      char_count:book.length,span_sha256:require("node:crypto").createHash("sha256").update(span).digest("hex")});
  }
  if(route==="/book/pages") {
    res.setHeader("X-Document-Version","a".repeat(64));
    return json({ok:true,pages:doc.endsWith(".pdf")?38:0});
  }
  if(route==="/sessions") return json({sessions:doc===title && mode!=="new"?[
    {session_id:"one",title:"河流与村落的形成",messages:2},{session_id:"two",title:"渡口的历史作用",messages:1}]:[]});
  if(route==="/sessions/new") return json({session_id:"new"});
  if(route==="/sessions/messages") return json({ok:true,messages:url.searchParams.get("session_id")==="one"?messages:[]});
  if(route==="/notes") return json({notes:[{id:"n",title:"溪流与聚落选址",source:"研读笔记"}]});
  if(route==="/notes/n") return json({ok:true,note:{title:"溪流与聚落选址",body:line}});
  if(route==="/ask" || route==="/tutor"){
    asks.push([route,Object.fromEntries(url.searchParams)]);
    const source={id:"cross-01",doc_id:books[0],page:3,text:line};
    const text="见原文 [cross-01 p.3]";
    const answer={role:"assistant",content:text,hits:[source]};
    const data=evidence(answer,"desk-"+messages.length);
    answer.meta={evidence_v1:data};
    messages.push({role:"user",content:url.searchParams.get("problem")},answer);
    res.writeHead(200,{"Content-Type":"text/event-stream"});
    return res.end("event: sources\ndata: "+JSON.stringify([source])+"\n\nevent: token\ndata: "+text+"\n\nevent: evidence\ndata: "+JSON.stringify(data)+"\n\nevent: done\ndata: ok\n\n");
  }
  if(route==="/notebook") return json({ok:true,notes:[],total:0,books:[],tags:[]});
  if(route==="/favicon.ico") return res.writeHead(204).end();
  errors.push(route);
  json({},404);
});

let origin;
async function checkDesk(){
  const {send,navigate,close}=await start(origin,errors);
  const js=async expression=>{
    const {result,exceptionDetails}=await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true});
    if(exceptionDetails)throw Error(exceptionDetails.exception?.description||expression);
    return result.value;
  };
  const settle=()=>js("new Promise(r=>requestAnimationFrame(()=>r(true)))");
  async function until(condition){
    const start=Date.now();
    while(!await js(condition)) {
      if(Date.now()-start>3000) throw Error(condition+" "+JSON.stringify(errors));
      await settle();
    }
    await settle();
  }
  const size=async(width,height)=>{
    await send("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:false});
    await settle();
  };
  const click=async selector=>{
    const at=await js("(()=>{const el=document.querySelector("+JSON.stringify(selector)+");if(!el)return null;el.scrollIntoView({block:'nearest'});const r=el.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()");
    assert(at?.x>0&&at.y>0,selector);
    await send("Input.dispatchMouseEvent",{...at,type:"mousePressed",button:"left",clickCount:1});
    await send("Input.dispatchMouseEvent",{...at,type:"mouseReleased",button:"left",clickCount:1});
    await settle();
  };
  const load=async(name,w,h)=>{
    mode=name;
    await size(w,h);
    await navigate(origin+"/?mode="+name);
    await until("location.search==='?mode="+name+"' && document.readyState==='complete' && !!document.querySelector('"+
      (name==="login"?".auth-gate.open":name==="failure"||name==="empty"?".library-notice":name==="new"?".invitation":
        name==="cites"||name==="answer"||name==="packets"||name==="windows"||name==="restore"?".session-item.active":".cite")+"')");
  };
  const images=[];
  const shot=async name=>{
    if(!process.argv.slice(2).includes(name))return;
    const {data}=await send("Page.captureScreenshot",{format:"jpeg",quality:86});
    images.push("image:"+name+":"+data);
  };
  try {
    const press=async (key,code=key)=>{
      for(const type of ["keyDown","keyUp"]) await send("Input.dispatchKeyEvent",{type,key,code,
        windowsVirtualKeyCode:{Escape:27,ArrowRight:39,Enter:13,Home:36}[key]});
      await settle();
    };
    const drag=async (id,amount)=>{
      const at=await js("(()=>{const b=document.querySelector('#split-"+id+"').getBoundingClientRect();return {x:b.x+b.width/2,y:b.y+b.height/2}})()");
      for(const type of ["mousePressed","mouseMoved","mouseReleased"]){
        await send("Input.dispatchMouseEvent",{type,x:at.x+(type==="mousePressed"?0:amount),y:at.y,
          button:"left",buttons:type==="mouseReleased"?0:1,clickCount:1});
      }
      await settle();
    };
    const inspect=async label=>{
      const m=await js(`(()=>{
        const q=s=>document.querySelector(s), body=q('#reader-body'), style=getComputedStyle(body);
        const proof=q('#evidence-body'), mark=q('#evidence-hit');
        const w=el=>el.clientWidth;
        return {width:innerWidth, height:innerHeight, panel:document.documentElement.dataset.panel,
          page:document.documentElement.scrollWidth, main:Math.round(w(body)-parseFloat(style.paddingInlineStart)-parseFloat(style.paddingInlineEnd)),
          book:w(q('#shelf')), right:w(q('#assistant')), weight:style.fontWeight,
          shelf:q('#book-list').clientHeight, evidence:proof.clientHeight, mark:mark?.offsetHeight,
          top:body.scrollTop, overflow:['.app','.workspace-main','#reader','#assistant','#thread','#sources-list','#evidence-body','#book-list','.ask-block','.bar']
            .filter(s=>q(s).scrollWidth>q(s).clientWidth+1)};
      })()`);
      console.log(label,JSON.stringify(m));
      assert(m.width===m.page && !m.overflow.length);
      if(m.main>0) assert(m.main>=265 && m.weight==="400");
      return m;
    };
    const tab=name=>click(".mobile-tabs [data-go="+name+"]");
    const text=s=>send("Input.insertText",{text:s});
    if (suite) {
      await suite.check({send,js,load,drag,click,settle,size,until,tab,text,shot,selected,asks,press,navigate,origin});
      assert.deepEqual(errors,[]);
      console.log(suite.label || "Reflow","checks passed. Unexpected requests and browser errors: 0");
      return;
    }
    if (process.argv.includes("--preview")) {
      await load("home",1440,900);
      await shot("home");
      await click(".primary [data-go=library]");
      await shot("shelf");
      await click("#resume");
      await size(1280,800);
      await shot("reading");
      await click("#open-settings");
      await shot("settings");
      await click("#close-settings");
      await size(1024,768);
      await click(".cite[data-cite-page='8']");
      await until("!!document.querySelector('#evidence-hit')");
      await shot("cite1024");
      await size(390,844);
      await tab("reader");
      await shot("mobile");
      await tab("library");
      await shot("library");
      await tab("chat");
      await shot("mobilechat");
      await click(".cite[data-cite-page='8']");
      await until("!!document.querySelector('#evidence-hit')");
      await shot("cite390");
      await load("new",1280,800);
      await shot("emptychat");
      await load("empty",390,844);
      await shot("empty");
      await load("login",390,844);
      await shot("login");
      assert.deepEqual(errors,[]);
      console.log("Preview ready. Unexpected requests and browser errors: 0");
      return;
    }
    await load("home",1440,900);
    await shot("home");
    await click(".primary [data-go=library]");
    await shot("shelf");
    await click("#book-search");
    await text("木构");
    assert.equal(await js("document.querySelectorAll('.book-node:not([hidden])').length"),1);
    await press("Escape");
    if(await js("document.documentElement.dataset.panel==='library'"))await click("#resume");
    await click("#problem");
    await text("暂存的草稿");
    await drag("left",55);
    await drag("right",-34);
    let m=await inspect("drag");
    assert(m.book===319 && m.right===406);
    await press("ArrowRight");
    assert.equal((await inspect("key")).right,398);
    await click("#toggle-left");
    await click("#focus-mode");
    m=await inspect("focus");
    assert(!m.book && !m.right);
    await press("Escape");
    m=await inspect("restore");
    assert(!m.book && m.right===398);
    await click("#toggle-left");
    await click("#toggle-right");
    assert(!(await inspect("hideRight")).right);
    await click("#toggle-right");
    await click("#open-settings");
    await shot("settings");
    await press("Escape");
    assert(await js("document.activeElement.id==='open-settings' && document.querySelector('#problem').value==='暂存的草稿'"));
    await click("#type-settings");
    await js("for(const [k,v] of Object.entries({size:21,line:2.1,font:'sans'})){const el=document.querySelector('[name='+k+']');el.value=v;el.dispatchEvent(new Event('input',{bubbles:true}));}");
    await click("[name=theme][value=night]");
    await press("Escape");
    assert(await js("document.activeElement.id==='type-settings' && document.querySelector('#problem').value==='暂存的草稿'"));
    await js("document.querySelector('#reader-body').scrollTop=620");
    await settle();
    await load("reload",1440,900);
    await until("document.querySelector('#reader-body').scrollTop>610");
    assert(await js("getComputedStyle(document.querySelector('#reader-body')).fontSize==='21px' && document.documentElement.dataset.theme==='night'"));
    m=await inspect("reload");
    assert(m.book===319 && m.right===398);
    await shot("night");
    await click("#type-settings");
    await click("#reset-prefs");
    await press("Escape");
    await js("document.querySelector('#reader-body').scrollTop=0");
    await settle();
    await click("#problem");
    await text("草稿留在原会话");
    for(const [w,h] of [[1440,900],[1280,800],[1101,800],[1100,800],[1025,768],[1024,768],[1023,768],
                       [801,768],[800,768],[799,768],[390,844],[360,800],[320,700]]) {
      await size(w,h);
      if(w<1024) await tab("reader");
      else await click("#assistant [data-go=chat]");
      await js("document.querySelector('#reader-body').scrollTop=0");
      await settle();
      if(w===1280) await shot("reading");
      if(w===390) await shot("mobile");
      await js("document.querySelector('#reader-body').scrollTop=206");
      await settle();
      const before=await inspect("read");
      assert(before.main>=265 && before.top===206);
      if(w<1024) await tab("chat");
      if(w===390) await shot("mobilechat");
      await click(".cite[data-cite-page='8']");
      await until("!!document.querySelector('#evidence-hit')");
      await until("(()=>{let r=document.querySelector('#evidence-hit').getBoundingClientRect(),b=document.querySelector('#evidence-body').getBoundingClientRect();return r.top>=b.top-1&&r.bottom<=b.bottom+1})()");
      const located=await inspect("cite");
      assert(located.evidence>=located.mark && located.evidence>150);
      if(w===390||w===1024||w===1280) await shot("cite"+w);
      if(w<1024) await tab("reader");
      const after=await js("document.querySelector('#reader-body').scrollTop");
      assert(Math.abs(before.top-after)<=2);
      assert.equal(await js("document.querySelector('#problem').value"),"草稿留在原会话");
      if(w<1024) await tab("sources");
      await click("#sync-to-mid");
      await until("document.querySelector('#reader-body').scrollTop>400");
      if(w===390) {
        await tab("library");
        await shot("library");
        assert((await inspect("library")).shelf>400);
      }
    }
    await size(1280,800);
    await click("#assistant [data-go=chat]");
    await click(".session-item:not(.active) .session-main");
    await until("document.querySelector('#problem').value===''");
    await click(".session-item:not(.active) .session-main");
    await until("document.querySelector('#problem').value==='草稿留在原会话'");
    await click(".book-node:first-child .book-select");
    await until("document.querySelector('#current-book-title').title==='河道与聚落.pdf'");
    assert.equal(await js("document.querySelector('#problem').value"),"");
    await click(".book-node:last-child .book-select");
    await until("document.querySelector('#problem').value==='草稿留在原会话'");
    await click("#add-book");
    await click(".mention-item");
    assert(await js("(()=>{const b=document.querySelector('#go'),r=b.getBoundingClientRect();return b.contains(document.elementFromPoint(r.x+10,r.y+10)) && !b.disabled})()"));
    await click("#deep-ask");await click("#go");
    await until("!!document.querySelector('.answer .cite')");
    assert.equal(asks.length,1);
    assert.equal(asks[0][0],"/tutor");
    assert.equal(asks[0][1].doc_ids,title+","+books[0]);
    assert.equal(asks[0][1].session_id,"one");
    assert(await js("document.querySelector('#scope-chips').hidden"));
    const stayed=await js("document.querySelector('#reader-body').scrollTop");
    await click(".answer .cite");
    await until("!!document.querySelector('#evidence-hit') && document.querySelector('#sync-to-mid').disabled");
    assert.equal(await js("document.querySelector('#evidence-hit').textContent"),line);
    assert.equal(await js("document.querySelector('#reader-body').scrollTop"),stayed);
    assert.equal(await js("document.querySelector('#current-book-title').title"),title);
    assert(await js("document.querySelector('#shelf').hidden && !document.querySelector('#sources').hidden"));
    await click("#toggle-left");
    assert(await js("document.querySelector('#shelf').clientWidth===264 && document.querySelector('#sources').hidden"));
    assert.equal(await js("document.querySelector('#reader-body').scrollTop"),stayed);
    await click("#open-import-top");
    await until("document.querySelector('#import-drawer').classList.contains('open')");
    await shot("upload");
    await press("Escape");
    assert(await js("document.activeElement.id==='open-import-top'"));
    await click("[data-shelf=notes]");
    await click("#notes-list button");
    await until("document.querySelector('#note-sheet').classList.contains('open')");
    await press("Escape");
    await load("new",1280,800);
    await shot("emptychat");
    await load("empty",390,844);
    await shot("empty");
    assert.equal(await js("[...document.querySelectorAll('#open-import,#open-import-top,.choose-import')].filter(x=>x.offsetWidth>0).length"),1);
    assert(await js("document.querySelector('.mobile-tabs [data-go=chat]').disabled"));
    await click(".choose-import");
    await until("document.querySelector('#import-drawer').classList.contains('open')");
    await press("Escape");
    await load("failure",1280,800);
    await shot("failure");
    await load("login",390,844);
    await shot("login");
    assert.deepEqual(errors,[]);
    console.log("Checks passed. Unexpected requests and browser errors: 0");
  } finally {
    await close();
    for(const img of images) console.log(img);
  }
}
async function main(){
  if (scenario==="replay") {
    origin=suite.origin;
    assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(origin));
  } else {
    await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
    origin="http://127.0.0.1:"+server.address().port;
  }
  await checkDesk();
}
const watchdog=setTimeout(()=>process.exit(2),80000);
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>{
  suite?.dispose?.();
  clearTimeout(watchdog);
  if (server.listening) {server.close();server.closeAllConnections();}
});
