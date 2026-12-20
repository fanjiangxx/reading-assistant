"""Run the production follow-up controls and account state in an offline Node VM."""

from tests.test_frontend_stop import run_browser


def test_narrow_selection_disclosure_and_draft_lifetime():
    assert run_browser(PROBE) is True


PROBE = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const nodes = new Map();
class Element extends EventTarget {
  constructor() {
    super();
    this.value = this.textContent = "";
    this.hidden = false;
    this.children = [];
    this.classList = {remove() {}};
    this.attrs = new Map();
  }
  before(el) { nodes.set(el.id,el); }
  querySelector() { return null; }
  replaceChildren() { this.children = []; this.textContent=""; }
  append(...items) {
    this.children.push(...items);
    this.textContent+=items.map(el=>typeof el==="string" ? el : el.textContent).join("");
  }
  setAttribute(key,value) { this.attrs.set(key,String(value)); }
  getAttribute(key) { return this.attrs.get(key); }
  focus() { document.activeElement = this; }
  contains(el) { return this.children.includes(el); }
}
const get = id => {
  if (!nodes.has(id)) nodes.set(id,new Element());
  return nodes.get(id);
};
const document = Object.assign(new EventTarget(), {
  createElement:()=>new Element(), getElementById:get, querySelector:q=>get(q.slice(1))
});
const phone = Object.assign(new EventTarget(), {matches:true});
const context = vm.createContext({document,window:{matchMedia:()=>phone},Event});
const load = name=>new vm.SourceTextModule(fs.readFileSync("static/js/"+name+".js","utf8"),{context});
const stateModule = load("state"), chat = load("chat");
const stubs = {
  "./chat-render.js":["activeRunCount","isRunActive","renderRun","syncComposer"],
  "./chat-stream.js":["bindRun"], "./library.js":["showToast"], "./reader.js":["setPendingPassage"],
  "./scope.js":["renderScopeChips","shortBookName"],
  "./sessions.js":["createSessionForBook","fetchMessages","rememberSession"]
};
await chat.link(id=>id==="./state.js" ? stateModule : new vm.SyntheticModule(stubs[id],function(){
  if (id==="./scope.js") {
    this.setExport("shortBookName",name=>name);
    this.setExport("renderScopeChips",()=>{});
  }
},{context}));
await chat.evaluate();
const {state,followDraft,clearAccountState} = stateModule.namespace;
chat.namespace.bindFollowups();
const sources = ["甲","乙"].map(id=>({located:true,hit:{page:7},info:{id,title:id,text:id+"段"}}));
const proof = {sid:"a",turn:"t",sources};
state.currentSessionId = proof.sid;
state.proof = proof;
function add(i) {
  proof.current = sources[i];
  document.dispatchEvent(new Event("proof-located"));
  get("add-paragraph").onclick();
}
add(0);
get("challenge").onclick();
const question=get("problem"), chosen=get("chosen-evidence");
question.value="保留编辑中的质疑";
question.oninput();
assert.equal(chosen.hidden,false);
add(1);
assert.equal(chosen.hidden,true,"two passages must collapse while editing on a phone");
const toggle = nodes.get("selection-summary");
assert.equal(toggle.hidden,false);
assert.equal(toggle.getAttribute("aria-controls"),"chosen-evidence");
assert.equal(toggle.getAttribute("aria-expanded"),"false");
assert.match(toggle.textContent,/2/);
get("add-paragraph").onclick();
assert.match(get("proof-hint").textContent,/已经添加/);
toggle.onclick();
assert.equal(chosen.hidden,false);
assert.equal(toggle.getAttribute("aria-expanded"),"true");
assert.match(get("proof-hint").textContent,/已经添加/);
chosen.children[0].onclick();
assert.equal(toggle.hidden,true);
assert.equal(chosen.children.length,1);
assert.match(chosen.children[0].textContent,/乙.*7/);
add(0);
assert.equal(chosen.hidden,true);
phone.matches=false;
phone.dispatchEvent(new Event("change"));
assert.equal(chosen.hidden,false);
assert.equal(toggle.hidden,true);
phone.matches=true;
phone.dispatchEvent(new Event("change"));
assert.equal(chosen.hidden,true);
get("ask-proof").onclick();
assert.equal(chosen.hidden,false);
get("ask-proof").onclick();
assert.equal(chosen.hidden,true);
assert.equal(question.value,"保留编辑中的质疑");
assert.deepEqual(Array.from(followDraft(proof).selections,s=>s.source_id),["乙","甲"]);
clearAccountState();
assert.equal(toggle.hidden,true);
assert.equal(toggle.textContent,"");
assert.equal(question.value,"");
assert.equal(chosen.children.length,0);
assert.equal(followDraft(proof).selections.length,0);
console.log(true);
"""
