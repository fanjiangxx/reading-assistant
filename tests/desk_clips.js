// node tests/desk_browser.js --clips
const assert=require("node:assert/strict");
const {createHash}=require("node:crypto");
const {record,source,hits}=require("./desk_record");
exports.label="Reading and notes";
const name="沿江渡口值班记录.docx",version="a".repeat(64);
const intro="沿江渡口值班记录\n\n九月十八日　早班\n06 时 50 分　南岸候船室开门。\n07 时 20 分　停止检票，共有二十七位乘客登船。\n07 时 30 分　首班船从南岸准点出发。\n\n";
const values=[["值班日期","开船时刻","登船人数","始发码头"],["九月十八日","七点半","二十七人","南岸码头"]];
const text=intro+values.flat().join("\n");
let cursor=intro.length;
const rows=values.map(row=>row.map(value=>({end:Math.min(text.length,cursor+=value.length+1),colspan:1,rowspan:1})));
const tables=[{start:intro.length,end:text.length,rows,page:1}];
const indexed=text+"\n【表格结构】\n| 值班日期 | 开船时刻 | 登船人数 | 始发码头 |";
const sha=str=>createHash("sha256").update(str).digest("hex");
const src=source({doc_id:name,id:"ferry_001",text:indexed,page:1});
const messages=[],notes=[];
let revision=0, fail=false;
for (const [i,pair] of [["候船室几点开？","六点五十。"],["哪天的值班记录？","九月十八日。"],["什么时候停检？","七点二十分。"],
  ["当天有多少位乘客登船？","停检时共有二十七人登船。"],["首班船从哪里出发？","从南岸出发。"]].entries()) {
  const content=pair[1]+" [ferry_001 p.1]";
  const evidence_v1=record("t"+i,content,[src],[[content,["二十七人"]]]);
  const question_id="q"+i;
  messages.push({role:"user",content:pair[0],meta:{question_id}},
    {role:"assistant",content,hits:hits([src]),meta:{question_id,evidence_v1}});
}
exports.fixture=(url,req,res)=>{
  const json=(data,code=200)=>{
    res.writeHead(code,{"Content-Type":"application/json","X-Document-Version":version});
    res.end(JSON.stringify(data));
    return true;
  };
  const p=url.pathname;
  if (p==="/library") return json({ok:true,publication_protocol:1,books:[{name,suffix:".docx",size:2048,version}]});
  if (p==="/sessions") return json({sessions:[{session_id:"one",messages:10,title:"值班安排"}]});
  if (p==="/sessions/messages") return json({ok:true,messages});
  if (p==="/book/text") return json({ok:true,doc_id:name,text,char_count:text.length,tables});
  if (p==="/book/pages") return json({ok:true,kind:"office",pages:1});
  if (p==="/book/locate") return json({ok:true,doc_id:name,chunk_id:src.id,start:0,end:text.length,
    page:1,char_count:text.length,span_sha256:sha(text),indexed_sha256:revision?"b".repeat(64):sha(indexed)});
  if (p==="/notes" && req.method==="POST") {
    let body="";
    req.setEncoding("utf8");
    req.on("data",value=>body+=value);
    req.on("end",()=>{
      if (fail) return json({ok:false,status:"failed"},503);
      const note={...JSON.parse(body),id:"n"+notes.length};
      notes.push(note);
      json({ok:true,note});
    });
    return true;
  }
  if (p==="/notes") return json({ok:true,notes,complete:true,skipped:0});
  if (p.startsWith("/notes/")) return json({ok:true,note:notes.find(n=>p.endsWith("/"+n.id))});
  return false;
};

exports.check=async({load,click,js,until,shot,press,settle,size,tab})=>{
  const fourth=".assistant-turn:nth-child(8)";
  const loaded=async()=>{
    await load("clips",1536,940);
    await until("document.querySelectorAll('.assistant-turn .clip-note').length===5 && !!document.querySelector('#reader-body table')");
    await settle();
  };
  const open=async()=>{
    await click(fourth+" .cite");
    await until("!!document.querySelector('#evidence-hit td')");
  };
  const editor=".clip-editor[open]";
  const submit=editor+" [type=submit]";
  const save=async()=>{
    await click(submit);
    await until("!document.querySelector('.clip-editor').open");
  };
  await loaded();
  assert(await js("(async()=>{const {paintPageBlocks}=await import('/static/js/reading-layout.js');const box=document.createElement('div');paintPageBlocks(box,['【表格结构】\\n|类别|金额|\\n|---|---|\\n|A\\\\|B|1.005|']);return box.querySelector('td')?.textContent==='A|B' && box.querySelector('td:last-child')?.textContent==='1.005' && !box.textContent.includes('表格结构')})()"));
  assert.equal(await js("document.querySelector('#reader-body').textContent"),text);
  await js(`(()=>{
    const cols=document.querySelectorAll('#reader-body table td'),range=document.createRange();
    range.setStart(cols[1].firstChild,0);
    range.setEnd(cols[2].firstChild,4);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
  })()`);
  await until("document.querySelector('#reader-pick').offsetWidth>0");
  await shot("select-text");
  assert(await js("document.querySelector('#reader-pick').getBoundingClientRect().top>=document.querySelector('#reader-body table').getBoundingClientRect().bottom"));
  await click("#ask-from-selection");
  const passage=await js("(async()=>{const {state}=await import('/static/js/state.js');return [state.pendingPassage,state.passageReady()]})()");
  assert.deepEqual(passage,["七点半\n二十七人",true]);
  await click("#clear-passage");
  await click(fourth+" .answer-star");
  await until("!!document.querySelector('#saved-turns').offsetWidth");
  await loaded();
  assert(await js("document.querySelector('.assistant-turn:nth-child(8) .answer-star').getAttribute('aria-pressed')==='true'"));
  await click("#saved-turns");
  await click(".reader-menu:popover-open button");
  await click(fourth+" .clip-note");
  await until("document.querySelector('.clip-editor').open");
  const draft=()=>js("document.querySelector('.clip-editor textarea').value");
  const body=await draft();
  assert(body.includes("多少位") && body.includes("二十七") && !body.includes("哪里"));
  assert(body.includes("第 1 页") && !body.includes("ferry_001"));
  await shot("clip-note");
  await js("document.querySelector('.clip-editor input').value='渡口客流'");
  fail=true;
  await click(submit);
  await until("document.querySelector('.clip-editor [role=status]').textContent.includes('失败')");
  assert.equal(await draft(),body);
  fail=false;
  await save();
  assert.equal(notes.length,1);
  assert.equal(notes[0].title,"渡口客流");
  assert.equal(notes[0].body,body);
  assert.equal(notes[0].anchors.length,1);
  const anchor=notes[0].anchors[0];
  assert.equal(anchor.doc,name);
  assert.equal(anchor.edition,version);
  assert.equal(anchor.page,1);
  assert.equal(Array.from(body).slice(anchor.at).join("").startsWith(anchor.label),true);
  await open();
  assert.equal(await js("document.querySelector('#evidence-hit').textContent"),text);
  assert.equal(await js("document.querySelector('#evidence-hit mark').textContent"),"二十七人");
  assert(!await js("document.querySelector('#evidence-body').innerText.includes('表格结构')"));
  await shot("clip-source");
  // A clipped leading digit can change the apparent passenger count.
  assert(await js(`(()=>{
    const grid=document.querySelector('#evidence-hit .reading-grid');
    const cells=Array.from(grid.querySelectorAll('th,td'));
    try {
      grid.style.width="272px";
      cells.forEach(cell=>cell.style.fontSize="30.4px");
      grid.scrollLeft=grid.scrollWidth;
      const frame=grid.getBoundingClientRect();
      return grid.scrollLeft>0 && cells.slice(-2).every(cell=>{
        const range=document.createRange();
        range.selectNodeContents(cell);
        const text=range.getBoundingClientRect();
        return text.left>=frame.left && text.right<=frame.right;
      });
    } finally {
      grid.style.removeProperty("width");
      cells.forEach(cell=>cell.style.removeProperty("font-size"));
      grid.scrollLeft=0;
    }
  })()`),"last two values should be readable at double text size");
  const select=async()=>{
    await js("(()=>{const node=document.querySelector('#evidence-hit mark');node.scrollIntoView({block:'center'});const r=document.createRange();r.selectNodeContents(node);getSelection().removeAllRanges();getSelection().addRange(r);})()");
    await until("!!document.querySelector('#pick-note').offsetWidth");
  };
  await select();
  await shot("clip-picked");
  await click("#pick-note");
  await until("document.querySelector('.clip-editor').open");
  assert((await draft()).startsWith("二十七人"));
  await press("Escape");
  assert.equal(notes.length,1);
  await click("#proof-more");
  await click("#proof-extras button:first-child");
  assert.match(await draft(),/\| 七点半 \| 二十七人 \|/);
  await save();
  assert.equal(notes.length,2);
  assert.equal(notes[1].doc_id,name);
  await size(375,812);
  await tab("chat");
  await open();
  await shot("clip-mobile");
  assert(await js("document.documentElement.scrollWidth<=innerWidth && document.querySelector('#evidence-body').scrollWidth<=document.querySelector('#evidence-body').clientWidth+1"));
  await size(1536,940);
  revision++;
  await click(fourth+" .cite");
  await until("document.querySelector('#evidence-meta').textContent.includes('未能核实')");
  assert(!await js("!!document.querySelector('#evidence-hit')"));
  assert(!await js("document.querySelector('#evidence-body').innerText.includes('表格结构')"));
};
