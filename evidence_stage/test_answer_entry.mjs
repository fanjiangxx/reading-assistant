import assert from "node:assert/strict";
import test from "node:test";
import {createHash} from "node:crypto";
import {existsSync, readFileSync} from "node:fs";

import {createAnswerProjector} from "./answer-tree.js";

const dir = new URL(".",import.meta.url);
const pkg=JSON.parse(readFileSync(new URL("package.json",dir)));
const bundle=process.argv.includes("--bundle");
const absent=Object.keys(pkg.dependencies).filter(name=>
  !existsSync(new URL("node_modules/"+name+"/package.json",dir)));
const reason=absent.length && !bundle ? "unavailable staged packages: "+absent.join(", ") : false;
if (reason && process.argv.includes("--required")) throw Error(reason);
const sha = text=>createHash("sha256").update(text).digest("hex");

test("direct dependencies carry exact version and SHA512 pins",()=>{
  const versions={...pkg.dependencies,...pkg.devDependencies};
  assert.deepEqual(Object.keys(pkg.buildIntegrity).sort(),Object.keys(versions).sort());
  for (const [name,version] of Object.entries(versions)) {
    assert.match(version,/^\d+\.\d+\.\d+$/u);
    assert.equal(Buffer.from(pkg.buildIntegrity[name].split("-")[1],"base64").length,64);
  }
});

function record(raw,claim) {
  const body=raw.trim();
  const hit={id:"d_1",page:7,doc_id:"d",text:"摘录"};
  const source={...hit,start:0,end:2,chunk_id:hit.id,version:sha(hit.text),
    chunk_version:sha(hit.text),boundary:"chunk",provided:true,cited:true};
  const start=[...body.slice(0,body.indexOf(claim))].length;
  const ref={source_id:hit.id,label:"[d_1 p.7]"};
  return {raw,status:"ok",hits:[hit],sid:"s",turnId:"t",record:{turn_id:"t",scope:["d"],version:1,
    answer_version:sha(body),sources:[source],claims:[
      {id:"row",start,end:start+[...claim].length,text:claim,refs:[ref]}
    ]}};
}

function types(blocks) {
  return blocks.flatMap(b=>[b.type,...types(b.children??[])]);
}

test("real remark GFM + math, source positions and unsafe lookalikes",{skip:reason},async()=>{
  const path=bundle?JSON.parse(readFileSync(new URL("dist/manifest.json",dir))).entry:"answer-entry.mjs";
  const {projectAnswer}=await import(new URL((bundle?"dist/":"")+path,dir));
  await reviewContract(projectAnswer);
  const target="| 甲\\|乙 | 22 [d_1 p.7] |";
  const raw=["","  😀e\u0301 **核实** $5 到 $10，公式 $$a+b$$。",
    "","- 上层","  - 子项","","| 说明 | 数值 |","| --- | --- |",target,
    "","$$","a^2+b^2","$$","","~~~","[d_1 p.7]","~~~",""].join("\r\n");
  const input=record(raw,target);
  const result=await projectAnswer(input);
  for (const type of ["strong","inlineMath","math","table","tableRow","code"]) {
    assert.ok(types(result.blocks).includes(type),type);
  }
  assert.equal(types(result.blocks).filter(t=>t==="list").length,2);
  assert.equal(result.entries.length,1);
  assert.match(result.entries[0].summary,/说明：甲\|乙.*数值：22/u);
  assert.equal(result.proof.inline[0].from,raw.indexOf("[d_1 p.7]"));
  assert.equal(result.proof.inline.length,1);
  assert.equal(result.entries[0].span.text,target);
  for (const text of ["`[d_1 p.7]`","$$[d_1 p.7]$$","[[d_1 p.7]](relative)",
    "<em>[d_1 p.7]</em>","\\[d_1 p.7]","&amp; [d_1 p.7]"]) {
    const line="文字 "+text;
    const bad=await projectAnswer(record(line,line));
    assert.equal(bad.entries.length,0,text);
    assert.equal(bad.proof.inline.length,0,text);
  }
});

function pair() {
  const raw="两段复核 [b_1 p.7] [d_1 p.7]。";
  const x=record(raw,raw);
  const first=x.record.sources[0];
  const b={...x.hits[0],doc_id:"b",id:"b_1",text:"另一段"};
  x.hits.push(b);
  x.record.scope.push(b.doc_id);
  x.record.parent_turn_id="previous";
  x.record.claims[0].refs.unshift({source_id:b.id,label:"[b_1 p.7]"});
  x.record.sources.push({...first,...b,chunk_id:b.id,end:b.text.length});
  for (const s of x.record.sources) {
    s.version=s.chunk_version=sha("父段"+s.text);
    s.start+=2;
    s.end+=2;
    Object.assign(s,{origin:"selection",parent_source_id:s.id});
  }
  x.record.selections=x.record.sources.map(s=>({source_id:s.id,quote:s.text}));
  return x;
}

async function reviewContract(project) {
  const x=pair();
  const ids=view=>view.proof.inline.map(i=>i.link.source.info.id);
  const order=["b_1","d_1"];
  for (const status of ["ok","history"]) {
    const row=structuredClone(x);
    row.status=status;
    if (status==="history") row.meta={evidence_v1:row.record};
    assert.deepEqual(ids(await project(row)),order);
    for (const change of [
      s=>s.version="0".repeat(64),s=>s.turn_id="previous",s=>s.parent_turn_id="t",
      s=>s.parent_source_id="b_1",s=>delete s.chunk_version,
      (s,r)=>r.selections.push({...r.selections[0]}),(s,r)=>r.selections.shift(),
      (s,r)=>r.selections[0].quote+="改"
    ]) {
      const copy=structuredClone(row);
      change(copy.record.sources[0],copy.record);
      const result=await project(copy);
      assert.deepEqual(ids(result),["b_1"]);
      assert.equal(result.proof.sources[0].key,undefined);
      assert.equal(result.proof.sources[0].hit,copy.hits[0]);
    }
    const legacy=structuredClone(row);
    delete legacy.record.selections;
    assert.deepEqual(ids(await project(legacy)),[]);
    const reverse=structuredClone(row);
    reverse.hits.reverse();
    reverse.record.sources.reverse();
    reverse.record.selections.reverse();
    assert.deepEqual(ids(await project(reverse)),order);
    for (const value of [true,false,0,1,-1,"yes","no","false",{},[],null,undefined]) {
      const copy=structuredClone(row);
      if (value!==undefined) copy.record.claims[0].refs[0].support=value;
      const projected=await project(copy);
      assert.deepEqual(ids(projected),order);
      assert.ok(projected.entries[0].links.every(link=>link.support===null));
      assert.ok(projected.entries[0].span.refs.every(ref=>ref.support===null));
    }
  }
  const [a,b]=x.record.sources;
  const version=sha("父段"+a.text+b.text);
  Object.assign(a,{boundary:"page_window",version});
  Object.assign(b,{boundary:a.boundary,version,chunk_version:a.chunk_version,chunk_id:a.chunk_id,
    doc_id:a.doc_id,start:a.end,end:a.end+b.text.length,parent_source_id:a.id});
  x.hits[1].doc_id=a.doc_id;
  x.record.selections[1].source_id=a.id;
  assert.deepEqual(ids(await project(x)),order);
  x.record.selections[1].quote="篡改";
  assert.deepEqual(ids(await project(x)),["d_1"]);
  const whole=pair();
  whole.record.selections=[];
  assert.deepEqual(ids(await project(whole)),order);
}

const synthetic=createAnswerProjector(raw=>{
  const position={start:{offset:0},end:{offset:raw.length}};
  return {type:"root",position,children:[{type:"paragraph",position,
    children:[{type:"text",position,value:raw}]}]};
});

test("v1 review contract through a synthetic prose leaf",()=>reviewContract(synthetic));
for (const [name,crypto] of [
  ["missing crypto",undefined],["missing subtle",{}],
  ["rejection",{subtle:{digest:async()=>{throw Error("denied");}}}],
  ["throw",{subtle:{digest:()=>{throw Error("denied");}}}]
]) {
  test(name+" degrades to inert sources with a synthetic leaf",async t=>{
    t.mock.getter(globalThis,"crypto",()=>crypto);
    const x=pair();
    const result=await synthetic(x);
    assert.equal(result.status,"unverified");
    assert.equal(result.proof.sources.length,2);
    assert.equal(result.entries.length,0);
    assert.equal(result.proof.inline.length,0);
    assert.equal(result.proof.rejected[0].reason,"digest-unavailable");
  });
}

test("explicit no-hit refusal is distinct from uncertain legacy or stopped input",async()=>{
  const row={raw:"无法作答",sid:"s",turnId:null,record:null,hits:[],status:"refused"};
  const refusal=await synthetic(row);
  assert.equal(refusal.status,"no-evidence");
  assert.equal(refusal.entries.length,0);
  for (const patch of [{hits:null},{status:"history"},{hits:[null]}]) {
    assert.equal((await synthetic({...row,...patch})).status,"unverified");
  }
  assert.equal((await synthetic({...row,meta:{stopped:true}})).status,"interrupted");
});
