// node tests/desk_browser.js --notebook
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const fs=require("node:fs");
const readline=require("node:readline");
const clips=require("./desk_clips");
const python=process.platform==="win32"?".venv/Scripts/python.exe":".venv/bin/python";
const channel=spawn(fs.existsSync(python)?python:"python",["-X","utf8","-B","-m","tests.notebook_channel"],
  {stdio:["pipe","pipe","inherit"],env:{...process.env,PYTHON_DOTENV_DISABLED:"1",FINRAG_DB:"off"}});
const pending=[];
let lose=0;
readline.createInterface({input:channel.stdout}).on("line",line=>{
  const [status,data]=JSON.parse(line);
  pending.shift()(status,data);
});
exports.dispose=()=>channel.stdin.end();
exports.label="Interactive notebook";
exports.fixture=(url,req,res)=>{
  const path=url.pathname;
  if(path==="/practice"){
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({ok:true,items:[]}));
    return true;
  }
  if(path==="/auth/me"){
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({user:{id:91,username:"小舟"}}));
    return true;
  }
  if (path!=="/notebook" && !path.startsWith("/notes")) return clips.fixture(url,req,res);
  let body="";
  req.setEncoding("utf8");
  req.on("data",text=>body+=text);
  req.on("end",()=>{
    pending.push((status,data)=>{
      const drop=status===200 && req.method==="POST" && lose && --lose===0;
      if (!res.destroyed) {
        res.writeHead(drop?503:status,{"Content-Type":"application/json"});
        res.end(JSON.stringify(drop?{ok:false,error:"回执中断"}:data));
      }
    });
    channel.stdin.write(JSON.stringify({method:req.method,url:req.url,body})+"\n");
  });
  return true;
};
exports.check=async({js,click,load,size,until,settle,shot})=>{
  const q=s=>"document.querySelector("+JSON.stringify(s)+")";
  const has=(s,t)=>until(q(s)+"?.textContent.includes("+JSON.stringify(t)+")");
  const show=s=>until("!!"+q(s)+"?.offsetWidth");
  const fill=(s,v)=>js("(()=>{const el="+q(s)+";el.value="+JSON.stringify(v)+";el.dispatchEvent(new Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));})()");
  const more=".assistant-turn:nth-child(8) ";
  async function batch() {
    await click(more+".answer-more");await click(more+".collect-answers");
    await show(".collect");
  }
  const saved=async()=>{
    await until("!document.querySelector('.collect[open]')");
    await show(".journal-notice");
  };
  const close=()=>click("#close-note-sheet");
  await load("notebook",1440,900);
  await show(more+".clip-note");
  await batch();
  await click('.collect-list [data-index="0"]');
  await click('.collect-list [aria-label="上移第 1 条"]');
  await fill("#collect-name","渡口 · 九月手记");
  await shot("journal-batch");
  await click("#collect-save");
  await saved();
  await click("#open-journal");
  await has("#note-sheet-title","九月手记");
  const notes="#note-sheet-body";
  const value=await js(q(notes)+".textContent");
  assert(value.indexOf("六点五十")>=0 && value.indexOf("六点五十")<value.indexOf("二十七人"));
  await shot("journal-read");
  await click(".journal-origins button");
  await until("document.activeElement.matches('.assistant-turn:nth-child(2) .clip-note')");
  await new Promise(resolve=>setTimeout(resolve,800));
  assert(await js("document.activeElement.matches('.assistant-turn:nth-child(2) .clip-note')"));
  await click("#open-journal");
  await has("#note-sheet-title","九月手记");
  await click('#journal-actions [aria-label="编辑"]');
  await fill("#journal-tags","出行，时刻");
  await fill("#journal-text","## 航程\n\n原文与记录核对无误。");
  await shot("journal-edit");
  await click("#journal-save");
  await has(notes,"核对无误");
  await click('#journal-actions [aria-label="置顶"]');
  await show('#journal-actions [aria-label="取消置顶"]');
  await fill("#journal-tag","出行");
  await fill("#journal-search","航程");
  await has("#journal-rows","九月手记");
  await click('#journal-actions [aria-label="版本历史"]');
  await show("#note-sheet-body .journal-row:nth-child(2)");
  await shot("journal-history");
  await click("#note-sheet-body .journal-row:nth-child(2)");
  await show('#journal-actions [aria-label="恢复此版"]');
  await click('#journal-actions [aria-label="恢复此版"]');
  await show('#journal-actions [aria-label="移到回收站"]');
  await has(notes,"二十七人");
  await click('#journal-actions [aria-label="移到回收站"]');
  await has(".journal-notice","回收站");
  await click(".journal-notice button");
  await has(".journal-notice","已撤销");
  await close();
  await batch();
  await click('.collect-list [data-index="4"]');
  await fill("#collect-mode","separate");
  await click("#collect-pairs");
  lose=2;
  await click("#collect-save");
  await has("#collect-save","重试剩余 1");
  await click("#collect-save");
  await saved();
  await click("#open-journal");
  await has("#journal-count","3");
  await show(".journal-row");
  await shot("journal-library");
  await click("#journal-new");
  await fill("#journal-title","阅读小记");
  await fill("#journal-text","写到一半，先回书里。");
  await close();
  await click("#open-journal");
  await click("#journal-draft");
  await show("#journal-text");
  assert.equal(await js(q("#journal-text")+".value"),"写到一半，先回书里。");
  await click("#journal-save");
  await has("#journal-count","4");
  await has(notes,"写到一半");
  await close();
  await batch();await fill("#collect-mode","append");
  await until("document.querySelectorAll('#collect-target option').length===5");
  const item=await js("Array.from(document.querySelectorAll('#collect-target option')).find(o=>o.textContent.includes('阅读小记')).value");
  await fill("#collect-target select",item);
  await click("#collect-save");await saved();
  await size(375,760);
  await click(".mobile-tabs [data-go=library]");
  await click("[data-shelf=notes]");
  await click("#manage-journal");
  await has("#journal-count","4");
  await shot("journal-mobile");
  await click(".journal-row");
  await has(notes,"二十七人");
  await has(notes,"写到一半");
  await shot("journal-phone");
  await click('#journal-actions [aria-label="移到回收站"]');
  await has("#journal-count","3");
  await click("#journal-trash");
  await has("#journal-rows","阅读小记");
  await click(".journal-row");
  await show('#journal-actions [aria-label="恢复"]');
  await click('#journal-actions [aria-label="恢复"]');
  await has("#journal-count","0");
  await click("#journal-trash");await has("#journal-count","4");
  await click(".journal-row");
  await show(".journal-origins button");
  await click(".journal-origins button");
  await until("document.activeElement.matches('.assistant-turn:nth-child(8) .clip-note')");
  await settle();
};
