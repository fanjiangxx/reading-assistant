import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {createHash} from "node:crypto";

const read=name=>JSON.parse(readFileSync(new URL(name,import.meta.url)));
const pkg=read("package.json");
const lock=read("package-lock.json");

test("every published package is exact and the math syntax extension shares the reviewed renderer",()=>{
  assert.equal(lock.lockfileVersion,3);
  const renderers=[];
  const installers=[];
  for (const [path,p] of Object.entries(lock.packages)) {
    if (!path) continue;
    const name=path.split("node_modules/").at(-1);
    assert.match(p.version,/^\d+\.\d+\.\d+$/);
    assert.equal(p.resolved,`https://registry.npmjs.org/${name}/-/${name.split("/").at(-1)}-${p.version}.tgz`);
    assert.match(p.integrity,/^sha512-[A-Za-z0-9+/]{86}==$/);
    assert.equal(p.license,"MIT");
    if (name==="katex") renderers.push(p.version);
    if (p.hasInstallScript) installers.push(name);
  }
  assert.deepEqual(renderers,[pkg.dependencies.katex]);
  assert.deepEqual(installers,["esbuild"]);
  for (const [name,version] of Object.entries({...pkg.dependencies,...pkg.devDependencies})) {
    assert.equal(lock.packages["node_modules/"+name].version,version);
    assert.equal(lock.packages["node_modules/"+name].integrity,pkg.buildIntegrity[name]);
  }
});

// KaTeX and remark are real. This sink only records the nodes and attributes they emit.
class Sink {
  constructor(localName,data="",namespaceURI="") {
    Object.assign(this,{localName,namespaceURI,data,children:[],attributes:[],style:{}});
  }
  setAttribute(name,value) { this.attributes.push({name,value}); }
  appendChild(node) { this.children.push(node); return node; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children=items; }
  set textContent(value) { this.children=[]; this.data=value; }
  get textContent() { return this.data+this.children.map(n=>n.textContent).join(""); }
  querySelectorAll(name) {
    return this.children.flatMap(child=>[
      ...(child.localName===name || (name==="*" && child.localName!=="#text")?[child]:[]),...child.querySelectorAll(name)
    ]);
  }
  querySelector(name) { return this.querySelectorAll(name)[0]??null; }
  addEventListener(name,listener) { this[name]=listener; }
}

const dir=new URL(".",import.meta.url);
const digest=data=>createHash("sha256").update(data).digest("hex");
const doc={
  compatMode:"CSS1Compat",defaultView:{MathMLElement:Sink},
  createTextNode:value=>new Sink("#text",value),createElement:name=>new Sink(name),
  createElementNS:(ns,name)=>new Sink(name,"",ns),createDocumentFragment:()=>new Sink("#fragment")
};
const bundle=process.argv.includes("--bundle");
const required=process.argv.includes("--required");
const missing=process.argv.includes("--missing-math");
const manifest=bundle?read("dist/manifest.json"):null;
let api, network=0;

if (bundle || required) {
  globalThis.document=doc;
  globalThis.fetch=()=>{network++;throw new Error("unplanned request");};
  if (bundle) assert.match(manifest.entry,/^answer-[A-Z0-9]+\.js$/);
  api=await import(new URL(bundle?"dist/"+manifest.entry:"answer-entry.mjs",dir));
  test.after(()=>assert.equal(network,0));
}

function input(raw,rows) {
  const hits=["A","B"].map(doc_id=>({doc_id,id:doc_id+"_001",page:3,text:doc_id+"资料"}));
  const sources=hits.map(h=>({...h,provided:true,retrieved:true,origin:"search",chunk_id:h.id,
    cited:rows.some(([,ids])=>ids.includes(h.doc_id)),start:0,end:3,boundary:"chunk",
    version:digest(h.text),chunk_version:digest(h.text)}));
  const body=raw.trim();
  let offset=0;
  const claims=rows.map(([text,ids],i)=>{
    const at=body.indexOf(text,offset);
    assert.ok(at>=0);
    offset=at+text.length;
    const start=[...body.slice(0,at)].length;
    const refs=[...ids].map(d=>({source_id:d+"_001",label:"["+d+"_001 p.3]",support:true}));
    return {id:"c"+(i+1),start,end:start+[...text].length,text,refs};
  });
  return {raw,sid:"books",turnId:"answer",status:"ok",hits,record:{turn_id:"answer",
    version:1,answer_version:digest(body),scope:["A","B"],claims,sources}};
}

const a="[A_001 p.3]", b="[B_001 p.3]";
function sample() {
  const rows=[
    ["🧭图4显示占比1.05%。"+a+"、"+b+"；","AB"],
    ["乙补充「外层『第一段。第二段；』范围保持。」"+b+"。","B"],
    ["双书对照"+b+" "+a+"。","BA"],["## 核对记录",""],
    ["|记录|甲项独有信息。"+a+"|乙项独有信息。"+b+"|","AB"],
    ["|附注|甲条目"+a+"|无|","A"],
    ["|反列|乙项独有信息。"+a+"|甲项独有信息。"+b+"|","AB"],
    ["公式 $x;y$ 与代码 `"+b+"` "+a+"。","A"],
    ["无关 [C_001 p.3]、[A_001 p.4]、[001 p.3]。",""],
    ["长句"+"依据".repeat(460)+"完结。"+a+"。","A"]
  ];
  const raw=rows.slice(0,3).map(r=>r[0]).join("")+"\n"+rows[3][0]+
    "\n|项目|甲|乙|\n|:--|--:|--:|\n"+rows.slice(4).map(r=>r[0]).join("\n");
  const x=input(raw,rows);
  x.record.claims[8].unresolved=["[C_001 p.3]","[A_001 p.4]","[001 p.3]"];
  return x;
}

const real=(name,fn)=>test(name,{skip:!api && "pass --required or --bundle in the audited build"},fn);
real("full dual-book answer: ten spans, twelve citations, exact body and table details",async()=>{
  const x=sample();
  assert.equal([...x.raw].length,1254);
  for (const status of ["ok","history"]) {
    const y={...x,status,meta:status==="history"?{evidence_v1:x.record}:{}};
    const view=await api.projectAnswer(y);
    assert.equal(view.raw,x.raw);
    assert.equal(view.entries.length,8);
    assert.deepEqual(view.proof.spans.map(s=>s.links.map(l=>l.source.info.doc_id).join("")),
      ["AB","B","BA","","AB","A","AB","A","","A"]);
    assert.equal(view.proof.inline.length,12);
    assert.equal(view.proof.spans.at(-1).end-view.proof.spans.at(-1).start,937);
    assert.ok(view.proof.inline.every(i=>i.link.support===null));
    const links=[];
    const render=api.paintAnswer(doc,view,{onCite:link=>links.push(link)});
    await render.ready;
    for (const btn of render.fragment.querySelectorAll("button")) btn.click();
    assert.equal(links.length,12);
    links.forEach((link,i)=>assert.equal(link,view.proof.inline[i].link));
    const entry=view.entries.find(e=>e.id==="c5");
    const detail=api.paintAnswer(doc,view,{entry,onCite:()=>{}});
    assert.deepEqual(detail.fragment.querySelectorAll("th").map(t=>t.textContent),["项目","甲","乙"]);
    assert.equal(detail.fragment.querySelectorAll("button").length,2);
  }
  const bad=structuredClone(x);
  bad.record.claims[4].start++;
  assert.equal((await api.projectAnswer(bad)).proof.inline.length,10);
  const warned=await api.projectAnswer({...x,warning:{cites:[a]}});
  assert.deepEqual(warned.proof.inline.map(i=>i.raw),Array(5).fill(b));
});

real("GFM escaped pipes, emphasized statements and Chinese punctuation retain raw offsets",async()=>{
  const line="| 甲\\|乙 | **22 元** "+a+" |";
  const tail="| 另一行 | *35 元* "+b+" |";
  const first="𠮷e\u0301，**增量**为 1.05%。"+b;
  const raw=["  "+first,"","| 部门 | 应收 |","| --- | --- |",line,tail,""].join("\r\n");
  const view=await api.projectAnswer(input(raw,[[first,"B"],[line,"A"],[tail,"B"]]));
  assert.equal(view.entries.length,3);
  const rendered=api.paintAnswer(doc,view,{onCite:()=>{}}).fragment;
  assert.equal(rendered.querySelectorAll("th").length,2);
  assert.equal(rendered.querySelectorAll("td")[0].textContent,"甲|乙");
  assert.equal(rendered.querySelectorAll("strong").length,2);
  assert.equal(rendered.querySelectorAll("em").length,1);
  const [p,q,r]=view.proof.inline;
  assert.deepEqual([p.from,q.from,r.from],[raw.indexOf(b),raw.indexOf(a),raw.lastIndexOf(b)]);
  assert.match(view.entries[1].summary,/部门：甲\|乙.*应收：22 元/);
  for (const e of view.entries) assert.equal(raw.slice(e.span.from,e.span.to),e.span.text);
});

real("inline and display math use actual MathML while price, errors and over-budget formulas stay literal",async()=>{
  const raw="价格 $5 到 $10，比较 $$x^2+\\frac{1}{2}$$。\n\n$$\n"+
    "\\sum_{i=1}^{n} \\sqrt{i}+\\begin{pmatrix}a&b\\\\c&d\\end{pmatrix}\n$$"+
    "\n\n错误 $$\\badmacro{x}$$，超长 $$"+"x".repeat(2049)+"$$。";
  const view=await api.projectAnswer(input(raw,[]));
  const result=api.paintAnswer(doc,view);
  await result.ready;
  const root=result.fragment;
  assert.match(root.textContent,/价格 \$5 到 \$10/);
  assert.match(root.textContent,/\\badmacro/);
  assert.ok(root.textContent.includes("$$"+"x".repeat(2049)+"$$"));
  if (missing) {
    assert.equal(root.querySelectorAll("math").length,0);
    assert.ok(root.textContent.includes("$$x^2+\\frac{1}{2}$$"));
    return;
  }
  assert.equal(root.querySelectorAll("math").length,2);
  for (const tag of ["mfrac","msqrt","mtable","msup"]) assert.ok(root.querySelector(tag),tag);
});

real("no opaque labels, unsafe nodes, external links, or active resources",async()=>{
  for (const body of ["`"+a+"`","$$"+a+"$$","\\"+a,"["+a+"](relative)",
    "<a href='relative'>"+a+"</a>","![alt "+a+"](relative)","&amp; "+a]) {
    const raw="示例 "+body;
    const v=await api.projectAnswer(input(raw,[[raw,"A"]]));
    assert.equal(v.proof.inline.length,0,raw);
    assert.equal(v.entries.length,0,raw);
  }
  const x=input("![](relative)\n\n<img src=x onerror=bad>\n\n数学 $$\\href{relative}{y}$$。",[]);
  const m=api.paintAnswer(doc,await api.projectAnswer(x));
  await m.ready;
  for (const e of m.fragment.querySelectorAll("*")) {
    assert.ok(!["a","img","script","iframe","style","svg"].includes(e.localName));
    assert.ok(e.attributes.every(attr=>!/^on|href|src|style/i.test(attr.name)));
  }
});

real("ambiguous math text cannot supply a citation or turn an isolated label into a claim",async()=>{
  for (const raw of ["$x$ "+a,"$x$ \x60code\x60 "+a,"文本 $"+a+"$","文字 $x$ "+a,"$$x$$ "+a]) {
    const view=await api.projectAnswer(input(raw,[[raw,"A"]]));
    assert.equal(view.entries.length,0,raw);
    assert.equal(view.proof.inline.length,0,raw);
  }
  const text="参照 $v$ 与示意 "+b+" \x60"+b+"\x60 的结果。"+a;
  const v=await api.projectAnswer(input(text,[[text,"BA"]]));
  assert.deepEqual(v.proof.inline.map(i=>i.raw),[a]);
});

real("over budget, aborted and stale runs cannot become interactive",async()=>{
  const text="字".repeat(250000)+a;
  const v=await api.projectAnswer(input(text,[[text,"A"]]));
  assert.equal(v.status,"unverified");
  assert.equal(v.proof.inline.length,0);
  const line="新值 "+a;
  const x=input(line,[[line,"A"]]);
  for (const status of ["streaming","stopped","error"]) {
    const interrupted=await api.projectAnswer({...x,status});
    assert.equal(interrupted.entries.length,0);
  }
  const calls=[];
  const old=await api.projectAnswer(x);
  const paint=api.paintAnswer(doc,old,{onCite:()=>calls.push(1)});
  await api.projectAnswer(input("另一轮",[]),x);
  paint.fragment.querySelector("button").click();
  assert.equal(calls.length,0);
});

real("KaTeX rejects active or styled output, isolates macros and caps the math queue",async()=>{
  const blocked=["\\pmb{x}","\\href{relative}{x}","\\includegraphics{relative}",
    "\\htmlClass{color}{x}","\\badmacro{x}"];
  const formulas=[...blocked,"\\gdef\\foo{X}\\foo","\\foo","x_1"];
  const raw=formulas.map(s=>"$$"+s+"$$").join("，");
  const rendered=api.paintAnswer(doc,await api.projectAnswer(input(raw,[])));
  await rendered.ready;
  const spans=rendered.fragment.querySelectorAll("span");
  assert.equal(spans.length,formulas.length);
  for (const [i,span] of spans.entries()) {
    const expected=!missing && (i===blocked.length || i===formulas.length-1);
    assert.equal(!!span.querySelector("math"),expected,formulas[i]);
    if (!expected) assert.equal(span.textContent,"$$"+formulas[i]+"$$");
  }
  const many=Array.from({length:33},(_,i)=>"$$z_"+i+"$$").join(" ");
  const result=api.paintAnswer(doc,await api.projectAnswer(input(many,[])));
  await result.ready;
  assert.equal(result.fragment.querySelectorAll("math").length,missing?0:32);
  assert.ok(result.fragment.textContent.endsWith("$$z_32$$"));
});

if (bundle && !missing) test("published entry, lazy math module, evidence model and notices are fully pinned",()=>{
  assert.equal(manifest.lock,digest(readFileSync(new URL("package-lock.json",dir))));
  assert.match(manifest.math,/^part-[A-Z0-9]+\.js$/);
  assert.ok(manifest.files[manifest.math]);
  assert.ok(manifest.files["evidence-model.js"]);
  const text=file=>readFileSync(new URL("dist/"+file,dir),"utf8");
  const notices=text("NOTICES.txt");
  assert.match(notices,/katex 0\.19\.1\n/);
  const license=notices.split("remark-math 6.0.0\n")[1];
  assert.equal(digest(license.slice(0,license.indexOf("SOFTWARE.")+9)+"\n"),
    "cb992262f361a5359e6771c28740d33c7041e15332ae8537fae40538992591a9");
  for (const [file,info] of Object.entries(manifest.files)) {
    assert.match(file,/^(?:(?:answer|part)-[A-Z0-9]+\.js|evidence-model\.js|NOTICES\.txt)$/);
    const bytes=readFileSync(new URL("dist/"+file,dir));
    assert.equal(bytes.length,info.bytes);
    assert.equal(digest(bytes),info.sha256);
    if (file.endsWith(".js")) assert.doesNotMatch(text(file),/\.innerHTML\b|\beval\s*\(|new Function\s*\(/);
  }
  assert.ok(text(manifest.entry).includes('import("./'+manifest.math+'")'));
});
