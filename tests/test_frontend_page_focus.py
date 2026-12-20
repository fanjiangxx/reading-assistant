"""Page recheck focus with the signed review surface and a removable focused node."""

import json

import pytest

from tests.test_frontend_source_review import PROBE, packet
from tests.test_frontend_stop import run_browser

FOCUS = r"""
import fs from "node:fs";
import vm from "node:vm";
import {mock} from "node:test";

const html=fs.readFileSync("static/index.html","utf8");
const bodyTag=html.match(/<div[^>]*id="evidence-body"[^>]*>/)[0];
const actions=html.split('id="evidence-actions"')[1].split("</section>")[0];
const tools=Array.from(actions.replace(/<div id="proof-extras"[^>]*>[\s\S]*?<\/div>/,"").matchAll(/<button [^>]*id="([^"]+)"/g),m=>m[1]);

async function setup(pair,width) {
  const {locate:d,text:{text}}=pair.exact;
  const requests=[];
  let release;
  const pending=new Promise(done=>{release=done;});
  const create=vm.createContext;
  const capture=mock.method(vm,"createContext",(options,...args)=>{
    const {fetch,matchMedia}=options;
    options.matchMedia=query=>{
      const media=matchMedia(query);
      const max=query.match(/max-width:\s*(\d+)px/);
      if (max) media.matches=width<=Number(max[1]);
      return media;
    };
    options.fetch=(url,init={})=>{
      const u=new URL(url,"https://desk.invalid/");
      requests.push([init.method||"GET",u.pathname]);
      if (u.pathname!=="/book/section") return fetch(url,init);
      assert.equal(u.searchParams.get("doc_id"),d.doc_id);
      assert.equal(u.searchParams.get("section_id"),String(d.page));
      return pending;
    };
    return create(options,...args);
  });
  let c;
  try {
    c=await desk(text,{[d.chunk_id]:d,b:locationFor("b",3,text,4,524,d.doc_id)});
  } finally {capture.mock.restore();}
  await turn(c);
  await c.open(0);
  sync(c);
  pick(c,150,220);
  assert.equal(c.draft().selections[0].quote,cut(text,674,744));
  assert.equal(c.readerBody.scrollTop,579);
  c.locators[d.chunk_id]=pair.changed.locate;
  await c.open(0);
  assert.match(c.evidenceMeta.textContent,/版本/);
  return {c,requests,release};
}

function monitor(c) {
  const {document:doc,get,evidenceBody:body}=c;
  doc.body=get("BODY");
  body.closest=selector=>selector.includes("[hidden]") && get("sources").hidden ? get("sources") : null;
  const replace=body.replaceChildren.bind(body), focus=body.focus.bind(body);
  const events=[];
  body.replaceChildren=(...parts)=>{
    if (body.children.includes(doc.activeElement)) {
      doc.activeElement=doc.body;
      events.push("lost");
    }
    replace(...parts);
    events.push("paint");
  };
  body.focus=options=>{
    events.push(options?.preventScroll?"restore":"scroll");
    focus();
  };
  return events;
}

function enter(button,doc) {
  assert.equal(doc.activeElement,button);
  const key=Object.assign(new Event("keydown",{cancelable:true}),{key:"Enter"});
  if (button.dispatchEvent(key)) return button.onclick();
}

async function exercise(pair,width,status,move) {
  const {c,requests,release}=await setup(pair,width);
  const {document:doc,input,evidenceBody:body,get,state}=c;
  const button=body.children.find(el=>el.tag==="button");
  assert.equal(button.textContent,"查看当前版第 3 页");
  const events=monitor(c);
  button.focus();
  const reply=enter(button,doc);
  let expected=button;
  if (move==="input") {
    input.value="继续写草稿";
    input.focus();
    expected=input;
  }
  if (move==="blur") expected=doc.activeElement=doc.body;
  if (move==="close") {
    get("sources").hidden=true;
    doc.dispatchEvent(new Event("proof-closed"));
    expected=get("previous-link");
    expected.focus();
  }
  if (move==="source" || move==="repeat") {
    await c.open(move==="source"?1:0);
    expected=get("source-link");
    expected.focus();
  }
  if (move==="turn") {
    c.book=pair.changed.text.text;
    await turn(c,"next");
  }
  if (move==="book") state.selectedBook="Other.pdf";
  if (move==="account") state.currentUser={username:"合成乙"};
  if (move==="logout") {
    doc.dispatchEvent(new Event("account-clearing"));
    c.clearEvidence();
    state.currentUser=null;
    expected=get("auth-user");
    expected.focus();
  }
  if (move==="repaintInput") {
    doc.addEventListener("proof-located",()=>input.focus(),{once:true});
    expected=input;
  }
  if (move==="repaintClose") {
    doc.addEventListener("proof-located",()=>{get("sources").hidden=true;},{once:true});
    expected=doc.body;
  }
  if (move==="repaintTurn") {
    doc.addEventListener("proof-located",()=>{
      c.clearEvidence();
      body.textContent="下一轮";
    },{once:true});
    expected=doc.body;
  }
  const before=body.textContent;
  const oldMark=c.get("evidence-hit");
  release({ok:false,status});
  await reply;
  const out={events,requests,focus:doc.activeElement.tag,kept:doc.activeElement===expected,
    value:input.value,content:body.textContent.slice(0,8),
    unchanged:before===body.textContent && oldMark===c.get("evidence-hit")};
  if (move==="still") {
    const tabs=tools.filter(id=>!get(id).disabled && !get(id).hidden);
    const snapshot=report(c,0);
    Object.assign(out,{tabs,snapshot,body:body.textContent,hidden:get("evidence-actions").hidden,
      marked:!!c.get("evidence-hit"),excerpt:!get("add-excerpt").disabled});
    for (const id of tabs.slice(0,2)) get(id).focus();
    get("challenge").focus();
    await enter(get("challenge"),doc);
    input.value="保留我的追问";
    input.oninput();
    await c.press();
    out.after=report(c,0);
    get("cancel-follow").onclick();
    out.original=input.value;
  }
  out.logs=c.logs;
  return out;
}

async function focusCases(pair) {
  assert.match(bodyTag,/tabindex="0"/);
  const rows={};
  for (const width of [320,1480]) {
    for (const status of [403,404]) {
      rows[width+"-"+status]=await exercise(pair,width,status,"still");
    }
  }
  for (const move of ["input","blur","close","source","repeat","turn","book","account","logout",
                      "repaintInput","repaintClose","repaintTurn"]) {
    rows[move]=await exercise(pair,320,403,move);
  }
  console.log(JSON.stringify(rows));
}
"""


@pytest.fixture(scope="module")
def focus_rows():
    page = [chr(0x5200 + i) for i in range(1201)]
    page[670:673] = "📙e\u0301"
    previous = packet("\n\n\n\n" + "".join(page))
    page[700] = "改"
    pair = {"exact": previous, "changed": packet("\n\n\n\n" + "".join(page))}
    return run_browser(PROBE + FOCUS + "\nawait focusCases(" + json.dumps(pair) + ");")


WIDTH_STATUS = ["320-403", "320-404", "1480-403", "1480-404"]


@pytest.mark.parametrize("case", WIDTH_STATUS)
def test_restore_after_final_paint_only(focus_rows, case):
    row = focus_rows[case]
    assert row["focus"] == "evidence-body", row["events"]
    assert row["events"][0] == "lost"
    assert row["events"][-1] == "restore"
    assert row["events"].count("restore") == 1
    assert "scroll" not in row["events"]
    assert not row["hidden"]
    assert row["tabs"][:2] == ["proof-more", "ask-proof"]


@pytest.mark.parametrize("case", WIDTH_STATUS)
def test_failed_page_still_blocks_selected_quote(focus_rows, case):
    row = focus_rows[case]
    before, after = row["snapshot"], row["after"]
    assert not row["marked"]
    assert not row["excerpt"]
    assert "摘录" not in row["body"]
    assert before["draft"] == row["original"] == "普通草稿"
    assert after["draft"] == "保留我的追问"
    assert after["focus"]
    assert "移除" in after["hint"]
    assert ("不可用" if case.endswith("403") else "已失效") in after["labels"][0]
    for state in (before, after):
        assert state["picks"] == 1
        assert state["scroll"] == 579
        assert state["text"]
        assert not state["mark"]
        assert not state["whole"]
        assert not state["sync"]
        assert state["meta"] == "原始字数"
        assert state["pending"] == "普通框选"


@pytest.mark.parametrize("move", [
    "input", "blur", "close", "source", "repeat", "turn", "book", "account", "logout",
    "repaintInput", "repaintClose", "repaintTurn",
])
def test_late_denial_cannot_take_focus(focus_rows, move):
    row = focus_rows[move]
    assert row["kept"]
    assert not {"restore", "scroll"}.intersection(row["events"])
    if move == "repaintTurn":
        assert row["content"] == "下一轮"
    if move == "input":
        assert row["value"] == "继续写草稿"
    if move in {"source", "repeat", "turn", "book", "account", "logout"}:
        assert row["unchanged"]


def test_one_page_read_and_no_submission(focus_rows):
    for name, row in focus_rows.items():
        calls = [["GET", "/book/locate"]] * 2 + [["GET", "/book/section"]]
        if name in {"source", "repeat"}:
            calls.append(["GET", "/book/locate"])
        assert row["requests"] == calls
        log = row["logs"]
        assert not log["posts"]
        assert log["runs"] == log["history"] == 0
