"""An exact reader mark requires the same PDF span in history, the reader and the response."""

import hashlib
import json

import pytest

from tests.test_frontend_stop import run_browser

VALID = {
    "same": [600], "outside": [600], "other_page": [600], "second_copy": [600],
    "clipped": [27], "child": [18], "window": [19, 6], "window_child": [6],
    "non_pdf": [600], "legacy_utf16": [600], "cross_book": [600],
}
REJECT = [
    "cached", "local_changed", "fresh", "prior_changed", "normalized", "trimmed", "newlines", "missing",
    "wrong", "upper", "array", "short", "newline_suffix", "null", "nested", "no_crypto",
    "no_doc", "wrong_doc", "wrong_id", "wrong_page", "no_count", "utf16_count",
    "invalid_start", "fraction", "out_of_book", "resplit", "child_digest", "window_digest",
    "denied", "legacy", "second_lookup",
]
LATE = ["book", "session", "account", "turn", "version", "selection", "source", "text", "request"]


def pdf_page(changed=False):
    """Page 3 for replay. Pages 1 and 2 have no text."""
    chars = [chr(0x5200 + i) for i in range(1201)]
    chars[8], chars[520], chars[1119] = "🪶", " ", "\t"
    chars[530:535] = "📙e\u0301\r\n"
    if changed:
        chars[699] = "改"
    return "".join(chars)


def replay(cases, responses=None):
    """Optional captured /book/locate JSON by case, for the identical synthetic inputs."""
    return run_browser(
        SCRIPT + "\nconst original=" + json.dumps(pdf_page()) + ";\nawait report("
        + json.dumps(cases) + "," + json.dumps(responses or {}) + ");"
    )


@pytest.mark.parametrize("case", ["same", "cached", "local_changed"])
def test_raw_python_bytes(case):
    page = pdf_page(changed=case == "cached")
    assert len(page) == 1201
    data = {
        "ok": True, "doc_id": "合成 & 甲.PDF", "chunk_id": "合成 & 甲.PDF_002", "page": 3,
        "start": 524, "end": 1124, "char_count": len(page) + 4, "preview": page[520:680] + "…",
        "span_sha256": hashlib.sha256(page[520:1120].encode("utf-8")).hexdigest(),
    }
    row = replay([case], {case: data})[case]
    assert row["mark"] == row["whole"] == row["sync"] == (case == "same")


@pytest.fixture(scope="module")
def trace():
    return replay([*VALID, *REJECT, *LATE])


def test_cached_third_page_same_preview(trace):
    record = trace["cached"]
    assert record["same_preview"]
    assert not record["same_digest"]
    assert record["offsets"] == [524, 1124, 1205]
    assert record["before_manual"] == ["locate"]
    assert not record["mark"]
    assert not record["sync"]
    assert not record["whole"]
    assert record["pieces"] == []
    assert record["snapshot"]
    assert record["page"]
    assert record["focus"]
    assert record["calls"] == ["locate", "section"]


@pytest.mark.parametrize("case", VALID)
def test_exact_original_range(trace, case):
    row = trace[case]
    assert row["calls"] == ["locate"]
    assert row["draft"]
    assert row["reader"]
    assert row["mark"]
    assert row["bytes"]
    assert row["whole"]
    assert row["sync"] == (case != "cross_book")
    assert row["position"]
    assert row["pieces"] == VALID[case]
    if case.startswith("window"):
        assert row["historic_window"]
        assert row["compact_label"]


@pytest.mark.parametrize("case", REJECT)
def test_uncertain_range_is_not_a_mark(trace, case):
    row = trace[case]
    assert row["draft"]
    assert row["reader"]
    assert not any(row[k] for k in ("sync", "mark", "whole", "excerpt", "pieces", "located"))
    assert row["snapshot"] == (case not in {"denied", "legacy"})
    assert row["before_manual"] == ["locate"] * (2 if case == "second_lookup" else 1)
    if case in {"cached", "missing", "fresh"}:
        assert row["page"]
        assert row["focus"]
        assert row["calls"] == ["locate", "section"]
    else:
        assert row["calls"] == row["before_manual"]


@pytest.mark.parametrize("case", LATE)
def test_change_while_hashing_or_fetching(trace, case):
    row = trace[case]
    assert row["paused"]
    assert row["untouched"]
    assert row["draft"]
    assert row["calls"] == ["locate"]
    assert not row["sync"]
    assert not row["mark"]
    assert not row["whole"]
    assert not row["excerpt"]
    assert not row["pieces"]


SCRIPT = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {createHash, webcrypto} from "node:crypto";

const sha = s=>createHash("sha256").update(s,"utf8").digest("hex");
const tick = ()=>new Promise(resolve=>setImmediate(resolve));
const slice = (s,a,b)=>Array.from(s).slice(a,b).join("");
const length = s=>Array.from(s).length;

function dom() {
  const nodes=new Map();
  class Node extends EventTarget {
    constructor(tag) {
      super();
      this.tag=tag;
      this.value="";
      this.hidden=false;
      this.children=[];
      this.dataset={};
      this.attrs=new Map();
      this.classList={add(){},remove(){},toggle(){}};
    }
    get textContent() {
      return this.children.map(c=>typeof c==="string"?c:c.textContent).join("");
    }
    set textContent(s) { this.replaceChildren(s); }
    append(...parts) { this.children.push(...parts); }
    appendChild(child) { this.append(child); }
    replaceChildren(...parts) { this.children=parts; }
    contains(node) { return this.children.includes(node); }
    before(node) { nodes.set(node.id,node); }
    setAttribute(k,v) { this.attrs.set(k,String(v)); }
    getAttribute(k) { return this.attrs.get(k); }
    querySelector() { return null; }
    querySelectorAll(q) { return q===".book-node"?this.children:[]; }
    focus() { document.activeElement=this; }
  }
  function get(id) {
    if (!nodes.has(id)) nodes.set(id,new Node(id));
    return nodes.get(id);
  }
  const document=Object.assign(new EventTarget(),{
    getElementById:get,querySelector:s=>get(s.slice(1)),querySelectorAll:()=>[],
    getSelection:()=>null,createElement:t=>new Node(t),createTextNode:s=>s
  });
  return {document,get};
}

async function desk(fetch,crypto) {
  const {document,get}=dom();
  const context=vm.createContext({document,fetch,crypto,URLSearchParams,TextEncoder,Event,CustomEvent,
    setTimeout(){},matchMedia:()=>Object.assign(new EventTarget(),{matches:false})});
  context.window=context;
  const stubs={
    "chat-render":["activeRunCount","isRunActive","renderRun","syncComposer"],
    "chat-stream":["bindRun"], "scope":["renderScopeChips","shortBookName"],
    "sessions":["createSessionForBook","fetchMessages"], "library":["showToast"]
  };
  const modules=new Map();
  function load(name) {
    if (modules.has(name)) return modules.get(name);
    const names=stubs[name];
    const mod=names ? new vm.SyntheticModule(names,function(){
      for (const key of names) this.setExport(key,s=>s);
    },{context}) : new vm.SourceTextModule(fs.readFileSync("static/js/"+name+".js","utf8"),{context});
    modules.set(name,mod);
    return mod;
  }
  for (const name of ["evidence-model","chat","evidence"]) {
    const mod=load(name);
    await mod.link(id=>load(id.replace(/^\.\//,"").slice(0,-3)));
    await mod.evaluate();
  }
  load("chat").namespace.bindFollowups();
  return {document,get,...load("state").namespace,...load("evidence-model").namespace,
    open:load("evidence").namespace.openEvidence};
}

async function scenario(name,response) {
  const nonPdf=name==="non_pdf" || name==="legacy_utf16";
  const doc=nonPdf?"甲.md":"合成 & 甲.PDF";
  const book=name==="cross_book"?"乙.pdf":doc;
  const id=doc+"_002",sid="active",page=3;
  const points=Array.from(original);
  const saved=points.slice(520,1120).join("");
  if (["fresh","cached"].includes(name)) points[699]="改";
  if (name==="outside") points[39]="改";
  const history=name==="prior_changed"?saved.replace(points[699],"改"):saved;
  if (name==="second_copy") points.push(...points.slice(520,1120));
  const current=points.join("");
  const prefix=(name==="other_page"?"另页":"")+"\n\n\n\n";
  const body=prefix+current;
  const local=name==="cached"?prefix+original:
    name==="local_changed"?body.replace(points[699],"改"):body;
  const start=length(prefix)+(name==="second_copy"?1201:520);
  const end=start+(name==="resplit"?570:600);
  const chunk=slice(body,start,end);
  const data={ok:true,doc_id:doc,chunk_id:id,page,start,end,char_count:length(body),
    preview:slice(chunk,0,160)+"…",span_sha256:sha(chunk)};
  if (name==="legacy_utf16") Object.assign(data,{
    start:slice(body,0,start).length,end:slice(body,0,end).length,char_count:body.length
  });
  const windowed=["window","window_child","window_digest"].includes(name);
  const child=["child","child_digest","window_child"].includes(name);
  const text=windowed?slice(saved,0,19)+"\n"+slice(saved,510,516):history;
  const lo=name==="clipped"?9:0,hi=lo?36:length(text);
  const info={id,chunk_id:id,doc_id:doc,page,provided:true,text:slice(text,lo,hi),start:lo,end:hi,
    boundary:windowed?"page_window":"chunk",window_breaks:windowed?[19]:[],
    version:sha(text),chunk_version:sha(history)};
  const mutations={
    upper:data.span_sha256.toUpperCase(),short:data.span_sha256.slice(1),
    array:[data.span_sha256],newline_suffix:data.span_sha256+"\n",wrong:"0".repeat(64),null:null,
    normalized:sha(chunk.normalize()),trimmed:sha(chunk.trim()),newlines:sha(chunk.replace("\r\n","\n")),
    window_digest:sha(text),child_digest:sha(slice(saved,7,25))
  };
  if (Object.hasOwn(mutations,name)) data.span_sha256=mutations[name];
  if (name==="nested") data.meta={span_sha256:data.span_sha256};
  if (nonPdf || name==="nested" || name==="missing") delete data.span_sha256;
  if (name==="wrong_doc") data.doc_id="乙.pdf";
  if (name==="no_doc") delete data.doc_id;
  if (name==="wrong_id") data.chunk_id=id+" ";
  if (name==="wrong_page") data.page++;
  if (name==="no_count") delete data.char_count;
  if (name==="utf16_count") data.char_count=body.length;
  if (name==="invalid_start") data.start=-1;
  if (name==="fraction") data.start+=.25;
  if (name==="out_of_book") data.end=length(body)+1;
  let release,entered,armed=false,paused=false;
  const gate=new Promise(ok=>{release=ok;});
  const pause=new Promise(ok=>{entered=ok;});
  async function hold() { paused=true;entered();await gate; }
  const late=["book","session","account","turn","version","selection","source","text","request"].includes(name);
  const crypto={subtle:{async digest(...args) {
    if (armed && name==="no_crypto") throw Error("unavailable");
    if (armed && late && name!=="request") await hold();
    return webcrypto.subtle.digest(...args);
  }}};
  const calls=[],errors=[];
  async function send(path,options={}) {
    const url=new URL(path,"https://desk.invalid/");
    const route=url.pathname.split("/").pop();
    calls.push(route);
    assert.equal(url.origin,"https://desk.invalid");
    assert.equal(options.method??"GET","GET");
    assert.equal(url.searchParams.get("doc_id"),doc);
    if (url.pathname==="/book/section") {
      assert.equal(url.searchParams.get("section_id"),"3");
      return {ok:true,json:async()=>({ok:true,doc_id:doc,page,section_id:"3",text:current})};
    }
    assert.equal(url.pathname,"/book/locate");
    assert.equal(url.searchParams.get("chunk_id"),id);
    if (name==="request") await hold();
    if (name==="denied") return {ok:false,status:403};
    if (name==="second_lookup" && calls.length===2) delete data.span_sha256;
    return {ok:true,status:200,json:async()=>response??data};
  }
  const ui=await desk((...args)=>send(...args).catch(e=>{errors.push(e.message);throw e;}),crypto);
  const {get,state,document}=ui;
  Object.assign(state,{currentUser:{username:"合成甲"},selectedBook:book,currentSessionId:sid,
    evidenceDoc:doc,evidenceText:local,bookFullText:doc===book?local:"乙书",bookPageTotal:3});
  get("book-list").append({dataset:{book:doc}});
  const reader=get("reader-body"),bodyEl=get("evidence-body"),input=get("problem");
  reader.textContent=state.bookFullText;
  reader.scrollTop=137;
  input.value="保留当前草稿";
  input.focus();
  const build=async(s,raw,turnId,extra={})=>{
    const hit={id:s.id,doc_id:doc,page,text:s.origin==="selection"?s.text:text};
    const record={version:1,turn_id:turnId,answer_version:sha(raw),sources:[s],claims:[],...extra};
    const proof=await ui.buildEvidenceModel({sid,turnId,raw,hits:[hit],record,status:"history"});
    proof.currentTurn=()=>true;
    assert.ok(proof.sources[0].key);
    return proof;
  };
  let proof=await build(info,"查证","parent");
  if (child) {
    const parent=proof;
    const a=windowed?20:7,b=windowed?26:25;
    const s={...info,origin:"selection",parent_source_id:id,id:"selection",start:a,end:b,
      text:slice(text,a,b),window_breaks:[]};
    proof=await build(s,"追问","child",{parent_turn_id:"parent",selections:[{source_id:id,quote:s.text}]});
    await ui.verifyParents({proof,entries:[]},{done:Promise.resolve(parent)});
    assert.equal(proof.origin,parent);
  }
  state.proof=name==="legacy"?null:proof;
  const source=proof.sources[0];
  const mark=()=>bodyEl.children.find(c=>c.tag==="mark");
  const whole=get("add-paragraph"),sync=get("sync-to-mid");
  armed=true;
  const pending=ui.open(source.hit);
  if (late) {
    await Promise.race([pause,pending]);
    if (name==="book") state.selectedBook="乙.pdf";
    if (name==="session") state.currentSessionId="new";
    if (name==="account") state.currentUser={username:"合成乙"};
    if (name==="turn") state.proof={...proof,turn:"next"};
    if (name==="version") proof.version=sha("different");
    if (name==="selection") proof.link={};
    if (name==="source") proof.selected=null;
    if (name==="text") state.evidenceText=body+"已替换";
    if (name==="request") state.evidenceToken++;
    bodyEl.textContent="新内容";
    get("evidence-meta").textContent="新出处";
    input.value="新草稿";
    release();
  }
  await pending;
  if (name==="second_lookup") {
    assert.ok(mark() && !whole.disabled);
    await ui.open(source.hit);
  }
  const before_manual=calls.slice();
  const button=bodyEl.children.find(c=>c.tag==="button");
  if (button && ["cached","fresh","missing"].includes(name)) {
    button.focus();
    await button.onclick();
  }
  assert.deepEqual(errors,[]);
  if (!late && state.proof) whole.onclick();
  const shown=source.info;
  const expected=start+(windowed?0:shown.start);
  const length16=slice(local,0,expected).length;
  const active=!get("evidence-actions").hidden;
  return {calls,before_manual,same_preview:data.preview===slice(history,0,160)+"…",
    offsets:[start,end,length(body)],same_digest:sha(history)===sha(chunk),
    reader:reader.scrollTop===137 && reader.textContent===state.bookFullText,
    draft:input.value===(late?"新草稿":"保留当前草稿"),
    mark:!!mark(),located:!!source.located,whole:active&&!whole.disabled,
    excerpt:active&&!get("add-excerpt").disabled,sync:!sync.disabled,paused,
    position:doc!==book?state.lastLocate===null:state.lastLocate?.start===length16,
    bytes:mark()?.textContent===shown.text,historic_window:mark()?.title==="回答时的同页摘录",
    compact_label:!get("evidence-meta").textContent.includes("回答时") &&
      get("evidence-meta").textContent.includes("第 "+page+" 页"),
    page:bodyEl.textContent.includes("当前版本") && bodyEl.children.some(c=>c.textContent===current),
    focus:!!button && document.activeElement===button,
    snapshot:bodyEl.textContent.includes("回答时的摘录") && bodyEl.children.some(c=>c.textContent===shown.text),
    untouched:bodyEl.textContent==="新内容" && get("evidence-meta").textContent==="新出处",
    pieces:ui.followDraft(proof).selections.map(s=>length(s.quote))};
}

async function report(cases,responses) {
  const output={};
  for (const name of cases) output[name]=await scenario(name,responses[name]);
  console.log(JSON.stringify(output));
}
"""
