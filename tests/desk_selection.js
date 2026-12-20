// node tests/desk_browser.js --selection
const assert=require("node:assert/strict");
const layout=require("./desk_layout");
const owner="南岸年鉴与航道观察.pdf";
const ids=["earlier","chapter-2","chapter-3","fresh"];
const names=["初读","复读","对照","新问题"];
const routes=["/sessions","/sessions/messages","/sessions/new","/sessions/delete","/ask","/tutor"];
const calls=[];
let user="合成甲", menu=[0,1,2], hold, release, fault, changed=false;

exports.label="Session selection";
exports.fixture=(url,req,res,history)=>{
  const route=url.pathname,doc=url.searchParams.get("doc_id");
  const json=(data,code=200)=>{
    res.writeHead(code,{"Content-Type":"application/json"});
    res.end(JSON.stringify(data));
    return true;
  };
  if(route==="/auth/me")return json({user:{username:user}});
  if(!routes.includes(route))return layout.fixture(url,req,res);
  const sid=url.searchParams.get("session_id"),index=ids.indexOf(sid);
  calls.push({route,index,doc,account:req.headers["x-finrag-account"]===encodeURIComponent(user)});
  const reply=(data,status)=>{
    if(hold!==route)return json(data,status);
    hold=null;
    release=()=>json(data,status);
    return true;
  };
  if(changed){
    res.setHeader("X-FinRAG-Account-Changed","1");
    return json({},409);
  }
  if(fault?.route===route){
    const {status,body}=fault;
    fault=null;
    return reply(body||{ok:false},status);
  }
  if(route==="/sessions"){
    const sessions=(doc===owner?menu:[0]).map(i=>({session_id:ids[i],title:names[i],messages:i===3?0:2}));
    return reply({ok:true,sessions});
  }
  if(route==="/sessions/messages"){
    const messages=index===3?[]:[{role:"user",content:"来自"+names[index]},history[1]];
    return reply({ok:true,messages});
  }
  if(route==="/sessions/new"){
    if(!menu.includes(3))menu=[3,...menu];
    return reply({ok:true,session_id:ids[3]});
  }
  if(route==="/sessions/delete"){
    menu=menu.filter(i=>i!==index);
    return reply({ok:true});
  }
  return false;
};

exports.check=async({js,click,load,send,settle,until,press,shot,asks})=>{
  const list=routes[0],history=routes[1],create=routes[2],remove=routes[3];
  const q=s=>"document.querySelector("+JSON.stringify(s)+")";
  const active=i=>until(q(".session-item.active .session-main")+"?.title==="+JSON.stringify(names[i])+" && !"+q("#go")+".disabled");
  const button=i=>".session-main[title='"+names[i]+"']";
  const pick=i=>click(button(i));
  const setDraft=value=>js(q("#problem")+".value="+JSON.stringify(value));
  const draft=()=>js(q("#problem")+".value");
  const start=async()=>{
    await js("window.departing=true");
    await load("selection",1440,900);
    await until("!window.departing && !"+q("#problem")+".disabled");
  };
  const waitHeld=async()=>{
    for(let i=0;!release && i<100;i++)await settle();
    assert(release,"request held");
  };
  const resume=async()=>{
    release();release=null;
    await settle();await settle();
  };
  const emptyBook=async()=>{
    menu=[];
    await js("window.departing=true");
    await send("Page.reload",{ignoreCache:true});
    await until("!window.departing && !!"+q("#thread .invitation")+" && !"+q("#problem")+".disabled");
    await setDraft("首次发问保留");
  };
  const stop=async()=>{
    await until("!!"+q(".session-retry")+" && "+q("#go")+".disabled && "+q("#deep-ask")+".disabled");
    assert(!await js(q("#thread")+".textContent.includes('已切换会话')"));
  };
  const record=()=>calls.length;
  const trace=(from,label)=>{
    const values=calls.slice(from).map(c=>c.route+(c.index<0?"":"#"+c.index));
    console.log(label,values.join(" "));
    return values;
  };
  const attempt=async()=>{
    const count=record();
    await click("#problem");await press("Enter");
    await click("#go");await click("#deep-ask");
    await js(q("#ask-form")+".requestSubmit()");
    await settle();await settle();
    assert.deepEqual(calls.slice(count),[],"no pending or blocked send");
  };
  const refs=()=>js("JSON.stringify(Object.entries(localStorage).filter(([k])=>k.startsWith('finrag-session-v2:')))");
  const retry=()=>click(".session-retry");

  await start();await active(0);
  const orig=await refs();
  await setDraft("留在初读");
  const missing=record();
  menu=[0,2];await pick(1);
  await until("document.querySelectorAll('.session-main').length===2");
  assert.deepEqual(trace(missing,"excluded"),[list]);
  await stop();
  assert.equal(await refs(),orig);
  assert.equal(await draft(),"留在初读");
  await attempt();
  assert(!await js("document.body.textContent.includes('已切换会话')"));
  await shot("selection-missing");
  menu=[0,1,2];await retry();await active(1);
  assert.equal(await draft(),"");
  await setDraft("留在复读");
  await pick(0);await active(0);assert.equal(await draft(),"留在初读");
  await pick(1);await active(1);assert.equal(await draft(),"留在复读");
  await start();await active(1);
  const second=await refs();
  assert.notEqual(second,orig);
  await setDraft("复读里的问题");
  for(const [route,status,body] of [[list,503],[history,404],[history,503],[history,200,{ok:false,messages:[]}],
      [history,200,{messages:[],session_id:ids[0]}]]){
    const from=record();
    fault={route,status,body};
    await pick(2);await stop();await attempt();
    assert.equal(await draft(),"复读里的问题");
    assert.equal(await refs(),second);
    assert.deepEqual(trace(from,"unavailable "+status),route===list?[list]:[list,history+"#2"]);
    await pick(1);await active(1);
  }
  for(const route of [list,history]){
    hold=route;
    const from=record();
    await pick(2);await waitHeld();await attempt();
    await pick(0);await active(0);
    await resume();
    assert(await js(q("#thread")+".textContent.includes('来自初读')"));
    assert.equal(await refs(),orig);
    assert.equal(await draft(),"");
    assert.deepEqual(trace(from,"latest click"),[list,...(route===list?[]:[history+"#2"]),list,history+"#0"]);
    await pick(1);await active(1);assert.equal(await draft(),"复读里的问题");
  }
  for(const action of ["switch","send"]){
    const switching=action==="switch";
    const from=record();
    hold=history;
    fault={route:history,status:200,body:{ok:true,messages:[]}};
    if(switching)await pick(2);
    else await click("#go");
    await waitHeld();
    menu=switching?[0,1]:[0,2];
    await resume();
    await stop();
    assert.deepEqual(trace(from,"empty history "+action),
      switching?[list,history+"#2",list]:[history+"#1",list]);
    await attempt();
    assert.equal(await draft(),"复读里的问题");
    assert.equal(await refs(),second);
    menu=[0,1,2];
    if(switching)await pick(1);
    else await retry();
    await active(1);
  }
  const duringRead=record();
  hold=history;await pick(2);await waitHeld();
  menu=[0,1];
  await click(".book-node.active .book-select");await stop();
  await resume();await attempt();
  assert.equal(await draft(),"复读里的问题");
  assert.equal(await refs(),second);
  assert.deepEqual(trace(duringRead,"refresh during read"),[list,history+"#2",list]);
  menu=[0,1,2];await pick(1);await active(1);
  hold=history;
  await click("#go");await waitHeld();
  await pick(0);await active(0);await pick(1);await active(1);
  await resume();
  assert.equal(asks.length,0,"preflight cannot outlive selection A-B-A");
  const expired=record();
  fault={route:history,status:404};
  await click("#deep-ask");await click("#go");await stop();await attempt();
  assert.equal(await draft(),"复读里的问题");
  assert.deepEqual(trace(expired,"preflight failure"),[history+"#1"]);
  menu=[0,2];await retry();await stop();
  assert(!await js("!!"+q(button(1))));
  menu=[0,1,2];await retry();await active(1);
  assert.equal(await draft(),"复读里的问题");
  const sent=record();
  assert.equal(await js(q("#deep-ask")+".getAttribute('aria-pressed')"),"true");
  await click("#deep-ask");
  await click("#go");
  await until("!!"+q(".answer .cite")+" && !"+q("#go")+".disabled");
  assert.deepEqual(trace(sent,"explicit send").slice(0,2),[history+"#1","/ask#1"]);
  assert.equal(asks.length,1);
  assert.equal(asks[0][1].problem,"复读里的问题");
  assert.equal(asks[0][1].doc_id,owner);
  await shot("selection-valid");
  await setDraft("待确认");
  menu=[0,2];await click(".book-node.active .book-select");
  await stop();await attempt();assert.equal(await draft(),"待确认");
  const made=record();
  await click("#new-session");await active(3);
  assert.deepEqual(trace(made,"create"),[create,list,history+"#3"]);
  assert.equal(await draft(),"");
  await setDraft("未提交的新问题");
  await js("window.confirm=()=>true");
  const deletion=record();
  await click(".session-item.active .session-del");await stop();
  await until("!"+q(button(3)));
  await attempt();
  assert.equal(await draft(),"未提交的新问题");
  assert.deepEqual(trace(deletion,"delete"),[remove+"#3",list]);
  await pick(0);await active(0);
  assert.equal(await draft(),"");
  hold=history;await pick(2);await waitHeld();
  await click(".book-node:first-child .book-select");await active(0);
  await resume();assert.equal(await js(q(".session-item.active .session-main")+".title"),names[0]);
  await click(".book-node:last-child .book-select");await active(0);
  await setDraft("换号前的草稿");
  hold=history;await pick(2);await waitHeld();
  changed=true;
  await pick(0);
  await until("!!"+q("#auth-gate.open"));
  await resume();
  assert(!await js("!!document.querySelector('.session-main,.cite,.session-retry')"));
  assert.equal(await draft(),"");
  changed=false;user="合成乙";
  await start();await active(0);assert.equal(await draft(),"");
  await emptyBook();
  fault={route:create,status:503};
  await click("#go");await stop();await attempt();
  await retry();await until("!"+q("#go")+".disabled");
  assert.equal(await draft(),"首次发问保留");
  const interrupted=record();
  fault={route:history,status:503};
  await click("#go");await stop();await attempt();
  assert.deepEqual(trace(interrupted,"interrupted first read"),[create,list,history+"#3"]);
  await retry();await active(3);
  assert.equal(asks.length,1);
  assert.equal(await draft(),"首次发问保留","retry after creating must keep the unsent draft");
  await emptyBook();
  const wrong=record();
  fault={route:history,status:200,body:{messages:[{role:"user",content:"另一段历史"}]}};
  await click("#go");await stop();await attempt();
  assert.deepEqual(trace(wrong,"new session is not empty"),[create,list,history+"#3"]);
  assert.equal(await draft(),"首次发问保留");
  await emptyBook();
  const first=record();
  await click("#go");await active(3);
  await until("!!"+q(".answer .cite"));
  assert.deepEqual(trace(first,"first question").slice(0,4),[create,list,history+"#3","/ask#3"]);
  assert.equal(asks[1][1].problem,"首次发问保留");
  assert(calls.every(c=>c.account),"all business requests use the current page account");
  assert.equal(asks.length,2,"only two explicit asks succeeded");
  console.log("selection verified: two accounts, delayed list and history, exact requests, drafts and re-entry");
};
