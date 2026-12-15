const assert = require("node:assert/strict");

exports.label="Reading position";
let longBook=false;
exports.fixture=(url,req,res)=>{
  if(!longBook || url.pathname!=="/book/text") return false;
  const text=Array.from({length:4300},(_,i)=>"第"+i+"段，沿岸的林地向西延伸。船从桥下经过，靠近蜿蜒的堤岸。\n\n").join("");
  res.writeHead(200,{"Content-Type":"application/json"});
  res.end(JSON.stringify({ok:true,text,char_count:text.length}));
  return true;
};

function inspect(anchor) {
  const box=document.querySelector("#reader-body"), css=getComputedStyle(box);
  const bounds=box.getBoundingClientRect();
  const scan=document.createTreeWalker(box,NodeFilter.SHOW_TEXT);
  let offset=0,line=null,inset=null;
  const range=document.createRange();
  while(scan.nextNode()) {
    const node=scan.currentNode;
    if (node.parentElement.classList.contains("empty")) continue;
    if (anchor!=null && offset+node.length<=anchor) {
      offset+=node.length;
      continue;
    }
    for (let i=0;i<node.length;i++) {
      if (anchor!=null && offset+i!==anchor) continue;
      if (!node.data[i].trim()) continue;
      range.setStart(node,i);
      range.setEnd(node,i+1);
      const rect=range.getBoundingClientRect();
      if (anchor==null && (rect.top<bounds.top || rect.width===0)) continue;
      line=offset+i;
      inset=rect.top-bounds.top;
      break;
    }
    if(line!==null) break;
    offset+=node.length;
  }
  return {w:innerWidth,outer:box.clientWidth,content:box.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight),
    height:box.clientHeight,length:box.scrollHeight,top:box.scrollTop,line,inset,progress:Number(document.querySelector("#progress").value)};
}

exports.inspect=inspect;

exports.check=async({load,click,size,js,tab,settle,until,press,send})=>{
  const body="document.querySelector('#reader-body')";
  const report=label=>js("("+inspect+")()").then(r=>{console.log(label,JSON.stringify(r));return r;});
  const scroll=async top=>{
    await js(body+".scrollTop="+top);
    await settle();
  };
  const same=(before,after)=>{
    assert.notEqual(before.line,null);
    assert.equal(after.line,before.line,"first full text line");
    assert(Math.abs(before.top-after.top)<=2,"return pixel offset");
  };
  await load("position",1280,800);
  for (const [w,h] of [[1023,768],[801,768],[800,768],[799,768],[390,844],[320,700]]) {
    await size(w,h);
    await tab("reader");
    await scroll(0);
    await scroll(206);
    const before=await report("read");
    assert.equal(before.top,206);
    await tab("chat");
    await click(".cite[data-cite-page='8']");
    await until("!!document.querySelector('#evidence-hit')");
    await tab("reader");
    same(before,await report("return"));
    await tab("sources");
    await click("#sync-to-mid");
    await until(body+".scrollTop>400");
    await report("sync");
  }
  await size(1280,800);
  await scroll(920);
  const desktop=await report("desktop");
  const currentLine=()=>js("("+inspect+")("+desktop.line+")");
  const anchored=async label=>{
    const r=await currentLine();
    console.log(label,r.line,r.inset);
    assert.equal(r.line,desktop.line);
    assert(Math.abs(r.inset-desktop.inset)<=2,label+" shifted the reading line");
  };
  await click("#maximize-chat");
  await click("#maximize-chat");
  same(desktop,await report("restored"));
  await click("#focus-mode");
  await settle();
  await anchored("focused");
  await press("Escape");
  same(desktop,await report("exit focus"));
  const change=async(name,value)=>{
    await js("(()=>{const e=document.querySelector('#reading-panel [name="+name+"]');const v="+JSON.stringify(value)+";"+
      "if(e.type==='radio'){document.querySelector('#reading-panel input[value='+v+']').click();return}"+
      "e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}))})()");
    await settle();
    await anchored(name);
  };
  await change("size",24);
  await change("font","sans");
  await change("theme","night");
  await change("line",2.2);
  await load("position",1280,800);
  await anchored("reload");
  await change("size",18);
  await change("font","serif");
  await change("line",1.9);
  same(desktop,await report("restored typography"));
  await js(body+".focus({preventScroll:true});window.turned=false;"+body+".addEventListener('scrollend',()=>window.turned=true,{once:true})");
  for(const type of ["keyDown","keyUp"]) await send("Input.dispatchKeyEvent",{type,key:"PageDown",code:"PageDown",windowsVirtualKeyCode:34});
  await until("window.turned && "+body+".scrollTop>920");
  const moved=await report("keyboard");
  assert(moved.line>desktop.line);
  await click("#assistant [data-go=chat]");
  await click(".cite[data-cite-page='8']");
  await until("!!document.querySelector('#evidence-hit')");
  await press("Escape");
  same(moved,await report("after keyboard"));
  const seek=async value=>{
    await js("(()=>{const p=document.querySelector('#progress');p.value="+value+";p.dispatchEvent(new Event('input'))})()");
    await settle();
    assert.equal(await js("Number(document.querySelector('#progress').value)"),value);
  };
  await seek(0);
  assert.equal(await js(body+".scrollTop"),0);
  await seek(1000);
  assert(await js(body+".scrollTop==="+body+".scrollHeight-"+body+".clientHeight"));
  await seek(250);
  await js("Storage.prototype.setItem=()=>{}");
  await js("(()=>{const k=Object.keys(localStorage).find(k=>k.endsWith(':point'));localStorage[k]='{}'})()");
  await load("position",1280,800);
  const legacy=await report("numeric fallback");
  assert(Math.abs(legacy.top-(legacy.length-legacy.height)*.25)<=2);
  await seek(333);
  await js("(()=>{const k=Object.keys(localStorage).find(k=>k.endsWith(':point'));const p=JSON.parse(localStorage[k]);p.extra='unrecognized';localStorage[k]=JSON.stringify(p);Storage.prototype.setItem=()=>{}})()");
  await load("position",1280,800);
  await load("position",1280,800);
  assert(await js("!JSON.stringify(localStorage).includes('unrecognized')"),"only store numeric position fields");
  longBook=true;
  await load("position",1440,900);
  await seek(670);
  const first=await js(body+".textContent.slice(0,90)");
  assert(await js(body+".textContent.length<30000"));
  await scroll(await js(body+".scrollTop+109"));
  const segment=await report("large book");
  await size(801,768);
  await tab("reader");
  const line=await js("("+inspect+")("+segment.line+")");
  assert(Math.abs(line.inset-segment.inset)<=2,"large window reflow");
  await load("position",1440,900);
  assert.equal(await js(body+".textContent.slice(0,90)"),first);
  same(segment,await report("large reload"));
  assert(await js("Object.keys(localStorage).filter(k=>k.endsWith(':point')).every(k=>Object.values(JSON.parse(localStorage[k])||{}).every(Number.isFinite))"));
};
