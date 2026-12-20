// node tests/desk_browser.js --splits
const assert=require("node:assert/strict");
const workspace=require("./desk_workbench");
const notes=[
  {id:"dock",title:"船期的变化",tags:["时刻"]},
  {id:"lake",title:"两岸通信",doc_id:"南岸年鉴与航道观察.pdf"},
  {id:"guide",title:"对照索引"},
  ...Array.from({length:28},(_,i)=>({id:"free"+i,title:"阅读计划"+(i+1)})),
  {id:"links",title:"两本书的对照",origins:[{doc:"上册.pdf"},{doc:"下册.pdf"}],tags:["比较"]}
];

const extra=["西河水位.txt","东湖航线.txt"];
let empty=false;
exports.label="Reading layouts";
exports.fixture=(url,req,res)=>{
  const reply=data=>{
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({ok:true,...data}));
    return true;
  };
  if (url.pathname==="/library") {
    if (empty) return reply({books:[]});
    return workspace.fixture(url,req,{writeHead(){},end(raw){
      const {books}=JSON.parse(raw);
      books.splice(1,0,...extra.map(name=>({name,suffix:".txt",size:1270})));
      reply({books});
    }});
  }
  const doc=url.searchParams.get("doc_id");
  if (url.pathname==="/book/text" && extra.includes(doc))
    return reply({doc_id:doc,text:(doc+"的记录。\n\n").repeat(100)});
  if (!url.pathname.startsWith("/notes")) return workspace.fixture(url,req,res);
  if (url.pathname==="/notes") return reply({notes,complete:true,skipped:0});
  const item=notes.find(n=>url.pathname==="/notes/"+n.id);
  return reply({note:{...item,body:(item.title+"的记录在这里。\n\n").repeat(100)}});
};

exports.check=async({js,load,send,click,settle,until,size,shot,asks,text,press,navigate,origin})=>{
  const q=s=>"document.querySelector("+JSON.stringify(s)+")";
  const rect=s=>js(q(s)+".getBoundingClientRect().toJSON()");
  const count=s=>js("document.querySelectorAll("+JSON.stringify(s)+").length");
  const pane=".reading-view:not([hidden])";
  const current=pane+"[data-active]";
  const book=".companion[data-kind=book]";
  const move=(type,x,y)=>send("Input.dispatchMouseEvent",{type,x,y,button:"left",
    buttons:type==="mouseReleased"?0:1,clickCount:1});
  const tick=async()=>{await settle();await settle()};
  const start=async s=>{
    const r=await rect(s);
    await move("mousePressed",r.left+r.width/2,r.top+r.height/2);
  };
  const drop=async(s,target,dx,dy,label)=>{
    const box=await rect(target);
    const x=box.left+box.width*dx,y=box.top+box.height*dy;
    await start(s);
    await move("mouseMoved",x,y);
    await tick();
    assert.equal(await js(q(".drop-preview")+".textContent"),label);
    assert(await count(".reading-card"));
    const expected=await rect(".drop-preview");
    await move("mouseReleased",x,y);
    await tick();
    assert.equal(await count(".reading-card,.drop-preview"),0);
    const actual=await rect(current);
    for (const k of ["x","y","width","height"]) assert(Math.abs(expected[k]-actual[k])<1.1,label+" "+k);
  };
  const open=async()=>{
    await load("splits",1440,900);
    await until(q("#reader-body")+".textContent.includes('三月南岸')");
  };
  await open();
  await click("#problem");await text("对照一下");
  const scope=await js(q("#scope-name")+".title");
  await drop(".book-select",current,.94,.5,"右侧并读");
  await click("[data-shelf=notes]");
  const filterGroup=async value=>{
    await js("(()=>{const f="+q("#note-category")+";f.value="+JSON.stringify(value)+";f.dispatchEvent(new Event('change'))})()");
    await tick();
  };
  for (const group of ["book:上册.pdf","book:下册.pdf","tag:比较"]) {
    await filterGroup(group);
    assert.equal(await count("#notes-list li:not([hidden])"),1);
    assert.equal(await js(q("#notes-list li:not([hidden]) [data-note-id]")+".dataset.noteId"),"links");
  }
  await filterGroup("unbound");
  assert.equal(await count("#notes-list li:not([hidden])"),30);
  await filterGroup("");
  await click("#note-search");await text("时刻");
  assert.equal(await count("#notes-list li:not([hidden])"),1);
  await press("Escape");
  await until(q("#note-search")+".value===''");
  await drop("[data-note-id=dock]",book,.5,.90,"下方并读");
  await drop("[data-note-id=lake]",".reading-view:not(.companion)",.5,.08,"上方并读");
  assert.equal(await count(pane),4);
  const main=await rect("#split-books");
  const x=main.x+main.width/2,y=main.y+main.height/2;
  assert.equal(await js("document.elementFromPoint("+x+","+y+").id"),"split-books");
  await start("#split-books");
  await move("mouseMoved",x+57,y);
  await move("mouseReleased",x+57,y);
  await tick();
  assert(Math.abs((await rect("#split-books")).x-main.x-57)<1.1);
  const bar="#split-books-1",before=(await rect(bar)).y;
  await js(q(bar)+".focus()");
  await press("ArrowDown");
  assert.equal((await rect(bar)).y,before+16);
  assert.equal(await js(q("#problem")+".value"),"对照一下");
  await shot("quad");
  await drop("[data-note-id=guide]",book,.07,.5,"新标签");
  assert.equal(await count(pane),1);
  assert.equal(await count(".view-tab"),5);
  await click(".view-tab[data-owner]");
  assert.equal(await count(pane),4);
  await size(320,740);await tick();
  assert.equal(await count(pane),1);
  await click(".mobile-tabs [data-go=library]");
  await click("[data-shelf=notes]");
  await click("#notes-list .open-view");
  assert.equal(await count(".view-choices [data-open=right]"),0);
  await press("Escape");
  await click(".mobile-tabs [data-go=reader]");
  await size(1440,900);await tick();
  assert.equal(await count(pane),4);
  await open();
  await until("document.querySelectorAll('"+pane+"').length===4");
  assert(Math.abs((await rect("#split-books")).x-main.x-57)<1.1);
  assert.equal((await rect(bar)).y,before+16);
  await click(".view-tab[data-owner]+.close-view");
  assert.equal(await count(pane),3);
  assert.equal(await js(q("#scope-name")+".title"),scope);
  assert((await rect("#scope-name")).width>20);
  await click(".view-tab[data-kind=book]+.close-view");
  assert.equal(await count(pane+"[data-kind=note]"),2);
  await shot("notesOnly");
  await click("[data-shelf=books]");
  await click(".book-node:last-child .book-select");
  await drop(".book-select",current,.06,.5,"左侧并读");
  await drop(".book-node:nth-child(2) .book-select",book,.5,.09,"上方并读");
  await drop(".book-node:nth-child(3) .book-select",".reading-view:not(.companion)",.5,.93,"下方并读");
  await until("document.querySelectorAll('.companion[data-kind=book] article.book-stream').length===3");
  assert.equal(await count(pane),4);
  assert.equal(await count(pane+"[data-kind=note]"),0);
  await shot("fourBooks");
  empty=true;
  await navigate(origin+"/?mode=splits&empty=true");
  await until("document.querySelector('.library-notice') && document.querySelector('[data-note-id=dock]')");
  await click("[data-shelf=notes]");
  await click("#note-search");await text("时刻");
  await press("Escape");
  assert.equal(await js("document.documentElement.dataset.panel"),"library");
  assert.equal(await js(q("#note-search")+".value"),"");
  await click("[data-note-id=dock]");
  await until(q(current+" article")+"?.textContent.includes('船期的变化')");
  assert(await js(q("#problem")+".disabled"));
  await click(".primary [data-go=library]");
  await click(".primary [data-go=reader]");
  assert.equal(await count(pane+"[data-kind=note]"),1);
  await shot("standalone");
  assert.equal(asks.length,0);
};
