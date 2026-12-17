const results=[];
const messages=doc=>Array.from({length:80},(_,i)=>({
  role:i%2?"assistant":"user",content:doc+" 第"+i+"行 海岸观察。潮汐时间和风向。"
}));
const equal=(x,y)=>assert.deepEqual(JSON.parse(JSON.stringify(x)),y);
const idle=async()=>{await flush();await flush();};
const booksNow=()=>sample?.begin.body??shelf();
const deleted=()=>packet(sample?.delete,reply(200,{
  ok:true,doc_id:a,mode:"remove",job_id:"j1",revision:2,removed_file:false
}));
const absent=()=>packet(sample?.end,listing(rev,[b]));
const database=async()=>desk(booksNow(),true);
async function scenario(group,name,fn) {
  const row={group,case:name};
  results.push(row);
  let d;
  try {
    d=await database();
    assert.equal(d.state.currentSessionId,a);
    await fn(d,row);
    equal(d.snap().errors,[]);
    assert(!d.calls.some(c=>/ask|tutor|create/.test(c[1])));
  } catch(error){row.error=error.stack;}
  if(d){
    const {draft,selected,shown,scope,status,action,msg,toast,sid,passage}=d.snap();
    Object.assign(row,{draft,selected,shown,scope,status,action,msg,toast,sid,passage,
      calls:d.calls.map(([m,p,n,t])=>[m,p,n,t])});
  }
}
const catalogCase=(name,fn)=>scenario("catalog",name,fn);
const go=async(d,name,text="正文 · "+name)=>{
  d.texts.push(content(name,text));
  await d.library.setSelectedBook(name);
  await idle();
};
const once=(d,path)=>assert.equal(d.calls.filter(c=>c[1]===path).length,1,path);
async function review(d,response,first=sample?.old,fields={}) {
  d.posts.push(packet(first,reply(409,{
    ok:false,job_id:"j1",committed:true,status:"deleted",availability:"deleted"
  })));
  d.gets.push(packet(sample?.detail,receipt("put",{
    current:false,status:"deleted",availability:"deleted",...fields
  })));
  d.lists.push(response);
  begin(d,"put");
  await d.tick(2100);
  assert.equal(d.action()?.textContent,"查进度");
  check(d,"put");
  await idle();
  once(d,"/upload");
  once(d,"/upload/status");
  const [post,lookup]=d.calls.filter(c=>c[1].startsWith("/upload"));
  assert.equal(post[5],lookup[5]);
  assert.equal(lookup[2],first?.body.job_id??"j1");
}
function cleared(d,remaining) {
  const r=d.snap();
  equal(r.shown,remaining);
  assert.notEqual(r.selected,a);
  assert.notEqual(r.text,"旧正文");
  assert(!d.cache.has(a));
  assert(!r.passage&&!r.live&&!r.located);
  assert(!r.scope.includes(a));
  if(remaining.length){
    assert.equal(r.selected,b);
    assert.equal(r.sid,b);
    assert.equal(r.text,"新页");
    assert(!r.draft);
    assert(d.state.sessionReady);
  }else assert(!r.selected&&!r.text&&!r.sid&&d.get("problem").disabled);
}
await catalogCase("retired-current",async (d,row)=>{
  d.texts.push(content(b,"新页"));
  await review(d,absent());
  once(d,"/library");
  cleared(d,[b]);
  assert(!d.snap().action);
  assert(d.snap().msg.includes("已删除"));
  row.afterCheck={selected:d.snap().selected,shown:d.snap().shown,text:d.snap().text,
    message:d.snap().msg,routes:d.calls.map(c=>c[1])};
  d.lists.push(listing(newer));await d.library.refreshLibrary();await idle();
  await go(d,a,"同名新书");
  assert.equal(d.snap().draft,"待发问题");
  assert(!d.snap().passage);
});
await catalogCase("retired-recheck",async d=>{
  await review(d,reply(503,{}));
  assert.equal(d.action()?.textContent,"核对书库");
  assert(d.snap().msg.includes("未刷新"));
  d.lists.push(absent());d.texts.push(content(b,"新页"));
  d.action().click();await idle();
  cleared(d,[b]);once(d,"/upload");once(d,"/upload/status");
  assert(!d.snap().action);
});
await catalogCase("retired-after-switch",async d=>{
  const held=defer();
  await review(d,held.wait);
  await go(d,b);
  d.get("problem").value="后来写的";
  held.resolve(absent());await idle();
  assert.equal(d.snap().selected,b);
  assert.equal(d.snap().draft,"后来写的");
  assert.equal(d.snap().text,"正文 · "+b);
});
await catalogCase("retired-after-account",async d=>{
  const held=defer();await review(d,held.wait);
  d.clearAccountState();d.state.currentUser={username:"另一位读者"};
  d.get("problem").value="新读者";held.resolve(absent());await idle();
  assert.equal(d.snap().draft,"新读者");
  assert(!d.snap().queue&&!d.snap().text&&!d.snap().selected);
});
if(!sample){
  await catalogCase("last-retired",async d=>{
    await review(d,listing(rev,[]));cleared(d,[]);
    assert(!d.snap().action);once(d,"/library");
  });
  for (const remain of [[b],[]])await catalogCase("delete-current-"+remain.length,async d=>{
    d.deletes.push(deleted());d.lists.push(listing(rev,remain));
    if(remain.length)d.texts.push(content(b,"新页"));
    d.remove();await idle();once(d,"/library/delete");cleared(d,remain);
  });
  await catalogCase("delete-mention",async d=>{
    d.scope.renderScopeChips();
    d.deletes.push(reply(200,{...deleted().data,doc_id:b}));
    d.lists.push(listing(rev,[a]));d.remove(b);await idle();
    once(d,"/library/delete");
    assert.equal(d.snap().text,"旧正文");
    assert.equal(d.snap().draft,"待发问题");
    assert.equal(d.snap().passage,"旧正文");
    equal(d.snap().scope,[]);
    assert(d.get("scope-chips").hidden);
  });
  await catalogCase("delete-other-while-away",async d=>{
    const del=defer();d.deletes.push(del.wait);d.remove();
    await go(d,b);d.get("problem").value="保留";
    d.state.scopeBooks=[a];d.lists.push(absent());del.resolve(deleted());await idle();
    assert.equal(d.snap().draft,"保留");
    assert.equal(d.snap().selected,b);equal(d.snap().scope,[]);
  });
  await catalogCase("delete-while-away-rebuild",async d=>{
    const del=defer();d.deletes.push(del.wait);d.remove();await idle();
    await go(d,b);
    d.lists.push(absent());del.resolve(deleted());await idle();
    d.lists.push(listing(newer));await d.library.refreshLibrary();await idle();
    await go(d,a,"正文换代");
    assert.equal(d.snap().text,"正文换代");
    assert.equal(d.snap().draft,"待发问题");assert(!d.snap().passage);
    once(d,"/library/delete");
  });
  await catalogCase("delete-saved-mention",async d=>{
    d.lists.push(listing(rev,[a,b,"丙.pdf"]));await d.library.refreshLibrary();await idle();
    await go(d,"丙.pdf");
    d.deletes.push(reply(200,{...deleted().data,doc_id:b}));
    d.lists.push(listing(rev,[a,"丙.pdf"]));d.remove(b);await idle();
    d.lists.push(listing(rev,[a,b,"丙.pdf"]));await d.library.refreshLibrary();await idle();
    await go(d,a,"旧正文");
    assert.equal(d.snap().draft,"待发问题");
    assert.equal(d.snap().passage,"旧正文");equal(d.snap().scope,[]);
    once(d,"/library/delete");
  });
  await catalogCase("unconfirmed",async d=>{
    d.deletes.push("lost");d.remove();await d.tick(4000);
    once(d,"/library/delete");assert.equal(d.calls.length,1);
    assert.equal(d.snap().selected,a);assert.equal(d.snap().text,"旧正文");
    assert.equal(d.snap().draft,"待发问题");
    assert(d.snap().toast.includes("未确认"));
  });
  await catalogCase("confirmed-but-list-fails",async d=>{
    d.deletes.push(deleted());d.lists.push(reply(500,{}));d.remove();await idle();
    assert(d.snap().toast.includes("未刷新"));
    assert(!d.state.selectedBook || !d.state.sessionReady);
    d.lists.push(absent());d.texts.push(content(b,"新页"));
    select(d).querySelector(".book-delete").click();await idle();
    once(d,"/library/delete");
    assert(!d.snap().shown.includes(a));
  });
  await catalogCase("withdrawal-after-replacement",async d=>{
    const held=defer();
    d.posts.push(reply(409,{ok:false,job_id:"j1",committed:true,status:"deleted",availability:"deleted"}));
    d.gets.push(held.wait);begin(d,"put");await d.tick(2100);check(d,"put");await idle();
    d.lists.push(listing(newer));
    await d.library.refreshLibrary();
    d.texts.push(content(a,"更新版"));await d.library.publicationReady(a);
    d.lists.push(absent());
    held.resolve(receipt("put",{status:"deleted",availability:"deleted",current:false}));await idle();
    assert.equal(d.snap().text,"更新版");assert.equal(d.snap().selected,a);
    assert.equal(d.snap().draft,"待发问题");once(d,"/upload");once(d,"/upload/status");
  });
  await catalogCase("missing-version-contract",async d=>{
    await review(d,reply(200,books(b)));
    assert.equal(d.snap().selected,a);assert.equal(d.snap().draft,"待发问题");
    assert.equal(d.snap().action,"核对书库");
  });
  await catalogCase("confirmed-stale-button",async d=>{
    d.deletes.push(deleted());d.lists.push(reply(503,{}));d.remove();await idle();
    assert(d.snap().toast.includes("未刷新"));
    d.lists.push(absent());
    select(d).querySelector(".book-select").click();await idle();
    equal(d.calls.map(c=>c[1]),["/library/delete","/library","/library"]);
    assert(!d.state.selectedBook&&!d.snap().shown.includes(a));
  });
  await catalogCase("retired-same-name-listed",async d=>{
    d.texts.push(content(a,"另一版本"));
    await review(d,listing(newer));
    assert.equal(d.snap().selected,a);
    once(d,"/library");assert(!d.calls.some(c=>c[1]==="/book/text"));
    assert.equal(d.snap().draft,"待发问题");
  });
  await catalogCase("rebuild-before-old-query",async d=>{
    const old=defer();d.deletes.push(old.wait);d.remove();
    d.lists.push(listing(newer));d.texts.push(content(a,"重建版"));
    await d.library.refreshLibrary();await idle();
    d.lists.push(listing(newer));old.resolve(deleted());await idle();
    once(d,"/library/delete");once(d,"/book/text");
    assert.equal(d.snap().text,"重建版");
    assert(d.snap().toast.includes("同名"));
  });
  await catalogCase("new-user-old-delete",async d=>{
    const old=defer();d.deletes.push(old.wait);d.remove();await idle();
    d.clearAccountState();d.state.currentUser={username:"读者乙"};
    d.get("problem").value="新用户";old.resolve(deleted());await idle();
    assert.equal(d.snap().draft,"新用户");assert(!d.snap().toast);
    equal(d.calls.map(c=>c[1]),["/library/delete"]);
  });
  await catalogCase("rebuilt",async d=>{
    d.deletes.push(deleted());d.lists.push(listing(newer));d.texts.push(content(a,"重建"));
    d.remove();await idle();once(d,"/library/delete");once(d,"/book/text");
    assert.equal(d.snap().text,"重建");
    assert.equal(d.snap().draft,"待发问题");assert(!d.snap().passage);
    assert(d.snap().toast.includes("同名"));
  });
  await catalogCase("key-retired-preserve-newer",async d=>{
    d.deletes.push("lost");d.remove();await d.tick(2500);
    d.lists.push(listing(newer));d.texts.push(content(a,"重建"));
    await d.library.refreshLibrary();await idle();
    d.gets.push(receipt("delete",{status:"superseded",availability:"superseded",current:false}));
    d.lists.push(listing(rev,[]));check(d,"delete");await idle();
    once(d,"/library/delete");once(d,"/upload/status");
    assert.equal(d.snap().text,"重建");assert.equal(d.snap().selected,a);
    assert.equal(d.snap().draft,"待发问题");
  });
  await catalogCase("latest-catalog-wins",async d=>{
    const hold=defer();await review(d,hold.wait);
    d.lists.push(listing(newer));await d.library.refreshLibrary();
    d.texts.push(content(a,"重建"));await d.library.publicationReady(a);hold.resolve(absent());await idle();
    assert.equal(d.snap().selected,a);equal(d.snap().shown,[b,a]);
    assert.equal(d.snap().draft,"待发问题");
  });
}
