import {readFileSync as read} from "node:fs";
import assert from "node:assert/strict";

const matrix = read("../matrix.mjs","utf8");
const ready = read("../joined.mjs","utf8").split("  const env=await setup(), sid='一';")[1]
  .split("  await env.submit(sid,'原题'")[0];
const current = JSON.parse(read("tests/note_packets.json","utf8"));
const rig = matrix.replace('["chat", "chat-stream"', '["rounds", "chat", "chat-stream"')
  .replace('const {state,prepareStorage}', 'const {state,prepareStorage,runs}')
  .replace('return {$,state,notes', 'return {$,state,runs,notes')
  .replace("response({sessions:[]})",'response({sessions:[{session_id:"一",doc_id:"原册"}]})')
  .replace("  env.state.selectedBook='原册';",ready)
  .replace("  const q=Promise.withResolvers(), sequence=", "  e.runs.get = key=>env.runs.get(key);\n  const q=Promise.withResolvers(), sequence=")
  .replace("console.log(JSON.stringify({uiOld,apiOld,results}));","export {results};")
  .replace('let data=normal;', 'Object.assign(normal,'+JSON.stringify(current)+');let data=normal;');
async function run(source) {
  return (await import("data:text/javascript;base64,"+Buffer.from(source).toString("base64"))).results;
}
const original=await run(rig);
const extra=rig.slice(0,rig.indexOf("const results=[];"))+
  rig.slice(rig.indexOf("const results=[];"),rig.indexOf("const pause="))+
  "const pause=async()=>{await tick();await tick();await tick()};\n"+
  rig.slice(rig.lastIndexOf("if(!uiOld&&!apiOld){"))
    .replaceAll("新题","原题").replaceAll("新稿","原稿")
    .replace("q.resolve(data[sequence[index]])",`
      env.input.value='另一份草稿'; env.input.scrollTop=35;
      const pick=env.state.pendingPassage={text:'选段'};
      q.resolve(data[sequence[index]])`)
    .replace("  const info=",`
      assert.equal(env.input.value,'另一份草稿');
      assert.equal(env.input.scrollTop,35);
      assert.equal(env.state.pendingPassage,pick);
      assert.equal(env.streams.length,2);
      const info=`)
    .replace("expect('joined-'+index","expect('same-'+index")
    .replace("info);","info);\n"+
      "await e.load('saved_list');e.choose(id('exact'),'saved_detail');await pause();"+
      "assert.ok(e.open());assert.equal(e.body(),data.payload.body);");
const repeats=await run(extra);
for(const group of [original,repeats]){
  for (const row of group) if (!row.pass||/^(joined|same|SSE)/.test(row.name)) console.log(JSON.stringify(row));
  console.log("passed",group.filter(x=>x.pass).length,"of",group.length);
}
assert.equal(original.length,49);
assert.equal(repeats.length,3);
assert.deepEqual([...original,...repeats].filter(x=>!x.pass),[]);
