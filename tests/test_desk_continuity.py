"""In-process UI controllers with fake transport, text ranges and focus removal."""

import json
from pathlib import Path

import pytest

from tests.test_frontend_publication_keys import probe
from tests.test_frontend_stop import run_browser


def source(packets=None):
    script = probe().split("const make=")[0]
    hooks = {
        "crypto:secure?{": "crypto:secure?{subtle:{digest:async(_,bytes)=>digest(bytes)},",
        'b="乙.pdf"': 'b=globalThis.sample?.peer || "乙.pdf"',
        "const document=new EventTarget()": "const storage=new Map(), document=new EventTarget()",
        "replaceChildren(...kids){": """replaceChildren(...kids){
          if(this!==document.activeElement && this.contains(document.activeElement)) {
            document.activeElement=document.body;
          }""",
        "focus(){document.activeElement=this;": """focus(opts){
          this.options=opts;document.activeElement=this;""",
        "let now=0": """document.body=new El("body");document.activeElement=document.body;
          const history=[],menus=[],watchers=[];
          const thread=get("thread");
          let top=0;
          Object.defineProperty(thread,"scrollTop",{
            get:()=>top,set:x=>top=Math.max(0,Math.min(x,thread.scrollHeight-thread.clientHeight))
          });
          let now=0""",
        "const table={": """const doc=new URL(path,location).searchParams.get("doc_id");
          if(route==="/sessions"||route==="/sessions/messages"){
            const packet=route==="/sessions"?{sessions:menus.shift()??[{session_id:doc,doc_id:doc}]}:
              {messages:await (history.shift()??messages(doc))};
            return {status:200,ok:true,headers:new Headers(),json:async()=>({ok:true,...packet})};
          }
          const table={""",
        "setItem:(k,v)=>writes.push([k,v])": "setItem:(k,v)=>{storage.set(k,v);writes.push([k,v]);}",
        "getItem:()=>null": "getItem:k=>storage.get(k)??null",
        "ResizeObserver:class{observe(){}}": """ResizeObserver:class{
          constructor(fn){this.fn=fn;}observe(el){watchers.push([el,this.fn]);}disconnect(){}}""",
        "const modules=new Map();": """
          delete stubs.sessions;
          delete stubs["chat-render"];
          Object.assign(stubs,{"chat-stream":["stopRun"],
            evidence:["openEvidence","renderHits"],answer:["queueAnswer"],
            markdown:["bindPreview","paintRich","stripCiteNote"]});
          const modules=new Map();""",
        'name==="landscape"?': """name==="paintRich"?(node,t)=>{node.textContent=t;}:
          name==="landscape"?""",
        "position.namespace.bindPosition();": """
          const sm=load("scope");
          if(sm.status==="unlinked")await sm.link(k=>load(k.slice(2,-3)));
          if(sm.status==="linked")await sm.evaluate();
          const scope=sm.namespace;
          document.addEventListener("draft-changed",scope.renderScopeChips);
          position.namespace.bindPosition();
          scope.bindScopePicker();
          load("chat-render").namespace.bindThreadScroll();""",
        "const boot=calls.slice();": """await flush();
          const boot=calls.slice();""",
        "return {get,state,upload": """return {document,history,menus,scope,storage,watchers,context,
          cache:bookTextCache,restore:load("state").namespace.restoreDraft,
          get,state,upload""",
    }
    for old, new in hooks.items():
        assert script.count(old) == 1, old
        script = script.replace(old, new)
    folder = Path(__file__).parent
    tests = "".join((folder / f"desk_{name}.js").read_text("utf8")
                    for name in ("continuity", "return"))
    prefix = ('import {createHash} from "node:crypto";\n'
              'const digest=b=>createHash("sha256").update(b).digest();\n')
    if packets:
        pair = packets["begin"]["body"]["books"]
        sample = {"name": pair[-1]["name"], "peer": pair[0]["name"], **packets}
        prefix += f"globalThis.sample={json.dumps(sample)};\n"
    return prefix + script + tests


@pytest.fixture(scope="module")
def observed():
    return run_browser(source())


@pytest.mark.parametrize("group", ["catalog", "focus", "reading", "history"])
def test_views(observed, group):
    rows = [v for v in observed if v["group"] == group]
    assert rows
    assert not {r["case"]: r["error"] for r in rows if r.get("error")}
