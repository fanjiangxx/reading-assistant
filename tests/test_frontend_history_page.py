"""Offline account, reader and citation controls with a synthetic page service."""

import pytest

from tests.test_frontend_stop import run_browser


@pytest.fixture(scope="module")
def page():
    return run_browser(PROBE)


def assert_flags(result, **expected):
    for name, required in expected.items():
        assert bool(result[name]) is required, name


@pytest.mark.parametrize("case", ["same", "outside", "otherPage", "repeated", "breaks"])
def test_verified_chunk_remains_selectable(page, case):
    result = page[case]
    assert_flags(result, marked=True, whole=True, sync=True)
    assert_flags(result, bytes=True, button=False, reader=True)
    assert result["calls"] == ["text", "pages", "locate"]
    assert result["offset"]
    assert result["pieces"] == ([19, 6] if case == "breaks" else [600])


def test_no_repeated_lookup_or_stale_mark(page):
    result = page["second"]
    assert result["calls"] == ["text", "pages", "locate", "locate"]
    assert_flags(result, snapshot=True, locator=True, marked=False)
    assert_flags(result, sync=False, whole=False)
    assert result["pieces"] == []
    assert result["reader"]


@pytest.mark.parametrize("case", ["changed", "resplit", "noPosition", "wrongBook", "wrongPage"])
def test_unconfirmed_text_has_only_the_answer_snapshot(page, case):
    result = page[case]
    assert_flags(result, marked=False, whole=False, sync=False)
    assert result["pieces"] == []
    assert result["unchanged"]
    assert_flags(result, snapshot=True, locator=True)
    assert result["calls"] == ["text", "pages", "locate"]
    if case == "changed":
        assert result["samePreview"]
        assert "版本" in result["message"]


@pytest.mark.parametrize("case", ["missing", "unknown", "offline", "badGateway"])
def test_no_cause_or_reopen_advice_on_lookup_failure(page, case):
    result = page[case]
    assert all(word not in result["message"] for word in ("重开", "重新打开", "删除", "重建", "索引"))
    assert ("失败" if case in ("offline", "badGateway") else "未能定位") in result["message"]
    assert_flags(result, snapshot=True, button=True, locator=True)
    assert result["calls"] == ["text", "pages", "locate"]
    assert result["unchanged"]
    assert result["pieces"] == []


@pytest.mark.parametrize("case", ["foreign", "noPage", "outOfRange", "old"])
def test_no_guessed_jump(page, case):
    result = page[case]
    assert_flags(result, locator=True, button=False, unchanged=True)
    assert result["snapshot"] == (case != "old")
    assert result["calls"] == ["text", "pages"] + (["text"] if case == "foreign" else []) + ["locate"]
    assert_flags(result, marked=False, whole=False)
    assert result["pieces"] == []
    assert not result["excerpt"]


@pytest.mark.parametrize("case", ["denied", "removed", "textGone", "textFail", "anonymous"])
def test_no_restore_from_inaccessible_source(page, case):
    result = page[case]
    assert_flags(result, blank=True, button=False, whole=False)
    assert not result["marked"]
    assert result["pieces"] == []
    if case == "anonymous":
        assert result["calls"] == ["text", "pages"]
    if case in ("textGone", "textFail"):
        assert result["calls"] == ["text", "pages", "text"]
        assert ("失败" if case == "textFail" else "未能") in result["message"]


@pytest.mark.parametrize("case", [
    "manual", "manualChanged", "wrongSection", "foreignPage", "wrongNumber", "empty",
    "pageGone", "pageDenied", "pageTimeout", "removedMid",
])
def test_manual_page_is_a_separate_unmarked_read(page, case):
    result = page[case]
    assert result["calls"] == ["text", "pages", "locate", "section"]
    assert result["page"] == (case in ("manual", "manualChanged"))
    assert result["snapshot"] == (case not in {"pageGone", "pageDenied", "removedMid"})
    assert_flags(result, focus=True, unchanged=True)
    assert result["pieces"] == []
    assert_flags(result, whole=False, marked=False, sync=False)
    assert_flags(result, excerpt=False, retry=False)


@pytest.mark.parametrize("case", ["lateBook", "lateTurn", "lateSession", "lateSource", "latePage", "lateSwitch"])
def test_late_completion_does_not_replace_current_content(page, case):
    result = page[case]
    assert_flags(result, preserved=True, button=False)
    assert result["calls"][-1] == ("section" if case in ("latePage", "lateSwitch") else "locate")


@pytest.mark.parametrize("case", ["expired", "switched", "pageExpired", "pageSwitched"])
def test_account_gate_owns_identity_failure(page, case):
    result = page[case]
    assert_flags(result, cleared=True, blank=True, button=False)
    assert result["calls"] == ["text", "pages", "locate"] + (["section"] if case.startswith("page") else [])


PROBE = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {createHash, webcrypto} from "node:crypto";

const doc = "甲 & 卷.pdf", other = "乙.pdf", user = {username:"合成甲"};
const points = Array.from({length:1201}, (_,i)=>String.fromCodePoint(0x5200+i));
points[8] = "🪶";
points.splice(530,5,..."<a>e\u0301");
points[702] = "📙";
const original = points.slice(520,1120).join("");
const digest = text=>createHash("sha256").update(text).digest("hex");
const nodes = new Map();
class Element extends EventTarget {
  constructor(tag="div") {
    super();
    this.tag = tag;
    this.children = [];
    this.attrs = new Map();
    this.dataset = {};
    this.classList = {add(){},remove(){},toggle(){}};
    this.value = "";
    this.hidden = false;
    this.isConnected = true;
  }
  set textContent(text) { this.replaceChildren(text); }
  get textContent() { return this.children.map(x=>typeof x==="string"?x:x.textContent).join(""); }
  replaceChildren(...kids) {
    for (const node of this.children) if (typeof node!=="string") node.isConnected=false;
    this.children = kids;
  }
  append(...kids) { this.children.push(...kids); }
  appendChild(el) { this.append(el); return el; }
  contains(node) { return this.children.includes(node); }
  before(node) { nodes.set(node.id,node); }
  querySelector(s) { return s===".auth-sub" ? get("sub") : null; }
  querySelectorAll(s) { return s===".book-node" ? this.children : []; }
  setAttribute(k,v) { this.attrs.set(k,String(v)); }
  getAttribute(k) { return this.attrs.get(k) ?? null; }
  removeAttribute(k) { this.attrs.delete(k); }
  focus() { document.activeElement=this; }
  close() {}
  find(test) {
    if (test(this)) return this;
    for (const child of this.children) {
      const match=child.find?.(test);
      if (match) return match;
    }
  }
}
function get(id) {
  if (!nodes.has(id)) nodes.set(id,new Element());
  return nodes.get(id);
}
let document;
const makeDocument=()=>Object.assign(new EventTarget(),{
  createElement:tag=>new Element(tag), createTextNode:text=>text,
  getSelection:()=>null,getElementById:get, querySelector:s=>get(s.slice(1)),querySelectorAll:()=>[]
});
const location = new URL("https://desk.invalid/");
const tick = ()=>new Promise(resolve=>setImmediate(resolve));
const changed = name=>["changed","manualChanged"].includes(name);
async function scenario(name) {
  nodes.clear();
  document=makeDocument();
  const foreign = ["foreign","textGone","textFail"].includes(name);
  const book = foreign ? other : doc;
  const copy = points.slice();
  if (changed(name)) copy[699]="改";
  if (name==="outside") copy[39]="外";
  if (name==="repeated") copy.push(...points.slice(520,1120));
  const pageText = copy.join("");
  const full=(name==="otherPage"?"异":"")+"\n\n\n\n"+pageText;
  const start=Array.from(full).length-copy.length+(name==="repeated"?points.length:520);
  const hit={id:book+"_002",page:3,doc_id:book,text:original};
  const info={id:hit.id,chunk_id:hit.id,provided:true,text:original,title:book,
    page:3,doc_id:book,boundary:"chunk",chunk_version:digest(original),start:0};
  if (name==="breaks") Object.assign(info,{text:"甲".repeat(19)+"\n"+"乙".repeat(6),
    boundary:"page_window",window_breaks:[19]});
  const preview=copy.slice(520,680).join("");
  const calls=[];
  let release;
  const gate=new Promise(resolve=>{release=resolve;});
  const reply=(data,status=200)=>({status,ok:status===200,
    headers:new Headers(status===409?{"X-FinRAG-Account-Changed":"1"}:{}),json:async()=>data});
  async function fetch(path,options) {
    if (path==="/auth/me") return reply({user});
    const url=new URL(path,location);
    assert.equal(url.origin,location.origin);
    const route=url.pathname.split("/").pop();
    assert.equal(url.pathname,"/book/"+route);
    calls.push(route);
    assert.equal(options.headers.get("X-FinRAG-Account"),encodeURIComponent(user.username));
    assert.equal(options.mode,"same-origin");
    assert.equal(options.method||"GET","GET");
    const id=url.searchParams.get("doc_id");
    if (route==="text" || route==="pages") {
      assert.equal(id,route==="pages" || calls.length===1 ? doc : book);
      if (id===other && name==="textGone") return reply({},404);
      if (id===other && name==="textFail") return reply({},503);
      return reply({ok:true,doc_id:id,text:full,pages:name==="noPage"?0:name==="outOfRange"?2:3});
    }
    assert.equal(id,book);
    if (route==="section") {
      assert.equal(options.cache,"no-store");
      assert.equal(url.searchParams.get("section_id"),"3");
      await gate;
      if (name==="pageSwitched") return reply({},409);
      if (name==="pageExpired") return reply({},401);
      if (name==="pageGone") return reply({},404);
      if (name==="pageDenied") return reply({},403);
      if (name==="pageTimeout") throw Error("offline");
      const text=name==="empty"?"":pageText;
      return reply({ok:true,text,doc_id:name==="foreignPage"?other:doc,
        section_id:name==="wrongSection"?"4":"3",page:name==="wrongNumber"?4:3});
    }
    assert.equal(url.pathname,"/book/locate");
    assert.equal(url.searchParams.get("chunk_id"),info.chunk_id);
    if (!["latePage","lateSwitch"].includes(name)) await gate;
    if (name==="expired") return reply({},401);
    if (name==="switched") return reply({},409);
    if (name==="denied") return reply({},403);
    if (name==="offline") throw Error("offline");
    if (name==="badGateway") return reply({},503);
    if (name==="unknown") return reply({ok:false});
    if ((name==="second" && calls.length===3) || ["same","changed","manualChanged","outside","repeated","otherPage","breaks",
         "resplit","wrongBook","wrongPage","noPosition"].includes(name)) {
      const located={ok:true,preview,doc_id:name==="wrongBook"?other:doc,chunk_id:hit.id,
        page:name==="wrongPage"?4:3,start:name==="noPosition"?null:start,
        end:start+(name==="resplit"?550:600),char_count:Array.from(full).length};
      if (/\.pdf$/i.test(located.doc_id) && Number.isInteger(located.start) &&
          Number.isInteger(located.end) && located.start>=0 && located.start<located.end &&
          located.end<=located.char_count) {
        const span=Array.from(full).slice(located.start,located.end).join("");
        located.span_sha256=digest(span);
      }
      return reply(located);
    }
    return reply({error:"untrusted"},404);
  }
  const faults=[];
  const context=vm.createContext({
    document,location,AbortController,AbortSignal,Request,Headers,URL,URLSearchParams,
    fetch:async(...args)=>fetch(...args).catch(error=>{
      if (error.message!=="offline") faults.push(error.message);
      throw error;
    }),
    Event,CustomEvent,crypto:webcrypto,TextEncoder,clearTimeout,setTimeout(){},
    matchMedia:()=>Object.assign(new EventTarget(),{matches:false})
  });
  context.window=context;
  const stubs={
    "chat-render":["activeRunCount","isRunActive","renderRun","syncComposer"],
    "chat-stream":["bindRun"],"library":["showToast","refreshLibrary"],
    "scope":["renderScopeChips","shortBookName"],
    "notes":["refreshNotes","closeNoteSheet"],
    "sessions":["createSessionForBook","fetchMessages"]
  };
  const modules=new Map();
  function load(key) {
    if (modules.has(key)) return modules.get(key);
    const names=stubs[key];
    const mod=names ? new vm.SyntheticModule(names,function(){
      for (const name of names) this.setExport(name,x=>x);
    },{context}) : new vm.SourceTextModule(fs.readFileSync("static/js/"+key+".js","utf8"),{context});
    modules.set(key,mod);
    return mod;
  }
  for (const key of ["chat","auth","evidence"]) {
    const mod=load(key);
    await mod.link(id=>load(id.slice(2,-3)));
    await mod.evaluate();
  }
  const {state,clearEvidence,followDraft}=load("state").namespace;
  load("auth").namespace.bindAuth();
  load("chat").namespace.bindFollowups();
  await tick();
  assert.equal(state.currentUser,user);
  state.selectedBook=doc;
  state.currentSessionId="s";
  if (name!=="removed") get("book-list").append(...[book,doc].map(book=>({dataset:{book}})));
  document.addEventListener("reader-ready",()=>load("reader").namespace.paintMidPane());
  await load("reader").namespace.loadBook(doc);
  await tick();
  const reader=get("reader-body"),input=get("problem"), body=get("evidence-body");
  reader.scrollTop=315;
  input.value="保留草稿";
  input.focus();
  const model=new vm.SourceTextModule(fs.readFileSync("static/answer/evidence-model.js","utf8"),{context});
  await model.link(()=>{throw Error("unexpected import");});
  await model.evaluate();
  hit.text=info.text;
  info.end=Array.from(hit.text).length;
  info.version=digest(hit.text);
  const raw="核对页码";
  const record={version:1,turn_id:"turn",answer_version:digest(raw),sources:[info],claims:[]};
  const proof=await model.namespace.buildEvidenceModel({
    raw,hits:[hit],status:"history",sid:"s",turnId:"turn",record
  });
  assert.ok(proof.sources[0].key);
  proof.sources[0].title=book;
  proof.currentTurn=()=>true;
  if (name!=="old") state.proof=proof;
  if (name==="anonymous") state.currentUser=null;
  const latePage=["latePage","lateSwitch"].includes(name);
  const delay=name.startsWith("late");
  function change() {
    if (name==="lateBook" || name==="lateSwitch") state.selectedBook=other;
    if (name==="lateSession") state.currentSessionId="new";
    if (name==="lateSource") proof.selected={};
    if (name==="lateTurn" || name==="latePage") clearEvidence();
    body.textContent="新内容";
    get("evidence-meta").textContent="新标题";
  }
  const open=load("evidence").namespace.openEvidence(hit);
  await tick();
  if (delay && !latePage) change();
  if (!latePage) release();
  await open;
  if (name==="second") {
    assert.ok(body.find(el=>el.id==="evidence-hit"));
    await load("evidence").namespace.openEvidence(hit);
  }
  const manual=["manual","manualChanged","wrongSection","foreignPage","empty","pageGone",
                "pageDenied","pageTimeout","removedMid","wrongNumber","pageExpired","pageSwitched"].includes(name) || latePage;
  const button=()=>body.find(el=>el.tag==="button");
  const action=button();
  if (manual && action) {
    assert.match(action.textContent,/当前版.*3/);
    action.focus();
    const pending=action.onclick();
    if (action.onclick) action.onclick();
    if (latePage) change();
    if (name==="removedMid") get("book-list").replaceChildren();
    release();
    await pending;
    await tick();
    if (name==="manual" || name==="manualChanged") {
      assert.equal(action.getAttribute("aria-expanded"),"true");
      action.onclick();
      assert.equal(action.getAttribute("aria-expanded"),"false");
      action.onclick();
      assert.equal(action.getAttribute("aria-expanded"),"true");
    }
  }
  assert.deepEqual(faults,[]);
  const whole=get("add-paragraph"),excerpt=get("add-excerpt");
  const mark=body.find(el=>el.tag==="mark");
  if (state.proof) {
    document.dispatchEvent(new Event("selectionchange"));
    whole.onclick();
    if (excerpt.disabled) excerpt.onclick();
  }
  const message=get("evidence-meta").textContent;
  const all=body.textContent;
  assert.ok(!all.includes("untrusted") && !message.includes("untrusted"));
  return {
    calls,message,marked:!!mark,whole:!get("evidence-actions").hidden && !whole.disabled,
    excerpt:!get("evidence-actions").hidden && !excerpt.disabled,
    sync:!get("sync-to-mid").disabled,button:!!button(),
    retry:manual && !!button() && !button().disabled && !all.includes(pageText),
    offset:state.lastLocate?.start===Array.from(full).slice(0,start).join("").length,
    bytes:!!mark && digest(mark.textContent)===digest(info.text),
    locator:message.includes(book) && message.includes("第 3 页"),
    samePreview:preview===Array.from(original).slice(0,160).join(""),
    snapshot:all.includes("回答时的摘录") && !!body.find(el=>el.textContent===original),
    page:all.includes("当前版本") && !!body.find(el=>!el.hidden && el.textContent===pageText),
    blank:!all.includes(original) && !all.includes(pageText),
    preserved:all==="新内容" && message==="新标题",
    focus:document.activeElement===action || document.activeElement===body,
    cleared:!state.currentUser && !state.proof && !input.value,
    reader:reader.scrollTop===315 && reader.textContent===full && input.value==="保留草稿",
    unchanged:reader.scrollTop===315 && reader.textContent===full && input.value==="保留草稿" &&
      state.bookPageCurrent===1 && (manual || document.activeElement===input),
    pieces:followDraft(proof).selections.map(s=>Array.from(s.quote).length)
  };
}
const results={};
for (const name of ["second","same","outside","otherPage","repeated","breaks","changed","resplit","wrongBook",
  "wrongPage","noPosition","missing","unknown","offline","badGateway","foreign","noPage","outOfRange",
  "old","denied","removed","textGone","textFail","anonymous","manual","manualChanged","wrongSection",
  "foreignPage","empty","pageGone","lateBook","lateTurn","lateSession","lateSource","latePage","lateSwitch",
  "wrongNumber","pageDenied","pageTimeout","removedMid","expired","switched","pageExpired","pageSwitched"]) results[name]=await scenario(name);
console.log(JSON.stringify(results));
"""
