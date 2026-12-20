// node tests/desk_browser.js --windows --fragments | --windows --bad-window
const assert=require("node:assert/strict");

exports.phrases=async({load,click,js,text,until,shot},{setup,amount,prop,unavailable})=>{
  const quote="含其他费用", wrong="本期金额为99元";
  async function inspect(claim,expected,missing=false) {
    const hit="document.querySelector('#evidence-hit')";
    if (missing) await until("document.querySelector('#evidence-meta').textContent.includes('未能定位')");
    else await until(hit+"?.textContent==="+JSON.stringify(amount));
    const visible=await js("document.querySelector('.assistant-turn').innerText");
    assert(visible.includes(claim));
    assert.equal(await js(hit+"?.querySelector('mark')?.textContent || ''"),expected);
    if (expected) {
      assert.equal(await js("Array.from("+hit+".textContent).slice(20,25).join('')"),expected);
      assert.equal(await js(hit+".textContent.includes('99元')"),false);
    }
    if (missing) assert.equal(await js("!!"+hit),false);
    const status=await prop("#relation-status","textContent");
    assert.match(status,/尚未评估/);
    assert.doesNotMatch(status,/原句|整句|全文匹配|结论成立/);
    if (missing) assert.doesNotMatch(status,/匹配|定位到/);
  }
  async function show(claim,expected,stream) {
    await load("windows",1440,900);
    if (stream) {
      await until("!document.querySelector('#go').disabled");
      await click("#problem");await text("请核对金额");
      if(stream==="#deep-ask") await click(stream);
      await click("#go");
    }
    await until("!!document.querySelector('.answer-citation')");
    await click(".answer-citation");
    await inspect(claim,expected);
    await click("#relation-toggle");
    for(const mode of ["map","list"]) {
      const node=".relation-"+mode+" .source-node";
      await until("!!document.querySelector('"+node+"')");
      assert.equal(await prop(node+" span","textContent"),expected || amount);
      await click(node);
      await inspect(claim,expected);
      if (mode==="map") {
        if (stream==="#go") await shot("partial");
        await click(".relation-head button");
      }
    }
  }
  for (const stream of ["#go","#deep-ask"]) {
    const claim=wrong+"，"+quote;
    setup(claim,quote,true);
    await show(claim,quote,stream);
    await show(claim,quote);
  }
  setup(quote,quote,false);
  await show(quote,quote);
  setup(wrong,"",false);
  await show(wrong,"");
  setup(wrong+"，"+quote,quote,false);
  unavailable();
  await load("windows",1440,900);
  await until("!!document.querySelector('.answer-citation')");
  await click(".answer-citation");
  await inspect(wrong,"",true);
  await shot("unavailable");
  await click("#close-proof");
  await click(".session-item:not(.active)");
  await until("!document.querySelector('.answer-citation')");
  assert.equal(await prop("#relation-status","textContent"),"");
  assert.equal(await js("!!document.querySelector('#evidence-hit mark')"),false);
};

exports.breaks=async({js,shot,click,settle},{open,pick,prop,count,amount,question,posts})=>{
  for (const [source,cuts] of [[amount,[4]],["🧭e\u0301前段。\n\n第二段。",[6,8]],[amount,[19,20]]]) {
    await open(source,cuts);
    assert.equal(await prop("#evidence-hit","innerText"),source);
    assert.equal(await js("document.querySelectorAll('#evidence-hit .window-break, #evidence-hit mark').length"),0);
    assert(await prop("#add-paragraph","disabled"));
    await pick(0,4,false);
    assert.equal(await count(),0);
    if (cuts[0]===4) {
      await shot("wrongpoint");
      await question();
      await click("#send-followup");
      await settle();
      assert.match(await prop("#proof-hint","textContent"),/重新提问/);
      assert.equal(await prop("#problem","value"),"请复核所选");
      assert.equal(await js("document.activeElement.id"),"problem");
      assert.equal(posts.length,0);
      await click("#cancel-follow");
      assert.equal(await prop("#problem","value"),"普通草稿");
      await js("document.querySelectorAll('.answer-citation')[1].click()");
      await settle();
      assert(!await prop("#add-paragraph","disabled"));
      await click("#proof-more");await click("#add-paragraph");
      assert.equal(await count(),1);
    }
  }
};
