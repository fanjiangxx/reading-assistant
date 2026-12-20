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
const results = samples.map(({answer,hits})=>{
  const {items,unknown,mismatches} = evidence.namespace.resolveCitations(answer,hits);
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
