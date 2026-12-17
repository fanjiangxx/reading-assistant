// node tests/desk_browser.js --receipts
const assert = require("node:assert/strict");
const layout = require("./desk_layout");

let menu=["甲","乙","丙","丁"], held, mode, fault=false, detail="甲的旧问题";
const calls=[];
const tree="/sessions", remove=tree+"/delete", read=tree+"/messages";

exports.label="Session receipts";
exports.fixture=(url,req,res,history)=>{
  const route=url.pathname;
  if (![tree,remove,read].includes(route)) return layout.fixture(url,req,res);
  const sid=url.searchParams.get("session_id");
  calls.push([route,sid,req.method]);
  const reply=(body,status=200)=>{
    res.writeHead(status,{"Content-Type":"application/json"});
    res.end(JSON.stringify(body));
  };
  if (route===remove) {
    const commit=()=>{
      menu=menu.filter(x=>x!==sid);
      reply({ok:true});
    };
    if (mode==="pending") held=commit;
    else if (mode==="refresh") {fault=true;commit();}
    else if (mode==="lost") {
      menu=menu.filter(x=>x!==sid);
      reply({ok:false,status:"unconfirmed"},503);
    }
    else if (mode==="unknown") reply({ok:false,status:"unconfirmed"},503);
    else reply({ok:mode});
  } else if (route===read) {
    if (!menu.includes(sid)) {
      reply({ok:false,status:"missing"},404);
      return true;
    }
    reply({messages:[{role:"user",content:sid==="甲"?detail:sid+"的问题"},history[1]]});
  } else if (fault) {
    fault=false;
    reply({ok:false,status:"unavailable"},503);
  } else {
    reply({sessions:menu.map(title=>({session_id:title,messages:2,title}))});
  }
  return true;
};

exports.check=async({js,click,load,until,settle,asks})=>{
  const active=name=>until("document.querySelector('.session-item.active .session-main')?.title==='"+
    name+"' && !document.querySelector('#go').disabled");
  const pick=name=>click(".session-main[title='"+name+"']");
  const drop=name=>click(".session-del[aria-label='删除会话 "+name+"']");
  const count=(path,id)=>calls.filter(([route,sid])=>route===path && sid===id).length;
  const draft=()=>js("document.querySelector('#problem').value");
  const required=async pred=>{
    for(let n=0;n<100 && !pred();n++) await settle();
    assert.ok(pred());
    await settle();
  };
  await load("receipts",1440,900);
  await active("甲");
  await js("window.confirm=()=>true;document.querySelector('#problem').value='预留新问题'");
  for(const status of ["false","true","unknown"]) {
    mode=status;
    detail="另一端已追加"+status;
    const before=count(read,"甲");
    await drop("甲");
    await until("document.querySelector('#thread').textContent.includes("+JSON.stringify(detail)+")");
    await active("甲");
    assert.equal(count(read,"甲"),before+1);
    assert.match(await js("document.querySelector('#toast-stack').lastElementChild.textContent"),/未确认/);
    assert.equal(await draft(),"预留新问题");
  }
  await pick("丁");
  await active("丁");
  await js("document.querySelector('#problem').value='待查草稿'");
  mode="lost";
  await drop("丁");
  await until("document.querySelector('#thread').textContent.includes('原会话已失效')");
  assert.equal(await draft(),"待查草稿");
  assert.equal(count(read,"丁"),2);
  assert.equal(count(remove,"丁"),1);
  assert.equal(await js("document.querySelector('#go').disabled"),true);
  assert.doesNotMatch(await js("document.querySelector('#thread').textContent"),/已删除/);
  await pick("甲");
  await active("甲");
  mode="refresh";
  await drop("丙");
  await required(()=>!fault && !menu.includes("丙"));
  await active("甲");
  await until("document.querySelector('#toast-stack').textContent.includes('会话已删除，列表刷新失败')");
  assert.equal(count(remove,"丙"),1);
  assert.equal(await draft(),"预留新问题");
  mode="pending";
  await drop("甲");
  await required(()=>!!held);
  await pick("乙");
  await active("乙");
  await js("document.querySelector('#problem').value='乙的草稿'");
  await pick("甲");
  await until("!!document.querySelector('.session-retry') && document.querySelector('#go').disabled");
  assert.equal(await draft(),"预留新问题");
  await js("document.querySelector('#ask-form').requestSubmit()");
  assert.equal(asks.length,0);
  held();
  await until("!document.querySelector('.session-main[title=甲]')");
  assert.equal(await draft(),"预留新问题");
  await pick("乙");
  await active("乙");
  assert.equal(await draft(),"乙的草稿");
  assert.equal(count(remove,"甲"),4);
  assert.equal(asks.length,0);
  console.log("CRUD",JSON.stringify(calls));
  assert.ok(calls.every(([route,,method])=>method===(route===remove?"POST":"GET")));
};
