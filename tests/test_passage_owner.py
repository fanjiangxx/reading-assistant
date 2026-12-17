"""Controller tests for hand-selected passages and hidden histories, without sockets."""

from pathlib import Path

import pytest

from tests.test_desk_continuity import source
from tests.test_frontend_stop import run_browser


def program(packets=None):
    parent = Path(__file__).parent
    script = source(packets)
    setup = script.split("const results=[];")[0]
    grid = script[script.index("function page(d,"):].split("if(!sample){")[0]
    hooks = {
        'async function desk(catalog,secure)': 'async function desk(catalog,secure,initial)',
        'texts.push(content(a,"旧正文"));': 'texts.push(initial);',
        'load("reader").namespace.setPendingPassage("旧正文");': """
          const reader=load("reader").namespace;
          reader.bindSelectionActions();
          const desktop=fs.readFileSync("static/js/desk.js","utf8");
          const event=desktop.slice(desktop.indexOf('document.addEventListener("draft-changed"'),
            desktop.indexOf('$("#new-session").onclick'));
          vm.runInContext(`(()=>{
            const {setPendingPassage}=readerModule;
            const {renderScopeChips}=scopeModule;
            ${event}
          })()`,Object.assign(context,{readerModule:reader,scopeModule:scope}));
          const chat=load("chat");
          await chat.link(k=>load(k.slice(2,-3)));
          await chat.evaluate();
          chat.namespace.bindComposer();""",
        'const history=[],menus=[],watchers=[];': """
          const history=[],menus=[],watchers=[],wire=[];
          const sid=doc=>doc===a&&sample ? sample.ask.session_id : doc;""",
        'session_id:doc,doc_id:doc': 'session_id:sid(doc),doc_id:doc',
        'const doc=new URL(path,location)': """
          if(["/ask","/tutor","/ask/evidence"].includes(route)){
            wire.push({route,method:opts.method??"GET",body:opts.body,
              query:Object.fromEntries(new URL(path,location).searchParams)});
            return new Promise(()=>{});
          }
          const doc=new URL(path,location)""",
        'document,fetch,location,Event,': 'document,fetch,location,EventTarget,Event,',
        'const modules=new Map();': 'delete stubs["chat-stream"];const modules=new Map();',
        'return {document,history,': 'return {wire,load,document,history,',
        'get:()=>top,set:x=>top=': """
          get:()=>thread.clientHeight?top:0,set:x=>{if(thread.clientHeight)top=""",
        'thread.scrollHeight-thread.clientHeight))': 'thread.scrollHeight-thread.clientHeight))}',
    }
    for before, after in hooks.items():
        assert setup.count(before) == 1, before
        setup = setup.replace(before, after)
    return setup + grid + (parent / "desk_passage_owner.js").read_text("utf8")


@pytest.fixture(scope="module")
def observations():
    return run_browser(program())


@pytest.mark.parametrize("area", ["passage", "layout"])
def test_continuity(observations, area):
    cases = [row for row in observations if row["area"] == area]
    assert cases
    assert not {row["name"]: row["error"] for row in cases if row.get("error")}
