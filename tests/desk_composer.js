// node tests/desk_browser.js --composer
const assert=require("node:assert/strict");
exports.label="Composer";
const requests=[];
exports.fixture=url=>{
  if (["/ask","/tutor","/sessions/new","/sessions/messages"].includes(url.pathname)) requests.push(url.pathname);
  return false;
};
exports.check=async({send,js,load,text,click,press,settle,until,shot,tab,asks})=>{
  const field="document.querySelector('#problem')";
  const mode="document.querySelector('#deep-ask').getAttribute('aria-pressed')";
  const value=()=>js(field+".value");
  const key=async(key,code,num,command,shift=false)=>{
    for (const type of ["rawKeyDown","keyUp"]) await send("Input.dispatchKeyEvent",{type,key,code,
      windowsVirtualKeyCode:num,modifiers:command?2:shift?8:0,commands:command?[command]:[]});
    await settle();
  };
  const finished=async n=>{
    await until("!document.querySelector('#go').disabled && !!document.querySelector('.answer .cite')");
    assert.equal(asks.length,n);
  };
  const token="#《河道与聚落.pdf》";
  await load("composer",1440,900);
  await until("!document.querySelector('#go').disabled");
  const initial=requests.length;
  for (const draft of ["","对比两份资料，河道如何影响村落？"]) {
    if (draft) { await click("#problem"); await text(draft); }
    for (let n=0;n<10;n++) {
      await click("#deep-ask");
      assert.equal(await js(mode),String(n%2===0));
    }
    assert.equal(await value(),draft);
    assert.equal(await js("document.activeElement.id"),"problem");
    assert.equal(requests.length,initial);
    assert(!await js("document.body.innerText.includes('先写一个问题')"));
    if (!draft) await click("#go");
  }
  await js("document.getElementById('deep-ask').focus()");
  await key(" ","Space",32);
  assert.equal(await js("document.activeElement.id"),"deep-ask");
  assert.equal(await js(mode),"true");
  await click("#go");await settle();
  assert.equal(requests.length,initial);
  assert(await js("!document.querySelector('#scope-check').hidden"));
  await shot("composer-check");
  await click("#choose-more");
  await press("Escape");
  await js(field+".setSelectionRange(2,2)");
  await text("#河道");
  await click("#go");
  assert.equal(requests.length,initial);
  assert.equal(await js("document.querySelectorAll('.mention-item').length"),1);
  await press("Enter");
  const draft="对比"+token+"两份资料，河道如何影响村落？";
  assert.equal(await value(),draft);
  assert.equal(await js("document.querySelector('#book-marks mark').textContent"),token);
  await shot("composer");
  await js(field+".setSelectionRange(0,0)");
  await text(token);
  assert.equal(await js("document.querySelector('#book-marks mark').previousSibling.textContent"),token+"对比");
  await js(field+".setSelectionRange(0,"+token.length+")");
  await key("Backspace","Backspace",8);
  assert.equal(await value(),draft);
  assert.equal(await js("document.querySelector('#book-marks mark').previousSibling.textContent"),"对比");
  await js(field+".setSelectionRange("+(2+token.length)+","+(2+token.length)+")");
  await key("Backspace","Backspace",8);
  assert.equal(await value(),draft.replace(token,""));
  assert(await js("document.querySelector('#scope-chips').hidden"));
  await key("z","KeyZ",90,"undo");
  assert.equal(await value(),draft);
  assert.equal(await js("document.querySelector('#book-marks mark').textContent"),token);
  await key("y","KeyY",89,"redo");
  assert.equal(await value(),draft.replace(token,""));
  await key("z","KeyZ",90,"undo");
  await click("#add-book");
  assert(!await js("Array.from(document.querySelectorAll('.mention-item')).some(b=>b.title==='河道与聚落.pdf')"));
  await press("Escape");
  await click(".session-item:not(.active) .session-main");
  await until(field+".value==='' && !document.querySelector('#go').disabled");
  assert.equal(await js(mode),"false");
  await click(".session-item:not(.active) .session-main");
  await until(field+".value!=='' && !document.querySelector('#go').disabled");
  assert.equal(await value(),draft);
  assert.equal(await js(mode),"true");
  await click("#problem");
  await js(field+".dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true}))");
  assert.equal(asks.length,0);
  await press("Enter");await finished(1);
  assert.equal(asks[0][0],"/tutor");
  assert.equal(asks[0][1].problem,draft);
  assert.equal(asks[0][1].doc_ids,"山川之间.pdf,河道与聚落.pdf");
  assert.equal(await value(),"");
  await click("#deep-ask");await click("#problem");await text("比较两份资料");
  await click("#go");await click("#use-current");await finished(2);
  assert.equal(asks[1][0],"/ask");
  assert.equal(asks[1][1].doc_ids,undefined);
  for (const query of ["这两份文件有什么异同？","比较两篇论文","对比3份报告"]) {
    await click("#problem");
    await key("a","KeyA",65,"selectAll");
    await text(query);
    await click("#go");
    assert(await js("!document.querySelector('#scope-check').hidden"));
    assert.equal(asks.length,2);
  }
  await load("composer",320,700);
  await tab("chat");
  await click("#deep-ask");await click("#problem");await text("从哪里出发？#");
  await shot("composer-picker");
  await press("Escape");await click("#add-book");
  await press("ArrowDown");await press("Enter");
  assert.equal(await value(),"从哪里出发？#《月光下的田野笔记.epub》");
  await text("\n结合两本书解释。");
  await shot("composer-narrow");
  assert(await js("document.documentElement.scrollWidth<=innerWidth && document.querySelector('#go').getBoundingClientRect().bottom<=innerHeight"));
  await click("#go");await finished(3);
  assert.equal(asks[2][0],"/tutor");
  assert.equal(asks[2][1].doc_ids,"山川之间.pdf,月光下的田野笔记.epub");
  await click("#problem");await text("引号里的"+token+"是书名吗？");
  await press("Enter");await finished(4);
  assert.equal(asks[3][1].doc_ids,undefined);
  assert.equal(asks[3][0],"/tutor");
  console.log("composer passed: 20 toggles, scope check, IME, inline edit, undo/redo, session, narrow, literal");
};
