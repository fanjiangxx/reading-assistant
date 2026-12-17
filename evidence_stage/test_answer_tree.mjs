import test from "node:test";
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {createAnswerProjector} from "./answer-tree.js";
import {renderAnswer} from "./answer-render.js";

const A = "[a p.3]", B = "[b p.3]";
const sha = text => createHash("sha256").update(text).digest("hex");
const size = text => [...text].length;
const position = (from,to) => ({start:{offset:from},end:{offset:to}});
const ast = (type,from,to,children) => ({type,position:position(from,to),children});
const leaf = (value,from=0,type="text",width=value.length) =>
  ({type,position:position(from,from+width),value});
const root = (raw,...nodes) => ast("root",0,raw.length,nodes);
const paragraph = (raw,...parts) => root(raw,ast("paragraph",0,raw.length,parts));
const plain = raw => paragraph(raw,leaf(raw));

function fixture(raw, clauses=[[raw.trim(),"a"]]) {
  const hits = ["a","b"].map(id=>({id,doc_id:id,page:3,text:id+"原文"}));
  const sources = hits.map(h=>({...h,chunk_id:h.id,start:0,end:size(h.text),origin:"search",
    provided:true,retrieved:true,cited:clauses.some(([,ids])=>ids.includes(h.id)),
    version:sha(h.text),chunk_version:sha(h.text),boundary:"chunk"}));
  const claims = clauses.map(([text,ids],i)=>{
    const start = size(raw.trim().slice(0,raw.trim().indexOf(text)));
    return {id:"c"+i,text,start,end:start+size(text),unresolved:[],
      refs:[...ids].map(id=>({source_id:id,label:id==="a"?A:B,support:null}))};
  });
  return {sid:"s",turnId:"r",raw,hits,status:"ok",record:{
    version:1,turn_id:"r",scope:["a","b"],answer_version:sha(raw.trim()),sources,claims
  }};
}

test("one parse per completed row, one span and one exact UTF16 target", async () => {
  let count = 0;
  const project = createAnswerProjector(raw=>{count++;return plain(raw);});
  const raw = " \r\n 𠮷e\u0301\r\n甲 "+A+"。  ";
  const input = fixture(raw);
  const row = {};
  const view = await project(input,row);
  const history = await project({...input,status:"history",meta:{evidence_v1:input.record}},row);
  assert.equal(count,1);
  assert.equal(view.raw,raw);
  assert.equal(view.status,"cited");
  assert.equal(view.entries[0].span,view.proof.claims[0]);
  assert.equal(view.entries[0].key,history.entries[0].key);
  assert.equal(view.proof.inline[0].from,raw.indexOf(A));
  assert.equal(view.entries[0].links[0],view.proof.inline[0].link);
  assert.equal(view.entries[0].span.start,0);
  assert.equal(view.entries[0].span.end,size(raw.trim()));
  assert.equal(view.entries[0].summary,"𠮷é 甲。");
  await project({...input,sid:"another"},row);
  assert.equal(count,2);
});

test("untrusted leaves cannot confer a graph edge or an action, even with complete refs",async()=>{
  const raw = "甲说"+A;
  for (const type of ["inlineCode","code","math","inlineMath","link","linkReference",
    "html","image","definition","other"]) {
    const opaque = {...ast(type,2,raw.length,[leaf(A,2)]),value:A};
    const view = await createAnswerProjector(()=>paragraph(raw,leaf("甲说"),opaque))(fixture(raw));
    assert.equal(view.status,"unverified",type);
    assert.equal(view.proof.inline.length,0,type);
    assert.equal(view.entries.length,0,type);
    assert.equal(view.proof.sources.length,2);
  }
  for (const bad of ["\\","&amp;","&#91;"]) {
    const text = "甲"+bad+A;
    const tree = paragraph(text,leaf(raw,0,"text",text.length));
    const view = await createAnswerProjector(()=>tree)(fixture(text));
    assert.equal(view.entries.length,0);
  }
  const html = "<a>"+raw+"</a>";
  const htmlTree = paragraph(html,leaf("<a>",0,"html"),leaf(raw,3),leaf("</a>",3+raw.length,"html"));
  assert.equal((await createAnswerProjector(()=>htmlTree)(fixture(html))).entries.length,0);
});

test("duplicates only resolve in a single verified leaf, opaque words and orphan labels do not count",async()=>{
  const raw = "示例"+A+"。结果"+A;
  const rest = 2+A.length;
  const tree = paragraph(raw,leaf("示例"),leaf(A,2,"inlineCode"),leaf(raw.slice(rest),rest));
  const good = await createAnswerProjector(()=>tree)(fixture(raw));
  assert.equal(good.proof.inline[0].from,raw.lastIndexOf(A));
  assert.equal((await createAnswerProjector(plain)(fixture(raw))).entries.length,0);
  const orphan = "code。"+A;
  const view = await createAnswerProjector(()=>paragraph(orphan,
    leaf("code",0,"inlineCode"),leaf("。"+A,4)))(fixture(orphan));
  assert.equal(view.entries.length,0);
  assert.equal(view.proof.inline.length,0);
  assert.equal(view.proof.sources[0].links.length,0);
  assert.equal((await createAnswerProjector(plain)(fixture("；"+A))).entries.length,0);
});

test("broken positions, interrupted and legacy answers fail closed; valid uncited answer is distinct",async()=>{
  const raw = "🌉甲"+A;
  for (const parse of [
    ()=>{throw new RangeError("parse");},
    ()=>paragraph(raw,leaf(raw,0,"text",raw.length+1)),
    ()=>paragraph(raw,leaf(raw),leaf(raw)),
    ()=>paragraph(raw,leaf(raw.slice(1),1)),
    ()=>paragraph(raw,{type:"text",value:raw}),
    ()=>root(raw,{type:"text",value:raw,position:position(0,0.5)}),
  ]) {
    const view=await createAnswerProjector(parse)(fixture(raw));
    assert.equal(view.raw,raw);
    assert.equal(view.status,"unverified");
    assert.equal(view.proof.inline.length,0);
    assert.equal(view.entries.length,0);
  }
  const project = createAnswerProjector(plain);
  const x = fixture(raw);
  for (const patch of [{status:"error"},{status:"streaming"},{record:null},{meta:{stopped:true}}]) {
    const result = await project({...x,...patch});
    assert.equal(result.proof.claims.length,0);
    assert.equal(result.proof.sources.length,2);
    assert.notEqual(result.status,"uncited");
  }
  assert.equal((await project(fixture("没有引文",[["没有引文",""]]))).status,"uncited");
});

test("same-page unrelated source remains available when review identity fails",async()=>{
  const raw = "复核"+B+A;
  const project = createAnswerProjector(plain);
  const x = fixture(raw,[[raw,"ba"]]);
  const record=x.record;
  record.parent_turn_id="first";
  record.selections=record.sources.map(s=>({source_id:s.id,quote:s.text})).reverse();
  for (const s of record.sources) Object.assign(s,{origin:"selection",parent_source_id:s.id});
  record.claims[0].refs[1].support=true;
  const base=await project(x);
  assert.deepEqual(base.proof.inline.map(t=>t.raw),[B,A]);
  assert.equal(base.entries[0].links[1].support,null);
  for (const update of [
    s=>s.chunk_version="1".repeat(64),s=>s.parent_source_id="b",s=>s.turn_id="first",
    (s,r)=>r.selections[1].quote+="变更"
  ]) {
    const copy=structuredClone(x);
    update(copy.record.sources[0],copy.record);
    const result=await project(copy);
    assert.equal(result.status,"partial");
    assert.deepEqual(result.proof.inline.map(t=>t.raw),[B]);
    assert.deepEqual(result.entries[0].links.map(l=>l.source.info.id),["b"]);
  }
});

test("old owner cannot publish after a later turn; in-place edits cannot revive old proof",async()=>{
  const project=createAnswerProjector(plain);
  const input=fixture("甲"+A);
  const row={};
  const active=project(input,row);
  const current=fixture("乙"+B,[["乙"+B,"b"]]);
  current.turnId=current.record.turn_id="next";
  const later=project(current,row);
  assert.equal(await active,null);
  assert.equal((await later).proof.turn,"next");
  const inFlight=project(input,row);
  input.status="stopped";
  assert.equal(await inFlight,null);
});

// Minimal DOM sink: no HTML parser, URL loader or browser layout.
class Box {
  constructor(tag,text="") { this.tag=tag; this.localName=tag; this.data=text; this.children=[]; }
  querySelector(tag) { return this.find(tag)[0]??null; }
  querySelectorAll() { return this.children; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children=items; }
  addEventListener(name,fn) { this[name]=fn; }
  get textContent() { return this.data+this.children.map(c=>c.textContent).join(""); }
  find(tag) { return [...(this.tag===tag?[this]:[]), ...this.children.flatMap(c=>c.find(tag))]; }
}
const doc = {createElement:tag=>new Box(tag),createDocumentFragment:()=>new Box("#fragment"),
  createTextNode:value=>new Box("#text",value)};

test("detail uses the original table row and header, with an escaped pipe in one cell",async()=>{
  const head="|名称|金额|", row="|甲\\|乙|12 元 "+A+"|";
  const raw=head+"\r\n|---|---|\r\n"+row;
  const start=raw.indexOf(row);
  const makeRow=(at,line,parts)=>ast("tableRow",at,at+line.length,parts.map(([v,x,w])=>
    ast("tableCell",at+x,at+x+w,[leaf(v,at+x,"text",w)])));
  const table=ast("table",0,raw.length,[
    makeRow(0,head,[["名称",1,2],["金额",4,2]]),
    makeRow(start,row,[["甲|乙",1,4],["12 元 "+A,6,5+A.length]])
  ]);
  const view=await createAnswerProjector(()=>root(raw,table))(fixture(raw,[[row,"a"]]));
  assert.equal(view.entries[0].span.text,row);
  assert.equal(view.entries[0].span.from,start);
  assert.match(view.entries[0].summary,/名称：甲\|乙.*金额：12 元/u);
  for(const entry of [undefined,view.entries[0]]) {
    let active=true, chosen;
    const rendered=renderAnswer(doc,view,{entry,onCite:link=>{chosen=link;},isCurrent:()=>active});
    await rendered.ready;
    const tree=rendered.fragment;
    assert.deepEqual(tree.find("th").map(t=>t.textContent),["名称","金额"]);
    assert.deepEqual(tree.find("td").map(t=>t.textContent),["甲|乙","12 元 "+A]);
    const [button]=tree.find("button");
    button.click();
    assert.equal(chosen,view.entries[0].links[0]);
    const first=tree.find("td")[0].find("#text")[0], second=tree.find("td")[1].find("#text")[0];
    const range=node=>({startContainer:node,endContainer:node,startOffset:0,endOffset:2});
    assert.equal(rendered.originalSelection(range(first)),null);
    const selected=rendered.originalSelection(range(second));
    assert.equal(selected.quote,"12");
    assert.equal(raw.slice(selected.from,selected.to),"12");
    assert.equal(rendered.originalSelection({...range(first),endContainer:second}),null);
    active=false;
    chosen=null;
    button.click();
    assert.equal(chosen,null);
    assert.equal(rendered.originalSelection(range(second)),null);
  }
});

test("bounded summaries, full details, long rows and no parsing during streaming",async()=>{
  const raw="证据".repeat(900)+A;
  let reads=0;
  const project=createAnswerProjector(text=>{reads++;return plain(text);});
  const x=fixture(raw);
  const pending=await project({...x,status:"streaming"});
  assert.equal(reads,0);
  assert.equal(renderAnswer(doc,pending).fragment.textContent,raw);
  const result=await project(x);
  assert.ok(size(result.entries[0].summary)<=80);
  assert.equal(result.entries[0].span.text,raw);
  assert.equal(renderAnswer(doc,result,{entry:result.entries[0]}).fragment.textContent,raw);
  const long="a".repeat(300000);
  const plainOnly=await project(fixture(long,[[long,""]]));
  assert.equal(reads,1);
  assert.equal(plainOnly.status,"unverified");
  assert.equal(renderAnswer(doc,plainOnly).fragment.textContent,long);
});

test("money stays text, math loads once with bounded options and failures stay local",async()=>{
  const amount="$5 到 $10 ", x="$$x$$", y="$$y$$";
  const raw=amount+x+" "+y;
  const offset=amount.length;
  const parsed=paragraph(raw,leaf(amount),leaf("x",offset,"inlineMath",x.length),
    leaf(" ",offset+x.length),leaf("y",raw.length-y.length,"inlineMath",y.length));
  const view=await createAnswerProjector(()=>parsed)(fixture(raw,[[raw,""]]));
  const seen=[];
  let loads=0;
  const loadMath=async()=>{
    loads++;
    return {render(value,target,options) {
      seen.push(options);
      if(value==="x") throw Error("bad");
      target.append(Object.assign(new Box("math","M"),{namespaceURI:"http://www.w3.org/1998/Math/MathML"}));
    }};
  };
  const result=renderAnswer(doc,view,{loadMath,mathSupported:true});
  await result.ready;
  assert.equal(loads,1);
  assert.equal(seen.length,2);
  assert.notEqual(seen[0].macros,seen[1].macros);
  for(const item of seen) {
    assert.equal(item.trust,false);
    assert.equal(item.strict,"error");
    assert.equal(item.throwOnError,true);
    assert.equal(item.output,"mathml");
    assert.ok(item.maxExpand<=500 && item.maxSize<=20);
  }
  assert.equal(result.fragment.textContent,amount+x+" M");
  for (const opts of [{loadMath,mathSupported:false},
    {loadMath:async()=>{throw Error("unavailable");},mathSupported:true}]) {
    const fallback=renderAnswer(doc,view,opts);
    await fallback.ready;
    assert.equal(fallback.fragment.textContent,raw);
  }
  assert.equal(loads,1);
});

test("untrusted markup and attributes stay inert, nested structure is retained",async()=>{
  const raw="<img src=x>正文";
  const nested=ast("strong",11,13,[leaf("正文",11)]);
  nested.data={hName:"script",hProperties:{onclick:"bad",style:"bad"}};
  const li=ast("listItem",0,13,[ast("paragraph",0,13,[leaf(raw.slice(0,11),0,"html"),nested])]);
  const tree=root(raw,{...ast("list",0,13,[li]),ordered:true,start:3});
  const view=await createAnswerProjector(()=>tree)(fixture(raw,[[raw,""]]));
  const {fragment}=renderAnswer(doc,view);
  assert.equal(fragment.textContent,raw);
  assert.equal(fragment.find("ol").length,1);
  assert.equal(fragment.find("li").length,1);
  assert.equal(fragment.find("strong")[0].textContent,"正文");
  for (const tag of ["img","a","script","button"]) assert.equal(fragment.find(tag).length,0);
});

test("table header and each data row retain separate identities through 120 rows",async()=>{
  const head="|项|值|";
  const header=ast("tableRow",0,head.length,[
    ast("tableCell",1,2,[leaf("项",1)]),ast("tableCell",3,4,[leaf("值",3)])
  ]);
  let raw=head+"\n|---|---|\n";
  const rows=[header], clauses=[];
  for (let i=0;i<120;i++) {
    const from=raw.length, key="第"+i+"行", value=i+"元"+(i%2?B:A);
    const line="|"+key+"|"+value+"|", pos=from+key.length+2;
    clauses.push([line,i%2?"b":"a"]);
    rows.push(ast("tableRow",from,from+line.length,[
      ast("tableCell",from+1,pos-1,[leaf(key,from+1)]),
      ast("tableCell",pos,pos+value.length,[leaf(value,pos)])
    ]));
    raw+=line+"\n";
  }
  const tree=root(raw,ast("table",0,raw.length-1,rows));
  const result=await createAnswerProjector(()=>tree)(fixture(raw,clauses));
  assert.equal(result.entries.length,120);
  assert.equal(result.proof.inline.length,120);
  const entry=result.entries.at(-1);
  assert.equal(entry.summary,"项：第119行 · 值：119元");
  const {fragment}=renderAnswer(doc,result,{entry,onCite:()=>{}});
  assert.equal(fragment.find("tr").length,2);
  assert.equal(fragment.find("button").length,1);
  assert.equal(fragment.find("button")[0].textContent,B);
});

test("the 10/12 contract survives reordered hits; a bad c5 cannot borrow a tag",async()=>{
  const expected=["ab","b","ba","","ab","a","ab","a","","a"];
  const clauses=expected.map((ids,i)=>["第"+i+"条 "+[...ids].map(id=>id==="a"?A:B).join(" ")+"。",ids]);
  const raw=clauses.map(([line])=>line).join("\r\n");
  const input=fixture(raw,clauses);
  input.hits.reverse();
  input.record.sources.reverse();
  const project=createAnswerProjector(plain);
  const good=await project(input);
  assert.deepEqual(good.proof.spans.map(s=>s.links.map(l=>l.source.info.id).join("")),expected);
  assert.equal(good.entries.length,8);
  assert.equal(good.proof.inline.length,12);
  input.record.claims[4].start++;
  const partial=await project(input);
  assert.equal(partial.proof.inline.length,10);
  assert.equal(partial.status,"partial");
  assert.equal(partial.entries.some(e=>e.id==="c4"),false);
});

test("abnormal completion is final, no content is promoted by unchecked ranges",async()=>{
  const raw="甲"+A;
  const input={...fixture(raw),proseRanges:[{from:0,to:raw.length}]};
  const project=createAnswerProjector(()=>paragraph(raw,leaf(raw,0,"inlineCode")));
  assert.equal((await project(input)).entries.length,0);
  assert.equal((await project({...input,status:"aborted"})).status,"interrupted");
  assert.equal((await project({...input,status:"history",meta:{stopped:true}})).status,"interrupted");
  assert.equal((await project({...input,status:"streaming"})).status,"pending");
});

test("old math result cannot replace a later row; malformed math and untrusted DOM degrade",async()=>{
  const raw="$$\nx\n$$";
  const project=createAnswerProjector(t=>root(t,leaf("x",0,"math",t.length)));
  const row={};
  const view=await project(fixture(raw,[[raw,""]]),row);
  let calls=0;
  const options={mathSupported:true,loadMath:async()=>({render(_,target,config) {
    calls++;
    assert.equal(config.displayMode,true);
    const math=new Box("math","wrong");
    math.namespaceURI="http://www.w3.org/1998/Math/MathML";
    math.attributes=[{name:"href",value:"bad"}];
    target.append(math);
  }})};
  const guarded=renderAnswer(doc,view,options);
  await guarded.ready;
  assert.equal(guarded.fragment.textContent,raw);
  const old=renderAnswer(doc,view,options);
  const broken="$$\nx";
  const malformed=await project(fixture(broken,[[broken,""]]),row);
  await old.ready;
  assert.equal(old.fragment.textContent,raw);
  const fallback=renderAnswer(doc,malformed,options);
  await fallback.ready;
  assert.equal(fallback.fragment.textContent,broken);
  assert.equal(calls,1);
});

test("text needs a prose parent and cannot contain hidden child nodes",async()=>{
  const raw="结果"+A;
  for (const tree of [root(raw,leaf(raw)), paragraph(raw,{...leaf(raw),children:[leaf(raw,0,"code")]})]) {
    const result=await createAnswerProjector(()=>tree)(fixture(raw));
    assert.equal(result.entries.length,0);
    assert.equal(result.proof.inline.length,0);
    assert.equal(result.status,"unverified");
  }
});

test("a label alone in the table head carries no assertion",async()=>{
  const raw="|标题"+A+"|";
  const cell=ast("tableCell",1,raw.length-1,[leaf("标题"+A,1)]);
  const head=ast("tableRow",0,raw.length,[cell]);
  const view=await createAnswerProjector(()=>root(raw,ast("table",0,raw.length,[head])))(fixture(raw));
  assert.equal(view.entries.length,0);
  assert.equal(view.proof.inline.length,0);
});
