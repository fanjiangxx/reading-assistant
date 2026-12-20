// Feed the sealed synthetic two-book packets on stdin. Never contact an application server.
const assert=require("node:assert/strict");
const packets=JSON.parse(require("node:fs").readFileSync(0,"utf8").replace(/^\uFEFF/,""));
const documents=packets.askFirstSSE.hits;
const locates=[],requests=[];
let sid,history,outgoing,stale=false;
const value=(name,data)=>"event: "+name+"\n"+(typeof data==="string"?data:JSON.stringify(data))
  .split("\n").map(s=>"data: "+s+"\n").join("")+"\n";
const messages=f=>[{role:"user",content:"核对资料"},{role:"assistant",content:f.raw,hits:f.hits,meta:f.meta}];
exports.label="Sealed answer packets";
exports.fixture=(url,req,res)=>{
  const route=url.pathname,doc=url.searchParams.get("doc_id");
  const json=data=>{res.writeHead(200,{"Content-Type":"application/json"});res.end(JSON.stringify(data));return true;};
  if(route==="/library")return json({books:documents.map(h=>({name:h.doc_id,size:900,suffix:".pdf"}))});
  if(route==="/sessions")return json({sessions:[{session_id:sid,title:"核对两册",messages:history.length}]});
  if(route==="/sessions/messages")return json({ok:true,session_id:sid,messages:history});
  const h=documents.find(h=>h.doc_id===doc);
  if(route==="/book/text")return json({ok:true,text:h.text,doc_id:doc,char_count:[...h.text].length});
  if(route==="/book/locate"){
    const chunk_id=url.searchParams.get("chunk_id");
    locates.push([doc,chunk_id]);
    return json({ok:true,doc_id:doc,chunk_id,page:h.page,start:0,end:[...h.text].length-(stale?1:0)});
  }
  if(["/ask","/tutor","/ask/evidence"].includes(route)){
    assert.equal(req.headers["x-finrag-account"],encodeURIComponent("林川"));
    const packet=outgoing;
    outgoing=null;
    assert(packet,"unexpected model request");
    let body="";
    req.on("data",chunk=>body+=chunk);
    req.on("end",()=>{
      const params=body?JSON.parse(body):Object.fromEntries(url.searchParams);
      assert.equal(params.sid || params.session_id,sid);
      requests.push({route,params});
      res.writeHead(200,{"Content-Type":"text/event-stream"});
      res.end(value("sources",packet.hits)+value(route==="/tutor"?"replace":"token",packet.raw)+
        (packet.warning?value("cite_warning",packet.warning):"")+value("evidence",packet.record)+value("done","ok"));
    });
    return true;
  }
  return false;
};

function continuousTable(parent) {
  const {createHash}=require("node:crypto");
  const packet=structuredClone(parent);
  const claims=packet.record.claims, [a,b]=packet.hits.map(h=>"["+h.id+" p."+h.page+"]");
  const rows=[...claims.slice(0,3).map(c=>c.text),"## 核对记录",
    "|记录|甲项独有信息。"+a+"|乙项独有信息。"+b+"|","|附注|甲条目"+a+"|无|",
    "|反列|乙项独有信息。"+a+"|甲项独有信息。"+b+"|","公式 $x;y$ 与代码 `"+b+"` "+a+"。",
    "无关 [C_001 p.3]、[A_001 p.4]、[001 p.3]。","长句"+"依据".repeat(460)+"完结。"+a+"。"];
  const raw=rows.slice(0,3).join("")+"\n"+rows[3]+"\n|项目|甲|乙|\n|:--|--:|--:|\n"+rows.slice(4).join("\n");
  packet.raw=raw;
  packet.record.answer_version=createHash("sha256").update(raw).digest("hex");
  assert.equal(packet.record.answer_version,"165502d99db74ab2900c54fb46dc44050e1a8cf6cb3587a45fc927383d98f2b6");
  let cursor=0;
  packet.record.claims=rows.map((text,i)=>{
    const index=raw.indexOf(text,cursor);
    cursor=index+text.length;
    const start=[...raw.slice(0,index)].length;
    const refs=claims[i].refs.map(({label,source_id})=>({label,source_id,support:true}));
    return {id:claims[i].id,text,start,end:start+[...text].length,refs,unresolved:claims[i].unresolved};
  });
  packet.meta={evidence_v1:packet.record};
  return packet;
}

exports.check=async({load,until,js,click,text,shot,size})=>{
  const last=".assistant-turn:last-child";
  const open=async()=>{
    await load("packets",1600,930);
    await until("!document.querySelector('#problem').disabled");
  };
  const ready=()=>until("!!document.querySelector('"+last+" [data-typeset=ready]')");
  const links=()=>js("Array.from(document.querySelectorAll('"+last+" .cite'),b=>[b.dataset.claimId,b.dataset.citeId])");
  const inspect=async(packet,review,kind)=>{
    await ready();
    const pairs=await links();
    assert.equal(pairs.length,review?2:12);
    if(review)assert.deepEqual(pairs.map(p=>p[1]),["B_001","A_001"]);
    else {
      assert.equal([...packet.raw].length,1285);
      assert.deepEqual(pairs.filter(([id])=>id==="c8"),[["c8","A_001"]]);
      assert.equal(await js("document.querySelectorAll('"+last+" th').length"),3);
      assert.equal(await js("document.querySelectorAll('"+last+" code button').length"),0);
    }
    for(const [id,key] of pairs){
      const source=packet.record.sources.find(h=>h.id===key);
      const selector=last+" [data-claim-id="+id+"][data-cite-id="+key+"]";
      const n=locates.length;
      await click(selector);
      await until("!!document.querySelector('#evidence-hit')");
      assert.equal(locates.length,n+1);
      assert.deepEqual(locates.at(-1),[source.doc_id,source.chunk_id]);
      assert.equal(await js("document.querySelector('#evidence-hit').textContent"),source.text);
      assert.match(await js("document.querySelector('#relation-status').textContent"),/尚未评估/);
      if(!review && id==="c5" && key==="B_001"){
        await click("#relation-toggle");
        assert.equal(await js("document.querySelectorAll('.claim-node').length"),8);
        assert.equal(await js("document.querySelectorAll('.relation-map path').length"),12);
        await click(".relation-detail summary");
        assert.deepEqual(await js("['th','tbody tr','.cite'].map(s=>document.querySelectorAll('.relation-detail '+s).length)"),[3,1,2]);
        const visible=await js(`(()=>{const v=document.querySelector('.relation-viewport').getBoundingClientRect(),
          r=document.querySelector('.source-node[aria-pressed=true]').getBoundingClientRect();
          return Math.min(v.bottom,r.bottom)-Math.max(v.top,r.top)})()`);
        assert(visible>15,"selected source outside graph");
        await shot(kind+packet.status);
        await click("#relation-toggle");
      }
      await click("#close-proof");
    }
    console.log(packet.status,review?"review":"main",pairs.length,"targets verified");
  };
  for(const route of ["ask","tutor"]){
    const first=outgoing=packets[route+"FirstSSE"],saved=packets[route+"FirstHist"];
    const review=packets[route+"ReviewSSE"],child=packets[route+"ReviewHist"];
    sid=first.sid;
    history=[];
    await open();
    await click("#problem");await text("核对两册");if (await js("document.querySelector('#deep-ask').getAttribute('aria-pressed')==='true'")!==(route!=="ask")) await click("#deep-ask");
    await click("#go");
    await inspect(first,false,route);
    assert.equal(requests.at(-1).route,"/"+route);
    history=messages(saved);
    await open();
    await inspect(saved,false,route);
    for(const {source_id,quote} of review.record.selections){
      await click(last+" [data-cite-id="+source_id+"]");
      await until("!!document.querySelector('#evidence-hit')");
      await js("(()=>{const r=document.createRange(),n=document.querySelector('#evidence-hit').firstChild;"+
        "r.setStart(n,0);r.setEnd(n,"+quote.length+");getSelection().removeAllRanges();getSelection().addRange(r)})()");
      await until("!document.querySelector('#add-excerpt').disabled");
      await click("#add-excerpt");
    }
    outgoing=review;
    if (!await js("document.querySelector('#send-followup').offsetWidth")) await click("#ask-proof");
    await text("请对照两段");await click("#send-followup");
    await until("!!document.querySelector('.answer[data-typeset=ready]')");
    assert.equal(requests.at(-1).route,"/ask/evidence");
    assert.deepEqual(requests.at(-1).params.selections,review.record.selections);
    await inspect(review,true);
    history.push(...messages(child));
    await open();await inspect(child,true);
    await click(last+" .parent-link");
    assert(await js("document.activeElement===document.querySelector('.assistant-turn')"));
    for(const change of ["moved","parent","source","hash","whole","permission","lost","absent"]){
      history=structuredClone([...messages(saved),...messages(child)]);
      const graph=history.at(-1).meta.evidence_v1;
      const a=graph.sources.find(s=>s.doc_id==="A");
      if(change==="moved"){a.start+=10;a.end+=10;}
      if(change==="parent")a.parent_source_id="B_001";
      if(change==="source")a.chunk_id="fake";
      if(change==="hash")a.version=a.chunk_version="0".repeat(64);
      if(change==="whole")graph.selections=[];
      if(change==="permission")history[1].meta.evidence_v1.sources[0].provided=false;
      if(change==="lost")history=history.slice(-2);
      if(change==="absent")delete graph.selections;
      const n=locates.length;
      await open();await ready();
      assert.deepEqual((await links()).map(p=>p[1]),["whole","lost","absent"].includes(change)?[]:["B_001"],change);
      assert.equal(await js("document.querySelectorAll('#sources-list button:not(:disabled)').length"),(await links()).length,change);
      assert.equal(n,locates.length);
    }
    history=messages(saved);
    stale=true;
    await open();await ready();
    await click(last+" .cite");
    await until("document.querySelector('#evidence-meta').textContent.includes('版本')");
    assert(await js("!document.querySelector('#evidence-hit') && document.querySelector('#add-paragraph').disabled"));
    stale=false;
  }
  const contiguous=continuousTable(packets.askFirstHist);
  sid=contiguous.sid;
  history=messages(contiguous);
  await open();await ready();
  assert.equal((await links()).length,12);
  assert.deepEqual((await links()).filter(([id])=>id==="c8"),[["c8","A_001"]]);
  assert.equal(await js("document.querySelectorAll('.answer-table tr').length"),7);
  await size(320,700);
  await click(".mobile-tabs [data-go=chat]");
  await js("document.querySelector('[data-claim-id=c8]').scrollIntoView({block:'center'})");
  const columns=await js("Array.from(document.querySelectorAll('.answer-table th'),cell=>cell.clientWidth)");
  assert(columns.every(w=>w>72));
  assert.equal(await js("document.documentElement.scrollWidth"),320);
  await shot("c8");
  await click("[data-claim-id=c8]");
  await until("!!document.querySelector('#evidence-hit')");
  assert.deepEqual(locates.at(-1),["A","A_001"]);
  await click("#relation-toggle");
  assert.equal(await js("document.querySelectorAll('.relation-map path').length"),12);
  assert.equal(await js("document.querySelectorAll('.relation-detail code .cite').length"),0);
  await shot("c8proof");
  const readable=await js(`(()=>{const el=document.querySelector('.relation-detail summary'),r=el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(r.x+12,r.y+r.height/2)) && el.closest('.relation-detail').clientHeight>=r.height;})()`);
  assert(readable,"summary clipped on phone");
  await click(".relation-detail summary");
  await until("!!document.querySelector('.relation-detail details[open]')");
  assert(await js("document.querySelector('.relation-detail').clientHeight>50"));
  assert(await js("document.querySelector('#evidence-body').clientHeight>=80"));
  await shot("c8detail");
  await click("#close-proof");
  await until("!!document.querySelector('#thread').clientWidth");
  console.log("1254 c8 · adjacent table, columns",columns);
  assert.equal(requests.length,4);
  console.log("48 main + 8 review, 16 parent negatives, 2 changed chunks, extra sends 0");
};
