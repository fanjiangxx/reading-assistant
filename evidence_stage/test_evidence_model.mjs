import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";

const { buildEvidenceModel, codePointOffsets, resolveCitations } = await import(
  process.argv.includes("--integrated") ? "../static/js/evidence-model.js" : "./evidence-model.js"
);

const hash = text => createHash("sha256").update(text).digest("hex");
const cp = text => [...text].length;
const label = "[A_001 p.3]";
const line = "货重为19吨 " + label + "。";
const prefix = "\u001c \u0085\r\n  ";

function fixture(text = line, id = "A_001") {
  const hit = { id, doc_id: "A", page: 3, text: "📦货重为19吨。" };
  const source = { ...hit, chunk_id: id, start: 0, end: cp(hit.text), origin: "search",
    boundary: "chunk", clipped: false, retrieved: true, provided: true, cited: true,
    version: hash(hit.text), chunk_version: hash(hit.text) };
  const ref = { source_id: id, label, support: null, quote: "货重为19吨", start: 1, end: 7 };
  const claim = { id: "c1", start: 0, end: cp(text), text, refs: [ref], unresolved: [] };
  return { sid: "session", turnId: "first", status: "ok", raw: text, hits: [hit],
    record: { version: 1, turn_id: "first", scope: ["A"], doc_id: "A",
      answer_version: hash(text), sources: [source], claims: [claim] } };
}

function addClaim(input, text = line) {
  const start = cp(input.raw) + 2;
  input.raw += "\r\n" + text;
  input.record.answer_version = hash(input.raw);
  input.record.claims.push({ ...structuredClone(input.record.claims[0]), id: "c2",
    text, start, end: start + cp(text) });
}

function onlySources(model) {
  assert.ok(model.sources.length > 0);
  assert.equal(model.claims.length, 0);
  assert.equal(model.inline.length, 0);
  assert.ok(model.sources.every(source => source.links.length === 0));
}

test("map Python strip + code points to UTF16 without losing the original prefix or table", async () => {
  const row = String.raw`| **金额** | 4,657.81 ${label} | 甲\|乙 |`;
  const input = fixture("🧭e\u0301 图4 " + label + "。");
  const head = "| 项目 | 金额 | 注 |\r\n| --- | ---: | --- |\r\n";
  addClaim(input, head + row);
  const second = input.record.claims[1];
  second.text = row;
  second.start += cp(head);
  input.raw = prefix + input.raw + "\r\n\u3000";
  input.record.claims.reverse();
  const copy = structuredClone(input);
  const model = await buildEvidenceModel(input);
  assert.deepEqual(input, copy);
  assert.equal(model.raw, input.raw);
  assert.equal(model.spans[0].from, prefix.length);
  assert.equal(model.spans[1].from, input.raw.indexOf(row));
  assert.equal(model.spans[1].start, second.start);
  assert.equal(model.spans[1].end, second.end);
  assert.equal(model.spans[1].text, row);
  assert.deepEqual(model.claims.map(c => c.id), ["c1", "c2"]);
  assert.ok(model.raw.slice(model.spans[0].to, model.spans[1].from).includes(head));
  for (const c of model.spans) assert.equal(model.raw.slice(c.from, c.to), c.text);
});

test("same labels in two claims cannot rescue a damaged slice", async () => {
  const input = fixture();
  addClaim(input);
  input.record.claims[0].start++;
  const model = await buildEvidenceModel(input);
  assert.deepEqual(model.claims.map(c => c.id), ["c2"]);
  assert.equal(model.sources[0].links.length, 1);
  assert.ok(model.rejected.some(r => r.id === "c1"));
});

test("spans must be unique, in bounds and exact", async () => {
  for (const patch of [{start: 0.5}, {start: -1}, {end: 500}, {end: 0}, {text: "错" + line.slice(1)}, {id: ""}]) {
    const input = fixture();
    Object.assign(input.record.claims[0], patch);
    onlySources(await buildEvidenceModel(input));
  }
  const duplicate = fixture();
  addClaim(duplicate);
  duplicate.record.claims[1].id = "c1";
  onlySources(await buildEvidenceModel(duplicate));
  const overlap = fixture();
  overlap.record.claims.push({...overlap.record.claims[0], id: "c2"});
  onlySources(await buildEvidenceModel(overlap));
});

test("different turns, stale text and unconfirmed runs never share links", async () => {
  const input = fixture();
  const first = await buildEvidenceModel(input);
  const other = structuredClone(input);
  other.turnId = other.record.turn_id = "next";
  const next = await buildEvidenceModel(other);
  assert.notEqual(first.claims[0].key, next.claims[0].key);
  assert.notEqual(first.sources[0].key, next.sources[0].key);
  for (const patch of [{turnId: "next"}, {turnId: null}, {raw: line + "变更"},
    {record: null}, {record: {version: 0}}, {meta: {interrupted: true}},
    {meta: {stopped: true}}, {meta: {hits_source: "citations"}},
    ...[null, "streaming", "error", "aborted", "refused", "stopped"].map(status => ({status}))]) {
    onlySources(await buildEvidenceModel({...input, ...patch}));
  }
  assert.equal((await buildEvidenceModel({})).sources.length, 0);
  assert.equal((await buildEvidenceModel({...input, hits: []})).claims.length, 0);
  assert.equal((await buildEvidenceModel({...input, status: "history"})).claims.length, 1);
});

test("each edge needs an unambiguous source, page, chunk, scope and label", async () => {
  for (const change of [
    (s, h) => h.doc_id = "B", (s, h) => h.page = 4, s => s.chunk_id = "different",
    s => s.ambiguous = true, (s, h) => h.ambiguous = true, s => s.cited = false,
    s => s.version = "0".repeat(64), s => s.chunk_version = "1".repeat(64),
    s => s.start++, (s, h) => h.text = "另一个版本", (s, h) => h.chunk_id = "other",
    (s, h, r) => r.page = "4", (s, h, r) => r.doc_id = "B", (s, h, r) => r.chunk_id = "x",
    (s, h, r) => r.source_id = "x", (s, h, r) => r.turn_id = "old",
    (s, h, r) => delete r.label, (s, h, r) => r.label = "[A_001 p.4]",
    (s, h, r, x) => x.record.scope = ["B"],
    (s, h, r, x) => x.hits.push({...h, doc_id:"B"}),
    (s, h, r, x) => x.record.sources.push({...s}),
    (s, h, r, x) => x.record.claims[0].refs.push({...r}),
    (s, h, r, x) => x.record.claims[0].unresolved = [label],
    (s, h, r, x) => x.warning = {cites:[label]},
  ]) {
    const x = fixture();
    change(x.record.sources[0], x.hits[0], x.record.claims[0].refs[0], x);
    onlySources(await buildEvidenceModel(x));
  }
  const wrong = fixture("货重为19吨 [A_001 p.4]。");
  wrong.record.claims[0].refs[0].label = "[A_001 p.4]";
  onlySources(await buildEvidenceModel(wrong));
});

test("short labels require one match across documents, even if pages differ", async () => {
  const short = fixture(line.replace("A_001", "001"));
  short.record.claims[0].refs[0].label = "[001 p.3]";
  assert.equal((await buildEvidenceModel(short)).claims.length, 1);
  short.hits.push({ ...short.hits[0], id: "B_001", doc_id: "B", page: 7 });
  onlySources(await buildEvidenceModel(short));
});

test("quoted text needs its own exact, unique offsets; flags are independent", async () => {
  const input = fixture();
  const s = input.record.sources[0];
  s.retrieved = false;
  const model = await buildEvidenceModel(input);
  const entry = model.sources[0];
  assert.deepEqual([entry.info.retrieved,entry.info.provided,entry.info.cited], [false,true,true]);
  assert.equal(entry.links[0].quote, "货重为19吨");
  assert.equal(entry.links[0].support, null);
  input.record.claims[0].refs[0].start = 0;
  assert.equal((await buildEvidenceModel(input)).claims[0].links[0].quote, null);
  s.text += s.text;
  s.end = cp(s.text);
  s.version = s.chunk_version = hash(s.text);
  input.hits[0].text = s.text;
  input.record.claims[0].refs[0].start = 1;
  assert.equal((await buildEvidenceModel(input)).claims[0].links[0].quote, null);
});

test("only caller-confirmed ordinary AST leaves can expose inline ranges", async () => {
  const input = fixture("🧭 " + line);
  assert.equal((await buildEvidenceModel(input)).inline.length, 0);
  const from = input.raw.indexOf(label);
  input.proseRanges = [{from,to:from+label.length}];
  const model = await buildEvidenceModel(input);
  assert.equal(model.inline.length, 1);
  assert.equal(model.inline[0].from, from);
  assert.equal(model.inline[0].to, from+label.length);
  assert.equal(model.inline[0].link, model.claims[0].links[0]);
  input.proseRanges[0].from++;
  onlySources(await buildEvidenceModel(input));
  const mixed = fixture("示例 " + label + "，实测 " + line);
  onlySources(await buildEvidenceModel(mixed));
  mixed.proseRanges = [{from:mixed.raw.lastIndexOf(label),to:mixed.raw.length}];
  assert.equal((await buildEvidenceModel(mixed)).inline[0].from,mixed.raw.lastIndexOf(label));
  onlySources(await buildEvidenceModel(fixture("，。； " + label)));
});

test("resolver migration keeps the report shape and hit identity without mutating candidates", () => {
  const [first] = fixture().hits;
  const other = {...first, id:"B_001", doc_id:"B"};
  const {items, unknown, mismatches} = resolveCitations(
    "🧭 " + label + " [B_001 p. 3] [001 p.3] [A_001 p.4]", [other, first]);
  assert.equal(items[0].index, 3);
  assert.equal(items[0].hit, first);
  assert.equal(items[1].hit, other);
  assert.deepEqual(unknown, ["[001 p.3]"]);
  assert.deepEqual(mismatches, ["[A_001 p.4]（实际 p.3）"]);
  assert.equal(resolveCitations(label, [{...first, ambiguous:true}]).items[0].hit, null);
  assert.deepEqual(codePointOffsets("𠮷e\u0301\r\nZ",7), [7,9,10,11,12,13,14]);
});

test("no promotion of a retrieved but withheld candidate or an ambiguous reference", async () => {
  for (const provided of [false,null]) {
    const input = fixture();
    input.record.sources[0].provided = provided;
    const model = await buildEvidenceModel(input);
    assert.equal(model.sources[0].info.provided,provided);
    onlySources(model);
  }
  const invalid = fixture();
  invalid.record.claims[0].refs[0].ambiguous = true;
  onlySources(await buildEvidenceModel(invalid));
  const absent = fixture();
  absent.record.claims[0].refs = [];
  absent.record.sources[0].cited = false;
  const model = await buildEvidenceModel(absent);
  assert.equal(model.spans.length,1);
  onlySources(model);
});

test("a turn changed during the asynchronous hash cannot complete as the next turn", async () => {
  const input = fixture();
  const pending = buildEvidenceModel(input);
  input.record.turn_id = "changed";
  onlySources(await pending);
});

test("version and locator conflicts do not invalidate an unrelated edge", async () => {
  const input = fixture(line + " [B_001 p.3]");
  const b = {...input.record.sources[0], id:"B_001", doc_id:"B", chunk_id:"B_001"};
  input.hits.push({...input.hits[0],id:b.id,doc_id:b.doc_id});
  input.record.sources.push(b);
  input.record.scope.push("B");
  input.record.claims[0].refs.push({source_id:b.id,label:"[B_001 p.3]",page:7});
  const model = await buildEvidenceModel(input);
  assert.deepEqual(model.claims[0].links.map(l => l.source.info.id),["A_001"]);
  assert.equal(model.sources[1].links.length,0);
  assert.equal(model.rejected[0].reason,"invalid-reference");
});

test("clipped windows, page expansions and parent selections retain chunk identity", async () => {
  const clipped = fixture();
  const source = clipped.record.sources[0];
  clipped.hits[0].text = "  " + source.text + "备注";
  source.version = source.chunk_version = hash(clipped.hits[0].text);
  source.clipped = true;
  source.start += 2;
  source.end += 2;
  assert.equal((await buildEvidenceModel(clipped)).claims.length,1);
  const expanded = fixture();
  const page = expanded.record.sources[0];
  page.boundary = "page_window";
  page.text += "同页另一段";
  page.end = cp(page.text);
  page.version = hash(page.text);
  expanded.hits[0].text = page.text;
  assert.equal((await buildEvidenceModel(expanded)).claims.length,1);
  expanded.hits[0].chunk_version = hash("错版本");
  onlySources(await buildEvidenceModel(expanded));
  const follow = fixture();
  follow.record.parent_turn_id = "original";
  Object.assign(follow.record.sources[0], {
    chunk_id:"underlying", parent_source_id:"prior", origin:"selection", retrieved:false
  });
  assert.equal((await buildEvidenceModel(follow)).sources[0].info.chunk_id,"underlying");
});

test("a literal-only example cannot create an inline action or a relation", async () => {
  const input = fixture("示例 " + label);
  for (const proseRanges of [[],[{from:0,to:2}]]) {
    onlySources(await buildEvidenceModel({...input,proseRanges}));
  }
  input.record.claims[0].refs = [];
  input.record.sources[0].cited = false;
  onlySources(await buildEvidenceModel(input));
});

test("missing source scope, invalid window and stale history cannot authorize actions", async () => {
  const wrongDoc = fixture();
  delete wrongDoc.record.scope;
  wrongDoc.record.doc_id = "B";
  onlySources(await buildEvidenceModel(wrongDoc));
  const broken = fixture();
  broken.record.sources[0].boundary = "unknown";
  onlySources(await buildEvidenceModel(broken));
  const old = fixture();
  old.meta = {evidence_v1: {...old.record, answer_version: hash("earlier")}};
  onlySources(await buildEvidenceModel(old));
  const missing = fixture();
  missing.hits = [];
  const model = await buildEvidenceModel(missing);
  assert.equal(model.unbound.length, 1);
  assert.equal(model.claims.length, 0);
});

test("literal code, math and escaped forms are not independently discovered as citations", async () => {
  const input = fixture("行内 " + "`" + label + "`" +
    " 和公式 $x+" + label + "$ 及转义 \\" + label);
  input.record.claims[0].refs = [];
  onlySources(await buildEvidenceModel(input));
  const answer = fixture("值为 3.52%。 " + label);
  const {sources, claims} = await buildEvidenceModel(answer);
  assert.equal(claims[0].links[0].source, sources[0]);
  assert.equal(claims[0].links[0].claim, claims[0]);
  assert.equal(claims[0].links[0].quote,null);
});

for (const [name, crypto] of [
  ["missing crypto", undefined],
  ["missing subtle", {}],
  ["digest rejected", {subtle:{digest:async () => {throw new Error("denied");}}}],
  ["digest throws", {subtle:{digest:() => {throw new TypeError("unsupported");}}}],
]) {
  test(name + " leaves only the original sources", async t => {
    t.mock.getter(globalThis, "crypto", () => crypto);
    const row = fixture();
    row.proseRanges = [{from:0, to:row.raw.length}];
    const model = await buildEvidenceModel(row);
    onlySources(model);
    assert.equal(model.turn, null);
    assert.equal(model.sources[0].hit, row.hits[0]);
    assert.equal(model.sources[0].info, null);
  });
}

async function checkBindings(row) {
  if (row.status === "history") row.record = row.meta.evidence_v1;
  const offsets = codePointOffsets(row.raw);
  row.proseRanges = row.record.claims.flatMap(c => c.refs.map(ref => {
    const index = c.text.indexOf(ref.label);
    assert.ok(index >= 0 && index === c.text.lastIndexOf(ref.label));
    const from = offsets[c.start] + index;
    return {from, to:from + ref.label.length};
  }));
  const before = structuredClone(row);
  const result = await buildEvidenceModel(row);
  assert.deepEqual(row, before);
  assert.deepEqual(result.sources.map(s => s.hit), row.hits);
  const links = result.spans.flatMap(s => s.links);
  assert.deepEqual(links.map(l => l.source.info.id), row.expected);
  assert.deepEqual(result.inline.map(i => i.link.source.info.id), row.expected);
  assert.equal(result.sources.flatMap(s => s.links).length, links.length);
  for (const [i, item] of result.inline.entries()) {
    assert.equal(item.link, links[i]);
    assert.equal(row.raw.slice(item.from,item.to), links[i].label);
    assert.equal(links[i].support, null);
  }
  for (const span of result.spans) assert.ok(span.refs.every(r => r.support === null));
}

if (process.argv.includes("--records")) {
  const rows = JSON.parse(readFileSync(0,"utf8"));
  for (const row of rows) {
    if (row.expected) {
      test(row.name, () => checkBindings(row));
      continue;
    }
    test(row.name, async () => {
      const model = await buildEvidenceModel(row);
      assert.equal(model.spans.length, row.record.claims.length);
      assert.deepEqual(model.spans.map(c => c.links.map(l => l.source.info.id)),
        row.record.claims.map(c => c.refs.map(r => r.source_id)));
      assert.equal(model.inline.length, 0);
      assert.equal(model.turn, row.turnId);
      for (const span of model.spans) {
        assert.equal(row.raw.slice(span.from,span.to), span.text);
        assert.ok(span.links.every(link => link.support === null));
      }
      if (row.record.parent_turn_id) {
        assert.equal(model.parent,row.record.parent_turn_id);
        assert.deepEqual(model.selections,row.record.selections);
        return;
      }
      const corrupted = structuredClone(row);
      corrupted.record.claims[4].start++;
      const bad = await buildEvidenceModel(corrupted);
      assert.ok(!bad.claims.some(c => c.id === "c5"));
      assert.equal(bad.sources.flatMap(s => s.links).length,10);
      const last = structuredClone(row.record.claims.at(-1));
      last.refs = [row.record.claims[4].refs[1]];
      corrupted.record.claims = [last];
      onlySources(await buildEvidenceModel(corrupted));
      last.start = -1;
      onlySources(await buildEvidenceModel(corrupted));
      const reordered = await buildEvidenceModel({...row, hits:[...row.hits].reverse()});
      assert.deepEqual(reordered.claims.map(c => c.links.map(l => l.source.info.id)),
        model.claims.map(c => c.links.map(l => l.source.info.id)));
    });
  }
}
