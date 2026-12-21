"""Check identical synthetic answers against the Python guard and the desk resolver."""

import json

from cite_check import check_cites
from tests.test_frontend_stop import run_browser

NODE = r"""
import fs from "node:fs";
import vm from "node:vm";
const context = vm.createContext({document:{querySelector:()=>null}});
const load = name => new vm.SourceTextModule(
  fs.readFileSync("static/js/"+name+".js", "utf8"), {context}
);
const modules = new Map([["./state.js", load("state")]]);
for (const [id,names] of [
  ["./library.js", ["showToast"]],
  ["./reader.js", ["isEpubDoc","paintBookWindow","paintMidPane"]],
  ["./scope.js", ["shortBookName"]]
]) modules.set(id, new vm.SyntheticModule(names, function(){}, {context}));
modules.set("./relations.js",load("relations"));
modules.set("./reading-layout.js",load("reading-layout"));
const evidence = load("evidence");
await evidence.link(id => modules.get(id));
await evidence.evaluate();
const deployed = load("../answer/evidence-model");
await deployed.link(()=>{ throw Error("unexpected dependency"); });
await deployed.evaluate();
const results = samples.map(({answer,hits})=>{
  const {items,unknown,mismatches} = evidence.namespace.resolveCitations(answer,hits);
  const projected = deployed.namespace.resolveCitations(answer,hits);
  if (JSON.stringify(projected.items) !== JSON.stringify(items)) throw Error(answer);
  return {unknown,mismatches,ids:items.map(c=>c.hit?.id || null)};
});
console.log(JSON.stringify(results));
"""


def test_desk_and_guard_resolve_the_same_tags():
    pool = [
        {"id": cid, "doc_id": doc, "page": page}
        for cid, doc, page in [
            ("ht", "A", 7), ("aq", "A", 2), ("B_ht", "B", 2), ("B_123", "B", 2),
            ("A_epub_161", "A", 3), ("B_161", "B", 4), ("a&b", "A", 8),
        ]
    ]
    samples = [
        ("36万元 [ht p.7]", ["ht"]),
        ("36万元 [ht p.2]", [None]),
        ("36万元 [ghost p.2]", [None]),
        ("36万元 [ht p.7] [ht p.2] [ghost p.2]", ["ht", None, None]),
        ("[ht p.７] [aq p.２] [ghost p.2]", [None, None, None]),
        ("[ht p.7] [ht p.2] [B_ht p.2]", ["ht", None, "B_ht"]),
        ("[ht p.2] [ht p. 2] [ghost p.2] [ghost p.2]", [None] * 4),
        ("[epub_161 p. 3] [161 p.3] [161 p.4]", ["A_epub_161", None, None]),
        ("[23 p.2] [123 p.02] [123 p.2]", [None, None, "B_123"]),
        ("🌙［ht p.7］ [aq p.2]［B_ht p.2］", ["ht", "aq", "B_ht"]),
        ("［ht p.2］［161 p.3］［ghost p.2］", [None, None, None]),
        ("［ht p.7] [ht p.7］ ［ht p.７］", [None]),
        ("［普通文本］ ［ht p. 7］ [aq p.2]", ["ht", "aq"]),
        ("[a&b p.8] [B_ht p.2] [aq p.2]", ["a&b", "B_ht", "aq"]),
        ("[  ht  p.7] [ht p. 7] [no\nmatch p.3]", ["ht", "ht"]),
    ]
    rows = [dict(answer=answer, hits=pool[:2] if i < 4 else pool) for i, (answer, _) in enumerate(samples)]
    results = run_browser("const samples=" + json.dumps(rows) + ";\n" + NODE)
    for row, (_, ids), result in zip(rows, samples, results, strict=True):
        answer = row["answer"]
        report = check_cites(answer, row["hits"])
        assert result["unknown"] == report["unknown_cites"], answer
        assert result["mismatches"] == report["page_mismatches"], answer
        assert result["ids"] == ids, answer


def test_highlight_keeps_the_exact_quote_inside_one_bounded_context():
    result = run_browser(r"""
import fs from "node:fs";
import vm from "node:vm";
class Element {
  constructor() {this.nodes=[]}
  setAttribute() {}
  append(...parts){this.nodes.push(...parts)}
  replaceChildren(...parts){this.nodes=parts}
  set textContent(value){this.nodes=[value]}
  get textContent(){return this.nodes.map(n=>typeof n==="string"?n:n.textContent).join("")}
}
const context=vm.createContext({document:{createElement:()=>new Element()}});
const layout=new vm.SourceTextModule(fs.readFileSync("static/js/reading-layout.js","utf8"),{context});
await layout.link(()=>{throw Error("unexpected dependency")});
await layout.evaluate();
const quote="原定九点开门";
function review(text,points=[],exact=true){
  const mark=new Element();
  mark.textContent=text;
  const focus=layout.namespace.markSource(mark,quote,points,exact);
  if (mark.textContent!==text) throw Error("source changed");
  const context=mark.nodes.find(n=>n.className==="quote-context");
  return [focus===mark ? null : focus.textContent,context?.textContent??null];
}
console.log(JSON.stringify([
  review("前一句。🌙原定九点开门，改为九点四十。无关句。"),
  review("原定九点开门，改为九点四十",[6]),
  review("原定九点开门，"+"长".repeat(200)),
  review("原定九点开门；原定九点开门",[],false),
]));
""")
    assert result == [
        ["原定九点开门", "🌙原定九点开门，改为九点四十"],
        ["原定九点开门", None],
        ["原定九点开门", None],
        [None, None],
    ]


def test_layout_keeps_clock_offsets_and_rejects_unrelated_numbers():
    result = run_browser(r"""
import fs from "node:fs";
import vm from "node:vm";
const document={
  createElement:()=>({}),
  createDocumentFragment:()=>({
    pieces:[],append(...parts){this.pieces.push(...parts)},
    get textContent(){return this.pieces.map(p=>p.textContent??p).join("")}
  }),
  createTreeWalker:el=>({nextNode(){if(this.currentNode)return false;this.currentNode=el.node;return true}})
};
const context=vm.createContext({document,NodeFilter:{SHOW_TEXT:4}});
const layout=new vm.SourceTextModule(fs.readFileSync("static/js/reading-layout.js","utf8"),{context});
await layout.link(()=>{throw Error("unexpected dependency")});
await layout.evaluate();
function clocks(data,doc="sample.docx") {
  const flow=layout.namespace.reflowDocument(doc);
  let pieces=[];
  const node={data,length:data.length,parentElement:{classList:{contains:()=>false}},
    replaceWith(fragment){pieces=fragment.pieces}};
  layout.namespace.layoutText({ownerDocument:document,node},"📚"+data,2,[],flow);
  if(pieces.length && pieces.map(p=>p.textContent??p).join("")!==data) throw Error("offsets changed");
  return pieces.filter(p=>p.className==="reading-clock").map(p=>p.textContent);
}
const valid="07 \n \n时20 \n　\n分";
console.log(JSON.stringify([
  clocks("值班\n"+valid+"\n停止检票。\n9时\n05分\n开门。"),
  clocks(valid,"sample.txt"),clocks("2025\n时20分\n24\n时21分\n07时\n68分\n12时30分\n08\n\n时15分")
]));
""")
    assert result == [["07 \n \n时20 \n　\n分", "9时\n05分"], [], []]
