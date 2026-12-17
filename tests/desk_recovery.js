const assert=require("node:assert/strict");
const layout=require("./desk_layout");

const sid="recovered", question="首稿：比较两岸的记录";
let initial, target, creates=0, sent=false, reads=0;

exports.label="Recover an unsent first question";
exports.fixture=(url,req,res,messages)=>{
  const route=url.pathname, doc=url.searchParams.get("doc_id");
  if (route==="/sessions" && doc && !initial) initial=doc;
  if (route==="/sessions" && doc && doc!==initial) target=doc;
  if (!target || doc!==target) return layout.fixture(url,req,res);
  const reply=(data,code=200)=>{
    res.writeHead(code,{"Content-Type":"application/json"});
    res.end(JSON.stringify(data));
    return true;
  };
  if (route==="/sessions/new") {
    assert.equal(req.method,"POST");
    creates++;
    return reply({ok:false,status:"unconfirmed"},503);
  }
  if (route==="/sessions") {
    return reply({sessions:creates?[{session_id:sid,messages:sent?2:0,title:"草稿核对"}]:[]});
  }
  if (route==="/sessions/messages") {
    assert.equal(url.searchParams.get("session_id"),sid);
    reads++;
    return reply({ok:true,messages:sent?messages.slice(-2):[]});
  }
  if (route==="/ask") sent=true;
  return layout.fixture(url,req,res);
};

exports.check=async({js,click,load,until,asks,send})=>{
  await load("recovery",1440,900);
  const change=()=>click(".book-node:not(.active) .book-select");
  const draft=()=>js("document.querySelector('#problem').value");
  const idle="!document.querySelector('#go').disabled";
  const ready="!!document.querySelector('.session-item.active[data-session=recovered]') && "+idle;
  const take="#recover-first-draft";
  await change();
  await until("!!document.querySelector('.book-node.active .session-empty') && "+idle);
  await click("#problem");
  await send("Input.insertText",{text:question});
  await click("#go");
  await until("!!document.querySelector('[data-session=recovered]') && document.querySelector('#go').disabled");
  assert.equal(await draft(),question);
  assert.equal(creates,1);
  assert.equal(asks.length,0);
  await click("[data-session=recovered] .session-main");
  await until(ready);
  assert.equal(await draft(),"");
  assert.equal(reads,1);
  await click("#problem");
  await send("Input.insertText",{text:"另稿"});
  await click(take);
  assert.equal(await draft(),"另稿");
  await js("document.querySelector('#problem').value=''");
  await click(take);
  assert.equal(await draft(),question);
  assert.equal(asks.length,0);
  await click("#go");
  await until("document.querySelector('#thread').textContent.includes('见原文') && "+idle);
  for(let i=0;i<2;i++) {
    await change();
    await until("!!document.querySelector('.session-item.active[data-session=river]') && "+idle);
    await change();
    await until(ready);
    assert.equal(await draft(),"");
    assert.equal(await js("!!document.querySelector('#recover-first-draft')"),false);
  }
  assert.equal(creates,1);
  assert.equal(asks.length,1);
  const [path,params]=asks[0];
  assert.equal(path,"/ask");
  assert.equal(params.doc_id,target);
  assert.equal(params.session_id,sid);
  assert.equal(params.problem,question);
  assert(reads>=4);
  console.log("First question recovery",creates,reads,asks.length);
};
