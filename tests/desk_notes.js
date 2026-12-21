// Independent desk_browser scenario. Inject name "notes" in the isolated test launcher only.
const assert = require("node:assert/strict");
const layout = require("./desk_layout");
const rows = [{id:"a",title:"左岸"}, {id:"b",title:"右岸"}];
let mode="mixed", pending, writes=0, details=0;
exports.label="Note receipts";
exports.fixture=(url,req,res)=>{
  const path=url.pathname;
  if (path==="/notebook") {
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({ok:true,notes:rows,books:[],tags:[],total:rows.length,skipped:0}));
    return true;
  }
  if (!path.startsWith("/notes")) return layout.fixture(url,req,res);
  const reply=(value,status=200)=>{
    res.writeHead(status,{"Content-Type":"application/json"});
    res.end(JSON.stringify(value));
    return true;
  };
  if (req.method==="POST") {
    writes++;
    req.resume();
    return reply({ok:false,status:"unconfirmed"},500);
  }
  if (path==="/notes") {
    if (mode==="io") return reply({ok:false,status:"unavailable"},503);
    const notes=mode==="mixed"?rows:mode==="limited"?rows.slice(1):[];
    return reply({ok:true,notes,skipped:mode==="limited"?0:1,complete:mode!=="limited"});
  }
  details++;
  if (path==="/notes/a") {
    if (mode==="bad") return reply({ok:false,status:"missing"},404);
    const send=()=>reply({ok:true,note:{...rows[0],body:"左岸正文"}});
    if (mode!=="slow") return send();
    pending=send;
    return true;
  }
  if (path==="/notes/b") return reply({ok:true,note:{...rows[1],body:"右岸正文"}});
  return reply({},404);
};

exports.check=async({load,click,js,settle,until,asks})=>{
  const text=async(selector,part)=>until("document.querySelector("+JSON.stringify(selector)+")?.textContent.includes("+JSON.stringify(part)+")");
  const status=(part)=>text("#notes-list",part);
  const retry=()=>click("#notes-list .retry-notes");
  const count=selector=>js("document.querySelectorAll("+JSON.stringify(selector)+").length");
  await load("notes",1440,900);
  await click("[data-shelf=notes]");
  await status("1 份笔记未能读取");
  assert.equal(await count("[data-note-id]"),2);
  mode="slow";
  await click("[data-note-id=a] ~ .manage-entry");
  await click("[data-note-id=b] ~ .manage-entry");
  await text("#note-sheet-body","右岸正文");
  assert.ok(pending);
  pending();
  await settle();
  await settle();
  assert.equal(await count("#notes-list [data-note-id=b].active"),1);
  await click("#close-note-sheet");
  mode="mixed";
  await click("#notes-list .open-view");
  await click("[data-open=tab]");
  await text(".companion article","左岸正文");
  assert.equal(details,3);
  mode="limited";
  await retry();
  await status("未扫完");
  await text(".companion article","尚未核实");
  assert.equal(await count(".view-tab[data-kind=note][aria-pressed=true]"),1);
  mode="io";
  await retry();
  await status("加载失败");
  assert.equal(details,3);
  mode="bad";
  await retry();
  await status("未能读取");
  assert.equal(await count("[data-note-id]"),0);
  await click(".companion article button");
  await text(".companion article","暂时无法打开");
  assert.equal(details,4);
  mode="mixed";
  await retry();
  await until("document.querySelector('[data-note-id=a]')");
  await click(".clip-note");
  await click(".clip-editor [type=submit]");
  await text(".clip-editor [role=status]","未确认");
  await status("未能读取");
  assert.equal(writes,1);
  assert.equal(asks.length,0);
};
