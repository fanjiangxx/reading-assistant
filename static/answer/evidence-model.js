// Tag recognition alone grants no inline action. Only an AST text range can do that.
export const CITE_RE = /(?:\[(?=[^\[\]［］\r\n]*\])|［(?=[^\[\]［］\r\n]*］))([^\[\]［］\r\n]+?)[ \t　]+p\.[ \t　]*(\p{Decimal_Number}+)[\]］]/gu;
const nonempty = value => typeof value === "string" && value.trim().length > 0;
const array = value => Array.isArray(value) ? value : [];
function pageOf(row) {
  const page = row?.page;
  return typeof page === "string" || Number.isSafeInteger(page) ? String(page).trim() : "";
}
const tagOf = (id, page) => "[" + id + " p." + page + "]";
const fieldMatches = (row, key, value) => !(key in row) || row[key] === value;

export function uniqueQuote(text, quote) {
  return typeof text === "string" && nonempty(quote) &&
    text.includes(quote) && text.indexOf(quote) === text.lastIndexOf(quote);
}

export function codePointOffsets(text, base = 0) {
  const offsets = [base];
  for (const char of text) {
    base += char.length;
    offsets.push(base);
  }
  return offsets;
}

function sourceMatches(pool, id) {
  const exact = pool.filter(h => nonempty(h?.id) && h.id.trim() === id);
  return exact.length ? exact : pool.filter(h => nonempty(h?.id) && h.id.endsWith("_" + id));
}

export function resolveCitations(text, hits) {
  const pool = array(hits);
  const items = [];
  const unknown = new Set();
  const mismatches = new Set();
  let incomplete = !pool.length;
  for (const match of text.matchAll(new RegExp(CITE_RE))) {
    const id = match[1].trim();
    const page = match[2];
    const tag = tagOf(id, page);
    const item = {raw:match[0], index:match.index, id, page, tag, hit:null};
    items.push(item);
    const matches = sourceMatches(pool, id);
    const hit = matches[0];
    if (!id || matches.length !== 1 || hit.ambiguous) {
      unknown.add(tag);
      if (matches.length > 1 || hit?.ambiguous) incomplete = true;
    } else if (!pageOf(hit) || !nonempty(hit.doc_id)) {
      incomplete = true;
    } else if (pageOf(hit) !== page) {
      mismatches.add(tag + "（实际 p." + pageOf(hit) + "）");
    } else {
      item.hit = hit;
    }
  }
  return {items, unknown:[...unknown], mismatches:[...mismatches], incomplete};
}

async function digest(text) {
  const bytes = new TextEncoder().encode(text);
  const result = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(result), x => x.toString(16).padStart(2, "0")).join("");
}

function uniqueBy(rows, key) {
  const index = new Map();
  for (const row of rows) {
    const id = row?.[key];
    if (nonempty(id)) index.set(id, index.has(id) ? null : row);
  }
  return index;
}

function validRange(start, end, length) {
  return Number.isSafeInteger(start) && Number.isSafeInteger(end) &&
    start >= 0 && start < end && end <= length;
}

function sameLocator(row, source, turn) {
  return fieldMatches(row, "turn_id", turn) && fieldMatches(row, "doc_id", source.doc_id) &&
    fieldMatches(row, "chunk_id", source.chunk_id) && fieldMatches(row, "version", source.version) &&
    fieldMatches(row, "chunk_version", source.chunk_version) &&
    (!("page" in row) || pageOf(row) === pageOf(source));
}

function selectedOnce(source, record) {
  const {selections, sources} = record;
  if (!Array.isArray(selections)) return false;
  if (!selections.length) return true;
  const {parent_source_id: parent, text} = source;
  return selections.filter(s => s?.source_id === parent && s.quote === text).length === 1 &&
    sources.filter(s => s?.parent_source_id === parent && s.text === text).length === 1;
}

function sourceAgrees(hit, source, record, hash) {
  if (!source || source.ambiguous || hit.ambiguous || !nonempty(source.doc_id) ||
      !nonempty(source.chunk_id) || !pageOf(source) || !nonempty(source.text) ||
      !fieldMatches(source, "turn_id", record.turn_id) ||
      !fieldMatches(source, "parent_turn_id", record.parent_turn_id) ||
      !nonempty(source.version) || !nonempty(source.chunk_version) ||
      !/^[0-9a-f]{64}$/.test(source.version) || !/^[0-9a-f]{64}$/.test(source.chunk_version) ||
      !nonempty(hit.text) || !sameLocator(hit, source, record.turn_id) ||
      hit.doc_id !== source.doc_id || pageOf(hit) !== pageOf(source)) return false;
  if (!["chunk", "page_window"].includes(source.boundary)) return false;
  const scope = record.scope ?? (record.doc_id ? [record.doc_id] : null);
  if (scope != null && !array(scope).includes(source.doc_id)) return false;
  const {start, end, text} = source;
  if (!validRange(start, end, Number.MAX_SAFE_INTEGER) || end-start !== [...text].length) return false;
  if (source.boundary === "chunk" && source.version !== source.chunk_version) return false;
  if (source.origin === "selection" || record.parent_turn_id != null) {
    // Selection digests cover the parent window and chunk, not the selected substring.
    return source.origin === "selection" && nonempty(record.parent_turn_id) &&
      nonempty(source.parent_source_id) && hit.text === text;
  }
  if (source.id !== source.chunk_id || source.version !== hash) return false;
  const offsets = codePointOffsets(hit.text);
  return end < offsets.length && hit.text.slice(offsets[start], offsets[end]) === text;
}

function indexSources(model, record, hashes) {
  const hits = uniqueBy(model.sources.map(s => s.hit), "id");
  const sources = uniqueBy(record.sources, "id");
  const bound = new Map();
  for (const entry of model.sources) {
    const {hit} = entry;
    if (!hit || hits.get(hit.id) !== hit) continue;
    const source = sources.get(hit.id);
    if (!sourceAgrees(hit, source, record, hashes[entry.index])) continue;
    if (source.origin === "selection" && !selectedOnce(source, record)) {
      // Legacy rows without a selection list retain local metadata only.
      if (!("selections" in record)) entry.info = source;
      continue;
    }
    entry.info = source;
    entry.key = JSON.stringify([model.sid, model.turn, "source", source.id]);
    bound.set(source.id, entry);
  }
  model.unbound = record.sources.filter(s => s && !bound.has(s.id));
  return bound;
}

function collectSpans(model, record, offsets) {
  const ids = uniqueBy(record.claims, "id");
  const spans = [];
  for (const claim of record.claims) {
    const {id, text, start, end} = claim ?? {};
    if (!nonempty(id) || ids.get(id) !== claim || !fieldMatches(claim, "turn_id", model.turn) ||
        !validRange(start, end, offsets.length-1) ||
        model.raw.slice(offsets[start], offsets[end]) !== text) {
      model.rejected.push({id, reason:"invalid-span"});
      continue;
    }
    const key = JSON.stringify([model.sid, model.turn, "claim", id]);
    spans.push({key, id, text, start, end, from:offsets[start], to:offsets[end],
      refs:array(claim.refs).map(ref => ref && {...ref, support:null}),
      unresolved:array(claim.unresolved), links:[]});
  }
  spans.sort((a,b) => a.start-b.start);
  let previousEnd = 0;
  for (const [i, span] of spans.entries()) {
    if (previousEnd > span.start || spans[i+1]?.start < span.end) {
      model.rejected.push({id:span.id, reason:"overlap"});
    } else {
      model.spans.push(span);
    }
    previousEnd = Math.max(previousEnd, span.end);
  }
}

function exactExcerpt(ref, source, claim) {
  if (!uniqueQuote(source.text, ref.quote) || !claim.text.includes(ref.quote)) return null;
  const offsets = codePointOffsets(source.text);
  return validRange(ref.start, ref.end, offsets.length-1) &&
    source.text.slice(offsets[ref.start],offsets[ref.end]) === ref.quote ? ref.quote : null;
}

function localTag(ref, span, entry, tags, input) {
  const {record, warning, proseRanges} = input;
  const matches = tags.filter(t => t.raw === ref.label && t.hit === entry.hit);
  const permitted = matches.filter(t => {
    const from = span.from + t.index;
    const to = from + t.raw.length;
    return proseRanges === undefined || array(proseRanges).some(range =>
      validRange(range?.from, range?.to, input.raw.length) && from >= range.from && to <= range.to);
  });
  if (permitted.length !== 1) return null;
  const tag = permitted[0];
  const pool = sourceMatches(record.sources, tag.id);
  if (pool.length !== 1 || pool[0] !== entry.info || span.unresolved.includes(tag.raw) ||
      array(warning?.cites).some(c => c === tag.tag || c?.startsWith?.(tag.tag + "（实际 p."))) return null;
  return tag;
}

function linkSpan(model, span, input, sources) {
  if (!span.refs.length || !/[\p{L}\p{N}]/u.test(span.text.replace(CITE_RE, ""))) return;
  const tags = resolveCitations(span.text, input.hits).items;
  const refs = uniqueBy(span.refs, "source_id");
  const labels = uniqueBy(span.refs, "label");
  for (const ref of span.refs) {
    const entry = sources.get(ref?.source_id);
    if (!entry || ref.ambiguous || refs.get(ref.source_id) !== ref || labels.get(ref.label) !== ref ||
        entry.info.cited !== true || entry.info.provided !== true ||
        !sameLocator(ref, entry.info, model.turn)) {
      model.rejected.push({id:span.id, reason:"invalid-reference"});
      continue;
    }
    const tag = localTag(ref, span, entry, tags, input);
    if (!tag) {
      model.rejected.push({id:span.id, reason:"unverified-label"});
      continue;
    }
    const link = {source:entry, claim:span, label:ref.label,
      quote:exactExcerpt(ref,entry.info,span), support:null};
    entry.links.push(link);
    span.links.push(link);
    if (input.proseRanges !== undefined) {
      const from = span.from + tag.index;
      model.inline.push({from, to:from + tag.raw.length, raw:tag.raw, link});
    }
  }
  if (span.links.length) model.claims.push(span);
}

function recordMatches(input) {
  const {record, sid, turnId, status, meta} = input;
  return (status === "ok" || status === "history") &&
    !meta?.interrupted && !meta?.stopped && meta?.hits_source !== "citations" &&
    nonempty(sid) && nonempty(turnId) && record?.version === 1 && turnId === record.turn_id &&
    fieldMatches(record, "session_id", sid) && record.parent_turn_id !== turnId &&
    (!meta?.evidence_v1 || (meta.evidence_v1.turn_id === turnId &&
      meta.evidence_v1.answer_version === record.answer_version)) &&
    Array.isArray(record.sources) && Array.isArray(record.claims);
}

// start/end index the server's stripped answer in code points. from/to index raw UTF-16.
export async function buildEvidenceModel(input) {
  const {raw, hits, record, sid, turnId} = input;
  const sources = array(hits).map((hit,index) => ({hit,index,info:null,links:[]}));
  const model = {sid, raw, sources, turn:null, parent:null, selections:null, unbound:[],
    spans:[], claims:[], inline:[], rejected:[]};
  if (!recordMatches(input) || typeof raw !== "string") {
    model.rejected.push({reason:"unverified-turn"});
    return model;
  }
  const whitespace = /[\p{White_Space}\u001c-\u001f]/u;
  let first = 0, last = raw.length;
  while (first < last && whitespace.test(raw[first])) first++;
  while (last > first && whitespace.test(raw[last-1])) last--;
  const body = raw.slice(first,last);
  const parent = record.parent_turn_id;
  let hashes;
  try {
    const texts = parent == null ? sources.map(({hit}) => hit?.text) : [];
    hashes = await Promise.all([digest(body), ...texts.map(t => nonempty(t) ? digest(t) : null)]);
  } catch {
    model.rejected.push({reason:"digest-unavailable"});
    return model;
  }
  if (!body || hashes[0] !== record.answer_version || record !== input.record ||
      parent !== record.parent_turn_id || hits !== input.hits ||
      turnId !== record.turn_id || sid !== input.sid || raw !== input.raw || !recordMatches(input)) {
    model.rejected.push({reason:"answer-mismatch"});
    return model;
  }
  model.turn = record.turn_id;
  model.version = record.answer_version;
  model.parent = record.parent_turn_id ?? null;
  model.selections = record.selections ?? null;
  const bound = indexSources(model, record, hashes.slice(1));
  collectSpans(model, record, codePointOffsets(body,first));
  for (const span of model.spans) linkSpan(model, span, input, bound);
  return model;
}
