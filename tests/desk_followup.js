const assert = require("node:assert/strict");

function measure() {
  const get = id => document.getElementById(id);
  const body = get("evidence-body"), actions = get("evidence-actions");
  const style = getComputedStyle(body), rect = body.getBoundingClientRect();
  const top = Math.max(0, rect.top + parseFloat(style.paddingTop),
    document.querySelector(".evidence-toolbar").getBoundingClientRect().bottom);
  const bottom = Math.min(innerHeight, rect.bottom - parseFloat(style.paddingBottom),
    actions.getBoundingClientRect().top);
  const line = parseFloat(style.lineHeight);
  const lines = (bottom - top) / line;
  const rows = new Set(), range = document.createRange();
  const nodes = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  while (nodes.nextNode()) {
    range.selectNodeContents(nodes.currentNode);
    for (const run of range.getClientRects()) {
      if (run.width>1 && run.top>=rect.top && run.bottom<=rect.bottom) {
        rows.add(Math.round((run.top-rect.top)/line));
      }
    }
  }
  const clear = [0,1,2].every(i => body.contains(
    document.elementFromPoint(rect.left + rect.width / 2, top + (i + 0.5) * line)));
  const mark = body.querySelector("#evidence-hit mark")?.getBoundingClientRect();
  const controls = ["selection-summary","ask-proof","proof-more","problem","send-followup"];
  const blocked = controls.filter(id => {
    const el = get(id);
    if (!el || el.disabled) return true;
    const r = el.getBoundingClientRect(), bounds = actions.getBoundingClientRect();
    return r.top < bounds.top || r.bottom > bounds.bottom ||
      ![r.top+2,r.top+r.height/2,r.bottom-2].every(y => el.contains(document.elementFromPoint(r.left+r.width/2,y)));
  });
  const overflow = ["assistant","thread","sources","evidence-actions","followup-form","evidence-body"]
    .filter(id => get(id).scrollWidth > get(id).clientWidth + 1);
  const input=get("problem");
  const list=get("sources-list").getBoundingClientRect();
  const book=get("sources-list").querySelector(".hit.active button")?.getBoundingClientRect();
  return {width:innerWidth,lines,textRows:rows.size,clear,blocked,overflow,draftFits:input.scrollHeight<=input.clientHeight,
    sourceInView:!!book && book.top>=list.top && book.bottom<=list.bottom,
    highlighted:!!mark && mark.top>=rect.top && mark.bottom<=rect.bottom};
}

exports.check = async (ctx,{open,cite,next,turn,hits,posted,located}) => {
  const {js,load,tab,click,until,shot,settle,size,text,send} = ctx;
  const summary="#selection-summary", input="#problem";
  const value = () => js("document.querySelector('#problem').value");
  const review = async (stage,checkMark=true) => {
    await settle();
    const m = await js("("+measure.toString()+")()");
    console.log("Evidence",stage,JSON.stringify(m));
    assert(m.clear && m.lines>=3, "three unobstructed lines of evidence");
    assert(m.textRows>=3,"three actual text lines, excluding blank paragraph breaks");
    assert.deepEqual(m.blocked,[]);
    assert.deepEqual(m.overflow,[]);
    assert.equal(m.highlighted,checkMark,"follow the quote until the reader scrolls away");
    assert(m.sourceInView,"the current book is visible in the list");
    assert(await js("document.querySelector('#evidence-meta').textContent.includes('沿岸年鉴》· 第 7 页')"));
    assert(await js("document.querySelector('#relation-status').textContent.includes('尚未评估')"));
    return m;
  };
  const touch = async selector => {
    const at = await js("(()=>{const r=document.querySelector('"+selector+"').getBoundingClientRect();"+
      "return {x:r.left+r.width/2,y:r.top+r.height/2}})()");
    await send("Emulation.setTouchEmulationEnabled",{enabled:true});
    await send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[at]});
    await send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
    await send("Emulation.setTouchEmulationEnabled",{enabled:false});
  };
  const count=posted.length;
  const opened=[];
  let draft;
  for (const [width,height] of [[320,700],[390,844]]) {
    await load("explore",width,height);
    await tab("chat");
    const start=located.length;
    await open(cite,"流域观察");
    await click("#proof-more");await click("#add-paragraph");
    await open(next,"沿岸年鉴");
    await click("#proof-more");await click("#add-paragraph");
    await click("#proof-more");await click("#challenge");
    opened.push(await review("cold"));
    await shot("pair"+width);
    assert(await js("document.querySelector('#chosen-evidence').hidden"));
    assert.match(await js("document.querySelector('#selection-summary').innerText"),/已选 2 段/);
    await click(summary);
    opened.push(await review("review prefill"));
    await shot("prefill"+width);
    await click(summary);
    await js("document.querySelector('#problem').select()");
    draft="这两段能否支持全年结论？"+width;
    await text(draft);
    await size(width===320?390:320,width===320?844:700);
    await review("switch");
    await size(width,height);
    await review("return");
    await js("document.querySelector('#selection-summary').focus()");
    assert(await js("document.activeElement.id==='selection-summary'"));
    for (const type of ["rawKeyDown","char","keyUp"]) {
      await send("Input.dispatchKeyEvent",{type,key:"Enter",code:"Enter",windowsVirtualKeyCode:13,
        text:type==="char"?"\r":""});
    }
    await until("!document.querySelector('#chosen-evidence').hidden");
    await review("expanded");
    await shot("choices"+width);
    const labels=await js("Array.from(document.querySelectorAll('#chosen-evidence button'),b=>b.innerText.replace(/\\s+/g,' '))");
    assert.equal(labels.length,2);
    assert.match(labels[0],/流域观察.*7/);
    assert.match(labels[1],/沿岸年鉴.*7/);
    await click("#chosen-evidence button:last-child");
    assert(await js("document.querySelector('#selection-summary').hidden && document.querySelector('#chosen-evidence').innerText.includes('流域观察')"));
    assert(await js("document.activeElement===document.querySelector('#chosen-evidence button')"));
    await click("#proof-more");await click("#add-paragraph");
    await touch(summary);
    await until("!document.querySelector('#chosen-evidence').hidden");
    await click(summary);
    await click("#proof-more");await click("#add-paragraph");
    assert(await js("document.querySelector('#proof-hint').innerText.includes('已经添加')"));
    await review("duplicate");
    await js("document.querySelector('#evidence-body').scrollTop=41");
    await settle();
    await click("#ask-proof");
    await click("#ask-proof");
    assert.equal(await value(),draft);
    assert.equal(await js("document.querySelector('#evidence-body').scrollTop"),41);
    await size(320,440);
    for (const selector of [input,"#send-followup",summary]) {
      assert(await js("(()=>{const b=document.querySelector('"+selector+"');b.scrollIntoView({block:'nearest'});"+
        "const r=b.getBoundingClientRect();return b.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})()"));
    }
    await size(width,height);
    await review("keyboard restore",false);
    assert.equal(await js("document.querySelector('#evidence-body').scrollTop"),41);
    assert.equal(await value(),draft);
    assert.deepEqual(located.slice(start),hits.slice(0,2).map(h=>[h.doc_id,h.id]));
    assert.equal(posted.length,count);
  }
  await click("#send-followup");
  await until("document.querySelector('.answer')?.textContent.includes('保留原判断') && !document.querySelector('#go').disabled");
  assert.equal(posted.length,count+1);
  const {account,item} = posted.at(-1);
  assert.equal(account,encodeURIComponent("林川"));
  assert.equal(item.turn_id,turn);
  assert.equal(item.question,draft);
  assert.deepEqual(item.selections,hits.slice(0,2).map((h,i)=>({source_id:"s"+i,quote:h.text})));
  for (const m of opened) {
    assert(m.draftFits,"the prefilled challenge is fully readable");
  }
};
