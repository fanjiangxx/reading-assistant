"""Sources at answer level must never become sentence-level proof."""

import json
import subprocess
from pathlib import Path

import pytest

import tutor_agent as tutor
from tests.test_evidence_spans import RAW, A, B, parse

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("heading", ["**来源**", "### 来源", "参考资料", "Sources"])
def test_source_list_heading_does_not_make_a_claim(heading):
    record = parse(f"两册的内容不同。\n\n{heading}：{B} / {A}")
    assert not any(c["refs"] for c in record["claims"])
    assert not any(s["cited"] for s in record["sources"])


@pytest.mark.parametrize("status", ["history", "ok"])
def test_source_lists_are_navigation_only(status):
    text = f"一句话{A}。\n\n🛶 两册。\n### 来源：{B}、{A}\n\n`{A}`\n\n[A_001 p.9]\n\n```\n{B}\n```"
    record = parse(text)
    data = dict(raw=text, hits=RAW, record=record, status=status, sid="s", turnId=record["turn_id"])
    script = """
import fs from 'node:fs';
import {indexSourceLists} from './static/js/evidence-model.js';
const {entry}=JSON.parse(fs.readFileSync('static/answer/manifest.json'));
const {projectAnswer}=await import('./static/answer/'+entry);
const input=JSON.parse(fs.readFileSync(0,'utf8'));
async function test(p){
  const view=await projectAnswer(p);
  indexSourceLists(view,p);
  indexSourceLists(view,p);
  return [view.proof.claims.length,...view.proof.inline.map(i=>[i.raw,!!i.link.claim])];
}
const saved=await test(input);
const invalid=await test({...input,raw:'不同回答'+input.raw});
const interrupted=await test({...input,status:'stopped'});
const wrong=await test({...input,hits:input.hits.map(h=>({...h,text:h.text+'新'}))});
const warned=await test({...input,warning:{cites:['[B_001 p.3]']}});
const duplicate=await test({...input,hits:[...input.hits,input.hits[1]]});
input.record.sources[1].provided=false;
console.log(JSON.stringify([saved,invalid,interrupted,wrong,warned,duplicate,await test(input)]));
"""
    result = subprocess.run(
        ["node", "--experimental-default-type=module", "--input-type=module", "-e", script],
        cwd=ROOT, text=True, encoding="utf-8", input=json.dumps(data), capture_output=True, timeout=12,
    )
    assert result.returncode == 0, result.stderr
    single = [1, [A, True], [A, False]]
    assert json.loads(result.stdout) == [[1, [A, True], [B, False], [A, False]],
                                         [0], [0], [0], single, single, single]


@pytest.mark.parametrize("second", [True, False])
def test_tutor_checks_missing_selected_book_once_without_widening(monkeypatch, second):
    hits = [dict(RAW[0], id=f"A_{i}") for i in range(3)]
    other = RAW[1]
    requests = []

    def retrieve(query, *, k, doc_ids):
        requests.append((k, doc_ids))
        if doc_ids == ["B"]:
            return [other] if second else []
        return hits[:k]

    monkeypatch.setattr(tutor, "retrieve", retrieve)
    monkeypatch.setattr(tutor, "load_chunks", lambda: [*hits, other])
    monkeypatch.setattr(tutor, "_search_k", lambda: 3)
    bucket = []
    search = tutor._make_tools("A", bucket, [], ["A", "B", "B"])[0]
    text = search.invoke({"query": "对照"})
    assert requests == [(3, ["A", "B"]), (1, ["B"])]
    assert len(bucket) == 3
    assert [s["doc_id"] for s in bucket] == ["A", "A", "B" if second else "A"]
    assert ("doc=B" in text) == second
