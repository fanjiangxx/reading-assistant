const assert = require("node:assert/strict");

const question = "星舟实验";
const a = {doc_id:"SYN-A", id:"ht", page:7, text:"星舟实验核准金额 36 万元。"};
const b = {doc_id:"SYN-A", id:"aq", page:2, text:"青禾计划的校验颜色为琥珀色。"};
const c = {doc_id:"SYN-B", id:"B_123", page:2, text:"另一份报告的第二页。"};
const pool = [a,b,c];
const tags = ["[ht p.7]", "[ht p.2]", "[ghost p.2]"];
const rows = [[0], [1], [2], [0,1,2]];
const locates = [], messages = [];
let stream, route, stale;

function frame(name, data) {
  const payload = typeof data === "string" ? data : JSON.stringify(data);
  return "event: " + name + "\ndata: " + payload + "\n\n";
}

exports.label = "Citation integrity";
exports.fixture = (url, req, res) => {
  const doc = url.searchParams.get("doc_id");
  const text = pool.filter(hit=>hit.doc_id===doc).map(hit=>hit.text).join("\n");
  const json = data => {
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify(data));
    return true;
  };
  switch (url.pathname) {
    case "/library":
      return json({books:[{name:a.doc_id,size:1024,suffix:".pdf"}]});
    case "/sessions":
      return json({sessions:[{session_id:"one",title:question,messages:messages.length}]});
    case "/sessions/messages":
      return json({messages,ok:true});
    case "/book/text":
      return json({text,ok:true,char_count:text.length});
    case "/book/locate": {
      const id = url.searchParams.get("chunk_id");
      locates.push([doc,id]);
      const hit = pool.find(h=>h.id===id && h.doc_id===doc);
      if (!hit) return json({ok:false});
      const start = text.indexOf(hit.text);
      return json({ok:true,doc_id:doc,chunk_id:id,start,end:start+hit.text.length,page:stale?99:hit.page});
    }
    case "/ask":
    case "/tutor":
      route = url.pathname;
      stream = res;
      res.writeHead(200,{"Content-Type":"text/event-stream"});
      res.write(frame("phase",{phase:"thinking"}));
      if (route==="/tutor") res.write(frame("step",{type:"tool_call",name:"search_book",args:{query:question}}));
      res.write(frame("sources",[a,b])+frame("phase",{phase:"answering"}));
      return true;
    default:
      return false;
  }
};

exports.check = async ({load,js,click,until,text,send,settle,size,tab}) => {
  const errors = [];
  const check = (ok, why) => { if (!ok) errors.push(why); };
  async function open() {
    await load("cites",1280,800);
    await until("!document.querySelector('#go').disabled && document.querySelector('#thread').textContent.length>0");
    await js("window.jumps=0; document.addEventListener('desk-go',()=>window.jumps++)");
  }
  async function begin(path) {
    messages.length = 0;
    await open();
    await click("#problem");
    await text(question);
    if (await js("document.querySelector('#deep-ask').getAttribute('aria-pressed')==='true'")!==(path==="/tutor")) await click("#deep-ask");
    await click("#go");
    await until("document.querySelectorAll('#sources-list .hit').length===2 && !!document.querySelector('.answer')");
    assert.equal(route,path);
  }
  async function activate(selector, keyboard) {
    if (keyboard) {
      await js("document.querySelector("+JSON.stringify(selector)+").focus()");
      for (const type of ["rawKeyDown","char","keyUp"]) {
        await send("Input.dispatchKeyEvent",{type,key:"Enter",code:"Enter",windowsVirtualKeyCode:13,
          text:type==="char"?"\r":""});
      }
    } else await click(selector);
    await settle();
  }
  async function inspect(stage, indices, history) {
    const root = history ? "#thread .assistant-turn .body" : "#thread .answer";
    const expected = indices.filter(i=>i!==0).length;
    const warn = await js("document.querySelector('#thread .cite-warning')?.textContent || ''");
    check(expected ? warn.includes(expected+" 个出处未能核实") : !warn, stage+" warning "+warn);
    const nodes = await js("Array.from(document.querySelectorAll('"+root+" .cite,"+root+" .cite-invalid')," +
      "(n,i)=>{ n.dataset.probe=i; return {button:n.matches('button.cite'), label:n.textContent," +
      "title:n.title, tag:n.getAttribute('aria-label'), tab:n.tabIndex}; })");
    check(nodes.length===indices.length,stage+" tag count");
    const actual = [];
    for (const [i,n] of nodes.entries()) {
      const valid = indices[i]===0;
      const selector = "[data-probe='"+i+"']";
      const before = locates.length;
      const jumps = await js("window.jumps");
      if (valid) {
        check(n.button && n.label==="1" && n.tag===tags[0] && n.title.includes("7"),stage+" valid chip");
      } else {
        check(!n.button && n.tab<0 && n.label.includes(tags[indices[i]]) && n.title.includes("核实"),stage+" invalid chip");
      }
      await activate(selector,history && n.button);
      if (!n.button) {
        await activate(selector,true);
        check(!await js("document.activeElement.matches("+JSON.stringify(selector)+")"),stage+" focus");
      }
      if (n.button) await until("!!document.querySelector('#evidence-hit')");
      const calls = locates.slice(before);
      actual.push(calls.map(pair=>pair.join("/")).join(",") || "-");
      if (valid) {
        check(JSON.stringify(calls)===JSON.stringify([[a.doc_id,a.id]]),stage+" wrong target");
        check(await js("document.querySelector('#evidence-hit')?.textContent")===(a.text),stage+" highlight");
      } else {
        check(!calls.length && await js("window.jumps")===jumps,stage+" invalid navigation");
      }
      if (n.button) await click("#assistant [data-go=chat]");
    }
    console.log(stage,actual.join("|"),warn||"ok");
  }
  for (const path of ["/ask","/tutor"]) {
    for (const indices of rows) {
      await begin(path);
      const tail = indices.map(i=>tags[i]).join(" ");
      const content = "36万元 "+tail;
      stream.write(frame("token","36万元 ")+frame("token",tail));
      await until("document.querySelector('.answer').textContent==="+JSON.stringify(content));
      check(!await js("document.querySelector('.answer .cite')!==null"),path+" premature link");
      const cites = [];
      if (indices.includes(2)) cites.push(tags[2]);
      if (indices.includes(1)) cites.push(tags[1]+"（实际 p.7）");
      if (cites.length) {
        stream.write(frame("cite_warning",{count:cites.length,cites}));
        await until("!!document.querySelector('.cite-warning')?.textContent");
        check(await js("document.querySelectorAll('.answer .cite-invalid').length")===cites.length,path+" live invalid");
      }
      messages.push({role:"user",content:question},{role:"assistant",content,hits:[a,b],
        meta:{cite_ok:!cites.length,unknown:Number(indices.includes(2))}});
      stream.end(frame("done","ok"));
      await until("!document.querySelector('#go').disabled");
      const name = path+" "+indices.join("");
      await inspect(name+" done",indices,false);
      await open();
      await inspect(name+" history",indices,true);
    }
  }
  console.log("two routes, four rows, live/done/history, mismatches",errors.length);
  async function historyCase(content, hits, meta) {
    messages.length = 0;
    messages.push({role:"assistant",content:"前轮 [ht p.7]",hits:[a]},
      {role:"assistant",content,hits,meta});
    await open();
    await until("document.querySelectorAll('.assistant-turn').length===2");
    await js("document.querySelectorAll('.assistant-turn')[1].id='last'");
    await click(".assistant-turn:first-child .body");
  }
  await historyCase("**[ht p.7]** [aq p.2] [123 p. 2] [23 p.2] [dup p.2] [ht p.7] [ht p.2]",
    [b,{...b,id:"A_ht"},a,c,{...b,id:"A_dup"},{...c,id:"B_dup"}],{cite_ok:false,unknown:2});
  const chips = await js("Array.from(document.querySelectorAll('#last .cite'),n=>n.textContent)");
  assert.deepEqual(chips,["3","1","SYN-B p.2","3"]);
  assert.equal(await js("document.querySelectorAll('#last .cite-invalid').length"),3);
  assert.match(await js("document.querySelector('#last .cite-warning').textContent"),/3 个/);
  await js("document.querySelectorAll('#last .cite').forEach((n,i)=>n.id='valid'+i)");
  for (const [i,hit] of [a,b,c,a].entries()) {
    const before = locates.length;
    await activate("#valid"+i,i%2===0);
    await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(hit.text));
    assert.deepEqual(locates.slice(before),[[hit.doc_id,hit.id]]);
    await click("#assistant [data-go=chat]");
  }
  console.log("exact priority, alias, ambiguity, duplicate tags and same-page cross-book verified");

  for (const hits of [undefined,[],[{id:"ht",page:7}],[{...a,page:null}],[a,{...a,doc_id:"SYN-B"}]]) {
    await historyCase("[ht p.7]",hits,{cite_ok:false,unknown:1});
    assert.equal(await js("document.querySelectorAll('#last .cite').length"),0);
    assert.match(await js("document.querySelector('#last .cite-warning').textContent"),/^⚠ 本轮有出处未能核实$/);
    const before = locates.length;
    await activate("#last .cite-invalid",false);
    assert.equal(locates.length,before);
    assert(await js("document.querySelector('.assistant-turn:first-child').classList.contains('active')"));
  }
  await historyCase("[ht p.7]",[a],{hits_source:"citations",cite_ok:false,unknown:1});
  assert.equal(await js("document.querySelectorAll('#last .cite').length"),0);
  assert(!await js("document.querySelector('#last .cite-warning').textContent.includes('1 个')"));
  await historyCase("仅有旧提示",[],{cite_ok:false,unknown:3});
  assert.match(await js("document.querySelector('#last .cite-warning').textContent"),/本轮有出处未能核实/);
  await historyCase("[ht p.7]",[a],{cite_ok:false,unknown:0});
  assert.match(await js("document.querySelector('#last .cite-warning').textContent"),/本轮有出处未能核实/);
  const unsafe = '[<em title="&"> p.2]';
  await historyCase(unsafe+' [aq p.2] [aq p. 7] [aq p.7]\n\n【引用校验】[ignored p.3]',[a,b]);
  assert.equal(await js("document.querySelectorAll('#last .cite').length"),1);
  assert.equal(await js("document.querySelectorAll('#last .cite-invalid').length"),3);
  assert.equal(await js("document.querySelector('#last .cite-invalid').textContent"),unsafe);
  assert.equal(await js("document.querySelectorAll('#last em').length"),0);
  assert.match(await js("document.querySelector('#last .cite-warning').textContent"),/2 个/);
  stale = true;
  await activate("#last .cite",false);
  await until("document.querySelector('#evidence-meta').textContent.includes('未能核实')");
  assert(await js("!document.querySelector('#evidence-hit') && document.querySelector('#sync-to-mid').disabled"));
  stale = false;
  console.log("incomplete history, warnings, HTML escaping and stale location verified");

  await begin("/tutor");
  stream.write(frame("token","原稿 [ht p.7] [ghost p.2]"));
  await until("!!document.querySelector('.answer .cite-invalid')");
  assert.equal(await js("document.querySelectorAll('.answer button').length"),0);
  stream.write(frame("sources",[c,b]));
  await until("document.querySelectorAll('.answer .cite-invalid').length===2");
  stream.write(frame("replace","校正 [123 p.2] [ht p.7]"));
  await until("document.querySelector('.answer .cite-invalid')?.textContent==='[ht p.7]'");
  stream.end(frame("cite_warning",{count:1,cites:["[ht p.7]"]})+frame("done","ok"));
  await until("!!document.querySelector('.answer button')");
  const before = locates.length;
  await activate(".answer .cite",true);
  await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(c.text));
  assert.deepEqual(locates.slice(before),[[c.doc_id,c.id]]);
  console.log("tutor source refresh and replacement verified");
  await historyCase("[ht p.7]",[b,{...a,id:"A_ht"}]);
  assert.equal(await js("document.querySelector('#last .cite').textContent"),"2");
  await historyCase("窄屏 [ht p.７] [aq p.２] [ghost p.2] [ht p.7]",[a,b],{cite_ok:false,unknown:1});
  await size(320,700);
  await tab("chat");
  assert.match(await js("document.querySelector('#last .cite-warning').textContent"),/3 个/);
  assert.equal(await js("document.querySelectorAll('#last .cite').length"),1);
  assert(await js("document.querySelector('#thread').scrollWidth<=document.querySelector('#thread').clientWidth+1"));
  const prior = locates.length;
  await activate("#last .cite-invalid",false);
  assert.equal(locates.length,prior);
  await activate("#last .cite",false);
  await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(a.text));
  assert.deepEqual(locates.slice(prior),[[a.doc_id,a.id]]);
  console.log("alias numbering, Unicode page mismatch and 320px clicks verified");
  assert.deepEqual(errors,[]);
};
