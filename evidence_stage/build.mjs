import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {existsSync, mkdirSync, readFileSync, readdirSync, realpathSync, writeFileSync} from "node:fs";
import {basename, join, relative, resolve} from "node:path";
import {fileURLToPath} from "node:url";

const root=realpathSync(fileURLToPath(new URL(".",import.meta.url)));
const read=name=>readFileSync(join(root,name));
const json=name=>JSON.parse(read(name));
const sha=data=>createHash("sha256").update(data).digest("hex");
const pkg=json("package.json");
const direct={...pkg.dependencies,...pkg.devDependencies};

function checkDependencies() {
  assert.ok(existsSync(join(root,"package-lock.json")),"An audited npm v3 lock is required before bundling");
  const lock=json("package-lock.json");
  assert.equal(lock.lockfileVersion,3);
  const known=new Set();
  for (const [path,item] of Object.entries(lock.packages)) {
    if (!path) continue;
    assert.ok(path.startsWith("node_modules/") && !path.includes("..") && !path.includes("\\"));
    const name=path.split("node_modules/").at(-1);
    assert.match(name,/^(?:@[a-z0-9-]+\/)?[a-z0-9-]+$/);
    assert.match(item.version,/^\d+\.\d+\.\d+$/);
    assert.equal(item.resolved,`https://registry.npmjs.org/${name}/-/${name.split("/").at(-1)}-${item.version}.tgz`);
    assert.equal(item.license,"MIT");
    if (item.hasInstallScript) assert.equal(name,"esbuild");
    if (name==="katex") assert.equal(path,"node_modules/katex");
    assert.match(item.integrity,/^sha512-[\w+/]{86}==$/);
    if (!existsSync(join(root,path)) && item.optional) continue;
    assert.equal(realpathSync(join(root,path)),resolve(root,path));
    const installed=json(path+"/package.json");
    assert.equal(installed.name,name);
    assert.equal(installed.version,item.version);
    known.add(path);
  }
  for (const [name,version] of Object.entries(direct)) {
    const path="node_modules/"+name;
    assert.ok(known.has(path),name);
    assert.equal(lock.packages[path].version,version);
    assert.equal(lock.packages[path].integrity,pkg.buildIntegrity[name]);
  }
  return known;
}

// Omitted from the tarball. Source: https://github.com/remarkjs/remark-math/blob/d5d0660b150810a535bbb07eac6cc96a4510aa24/license
const licenses=new Map([["remark-math@6.0.0",{
  digest:"cb992262f361a5359e6771c28740d33c7041e15332ae8537fae40538992591a9",
  text:`(The MIT License)

Copyright (c) 2017 Junyoung Choi <fluke8259@gmail.com>

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
`
}]]);

function notices(inputs,known) {
  const paths=new Set();
  for (const input of Object.keys(inputs)) {
    if (!input.startsWith("node_modules/")) {
      assert.ok(["answer-entry.mjs","answer-tree.js","answer-render.js"].includes(input),input);
      continue;
    }
    const path=[...known].filter(p=>input.startsWith(p+"/")).sort((a,b)=>b.length-a.length)[0];
    assert.ok(path && !input.endsWith("index.dom.js"),input);
    paths.add(path);
  }
  return [...paths].sort().map(path=>{
    const license=readdirSync(join(root,path)).find(n=>/^licen[cs]e(\.md|\.txt)?$/i.test(n));
    const {name,version}=json(path+"/package.json");
    const extra=licenses.get(name+"@"+version);
    const body=license ? read(path+"/"+license).toString() : extra?.text;
    assert.ok(body?.trim() && (license || sha(body)===extra.digest),"Review the license before packaging "+path);
    return name+" "+version+"\n"+body.trim()+"\n";
  }).join("\n");
}

async function emit(known) {
  const tool=realpathSync(fileURLToPath(import.meta.resolve("esbuild")));
  assert.equal(tool,join(root,"node_modules","esbuild","lib","main.js"));
  assert.equal(process.env.ESBUILD_BINARY_PATH,undefined);
  const {build,version}=await import("esbuild");
  assert.equal(version,direct.esbuild);
  const decoder="decode-named-character-reference";
  const result=await build({
    absWorkingDir:root,entryPoints:["answer-entry.mjs"],bundle:true,format:"esm",
    platform:"browser",target:"es2022",splitting:true,write:false,metafile:true,
    external:["./evidence-model.js"],outdir:"dist",entryNames:"answer-[hash]",chunkNames:"part-[hash]",
    alias:{[decoder]:join(root,"node_modules",decoder,"index.js")},
    minify:true,legalComments:"eof",charset:"utf8"
  });
  const files=new Map();
  for (const file of result.outputFiles) {
    const name=basename(file.path);
    assert.match(name,/^(answer|part)-[A-Z0-9]+\.js$/);
    assert.doesNotMatch(file.text,/\.innerHTML\b|\beval\s*\(|new Function\s*\(/);
    assert.equal(relative(join(root,"dist"),file.path),name);
    files.set(name,file.contents);
  }
  const [entry]=[...files.keys()].filter(n=>n.startsWith("answer-"));
  assert.ok(entry);
  const outputs=result.metafile.outputs;
  const deferred=outputs["dist/"+entry].imports.filter(i=>i.kind==="dynamic-import");
  assert.equal(deferred.length,1);
  const math=basename(deferred[0].path);
  assert.equal(outputs["dist/"+math].entryPoint,"node_modules/katex/dist/katex.mjs");
  for (const [file,output] of Object.entries(outputs)) {
    if (file!=="dist/"+math) {
      assert.ok(Object.keys(output.inputs).every(path=>!path.startsWith("node_modules/katex/")));
    }
    for (const item of output.imports) {
      if (item.external) assert.equal(item.path,"./evidence-model.js");
      else assert.ok(Object.hasOwn(outputs,item.path));
      if (item.path==="dist/"+math) assert.equal(item.kind,"dynamic-import");
    }
  }
  files.set("evidence-model.js",read("evidence-model.js"));
  files.set("NOTICES.txt",Buffer.from(notices(result.metafile.inputs,known)));
  const manifest={entry,math,lock:sha(read("package-lock.json")),files:{}};
  for (const [name,data] of files) manifest.files[name]={sha256:sha(data),bytes:data.length};
  files.set("manifest.json",JSON.stringify(manifest,null,2)+"\n");
  mkdirSync(join(root,"dist"));
  for (const [name,data] of files) writeFileSync(join(root,"dist",name),data,{flag:"wx"});
  console.log(manifest);
}

const known=checkDependencies();
if (process.argv.includes("--emit")) await emit(known);
else console.log("Verified local lock and installed versions",known.size);
