// node tests/desk_browser.js --cross_reading
const assert=require("node:assert/strict");
const layout=require("./desk_layout");
const version=doc=>doc.startsWith("北岸")?"b".repeat(64):"a".repeat(64);
let changed="", pause=false, release;
const images=[];
exports.label="Cross-book reading";
exports.fixture=(url,req,res)=>{
  const route=url.pathname,doc=url.searchParams.get("doc_id"),page=Number(url.searchParams.get("page"));
  const headers={"Content-Type":"application/json"};
  if(doc) headers["X-Document-Version"]=changed===route?"c".repeat(64):version(doc);
  const json=data=>{res.writeHead(200,headers);res.end(JSON.stringify(data));return true;};
  if(route==="/library" || route==="/book/text" || route==="/book/locate"){
    return layout.fixture(url,req,{writeHead(){},end(raw){
      const data=JSON.parse(raw);
      if(route==="/library"){
        data.ok=true;
        data.publication_protocol=1;
        for(const book of data.books) book.version=version(book.name);
      }else data.doc_id=doc;
      json(data);
    }});
  }
  if(route==="/sessions/messages")return layout.fixture(url,req,{writeHead(){},end(raw){
    const data=JSON.parse(raw),doc="南岸年鉴与航道观察.pdf";
    const pair=(quote,start)=>({role:"user",content:"解释这段。",meta:{passage_v1:{doc,version:version(doc),quote,start}}});
    data.messages.push(pair("早晨出发",0),{role:"assistant",content:"出发。"},pair("顺着河岸",6),
      {role:"assistant",content:"沿河。"});
    json(data);
  }});
  if(route==="/book/pages" && pause) {
    pause=false;
    release=()=>json({ok:true,doc_id:doc,pages:9});
    return true;
  }
  if(route==="/book/pages")return json({ok:true,doc_id:doc,pages:9});
  if(route==="/book/structure")return json({ok:true,doc_id:doc,page,blocks:["【表格】\n| 书页 | 站名 |\n|---|---|\n| "+page+" | 渡口记录 |"]});
  if(route==="/book/page"){
    images.push([doc.slice(0,2),page,req.headers["x-document-version"]]);
    res.writeHead(200,{...headers,"Content-Type":"image/svg+xml"});
    res.end('<svg xmlns="http://www.w3.org/2000/svg" width="400" height="900"><text y="64">'+doc.slice(0,2)+' '+page+'</text></svg>');
    return true;
  }
  return layout.fixture(url,req,res);
};

exports.check=async({js,click,load,until,press,text,shot,asks})=>{
  const el=s=>"document.querySelector("+JSON.stringify(s)+")";
  const current=()=>js(el("#scope-name")+".title");
  const open=async()=>{
    await click(".cite[data-cite-id=sample_0]");
    await until(el("#evidence-hit")+"?.textContent==='三月渡口开通。'");
    await until(el("#sync-to-mid")+".textContent==='在原书中看' && !"+el("#sync-to-mid")+".disabled");
    await click("#sync-to-mid");
    await until(el("#reference-hit")+"?.textContent==='三月渡口开通。'");
    assert(await js(el("#reference-hit")+".getBoundingClientRect().height>0"));
    assert.equal(await js("document.querySelectorAll('.view-tab').length"),2);
  };
  const checkPage=async(name,page)=>{
    await until(el("#page-sheet-img")+".naturalWidth>0 && "+el("#page-pos")+".textContent==='"+page+" / 9'");
    assert.deepEqual(images.at(-1),[name,page,version(name)]);
    assert(await js(el("#page-sheet-title")+".textContent.startsWith('"+name+"')"));
  };
  await load("cross_reading",1540,890);
  const owner=await current();
  assert(owner.startsWith("南岸"));
  await until("document.querySelectorAll('.question-quote').length===2");
  pause=true;
  await js("document.querySelector('.question-quote button').click()");
  await until("document.querySelector('.question-quote button').disabled");
  await js("document.querySelectorAll('.question-quote')[1].querySelector('button').click()");
  await until(el("#mid-hit")+"?.textContent.includes('顺着河岸')");
  release();
  await until("!document.querySelector('.question-quote button').disabled");
  assert.equal(await js(el("#mid-hit")+".textContent"),"顺着河岸");
  const highlight=await js(`(()=>{
    const mark=document.querySelector("#mid-hit"),style=getComputedStyle(mark);
    return [style.backgroundColor,style.borderInlineStartWidth,style.paddingInlineStart];
  })()`);
  assert.notEqual(highlight[0],"rgba(0, 0, 0, 0)");
  assert.deepEqual(highlight.slice(1),["0px","0px"]);
  await click("#problem");
  await text("草稿未发送");
  await open();
  await shot("jump");
  await click("#reference-original");
  await checkPage("北岸",7);
  await click("#page-next");
  await checkPage("北岸",8);
  await until("!"+el("#page-structure-btn")+".disabled");
  await click("#page-structure-btn");
  await until(el("#page-structure")+".innerText.includes('渡口记录') && "+el("#page-sheet-img")+".offsetHeight===0");
  await click("#page-structure-btn");
  await press("Escape");
  await click(".view-tab[data-owner]");
  await click("#view-original");
  await checkPage("南岸",1);
  const mode=value=>js("(()=>{const s=document.querySelector('.original-tools select');s.value='"+
    value+"';s.dispatchEvent(new Event('change'));})()");
  await mode("pair");
  await until(el("#page-sheet-body [data-page='2']")+"?.naturalWidth>0");
  await click("#page-next");
  await until(el("#page-pos")+".textContent==='3 / 9'");
  await mode("flow");
  await until(el("#page-sheet-body [data-page='4']")+"?.naturalWidth>0");
  await js(el("#page-sheet-body [data-page='4']")+".scrollIntoView({block:'start'})");
  await until(el("#page-pos")+".textContent==='4 / 9'");
  await click(".original-tools [title=放大]");
  await mode("fit");
  await until(el("#page-sheet-img")+".offsetHeight>0 && "+el("#page-pos")+".textContent==='4 / 9'");
  await click(".original-tools button:last-child");
  await until(el("#page-sheet")+".classList.contains('docked') && !document.querySelector('.app').inert");
  await click(".original-tools button:last-child");
  await until("document.querySelector('.app').inert");
  await press("Escape");
  await click(".view-tab:not([data-owner])");
  await click("#reference-original");
  await checkPage("北岸",8);
  await click("#page-next");
  await checkPage("北岸",9);
  assert.equal(await js("document.activeElement.id"),"page-prev");
  await press("Escape");
  await click(".view-tab:not([data-owner])+.close-view");
  await open();
  await open();
  await click("#reference-original");
  await checkPage("北岸",7);
  changed="/book/page";
  await click("#page-next");
  await until(el("#page-sheet-meta")+".textContent.includes('失败')");
  assert(await js(el("#page-sheet-meta")+".offsetHeight>0"));
  assert(!await js(el("#page-sheet-img")+".hasAttribute('src')"));
  await press("Escape");
  changed="/book/locate";
  await click(".cite[data-cite-id=sample_0]");
  await until(el("#evidence-meta")+".textContent.includes('版本')");
  assert(await js(el("#sync-to-mid")+".disabled"));
  assert.equal(await current(),owner);
  assert.equal(await js(el("#problem")+".value"),"草稿未发送");
  assert.equal(asks.length,0);
};
