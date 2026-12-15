export const form = document.querySelector("#ask-form");

export const input = document.querySelector("#problem");

export const thread = document.querySelector("#thread");

export const jumpBottomBtn = document.querySelector("#jump-bottom");

export const sourcesList = document.querySelector("#sources-list");

export const readerMeta = document.querySelector("#reader-meta");

export const readerBody = document.querySelector("#reader-body");

export const evidenceMeta = document.querySelector("#evidence-meta");

export const evidenceBody = document.querySelector("#evidence-body");

export const syncToMidBtn = document.querySelector("#sync-to-mid");

export const button = document.querySelector("#go");

export const bookFile = document.querySelector("#book-file");

export const bookList = document.querySelector("#book-list");

export const notesList = document.querySelector("#notes-list");

export const notesStatus = document.querySelector("#notes-status");

export const saveNoteBtn = document.querySelector("#save-note-btn");

export const noteSheet = document.querySelector("#note-sheet");

export const noteSheetBackdrop = document.querySelector("#note-sheet-backdrop");

export const noteSheetTitle = document.querySelector("#note-sheet-title");

export const noteSheetPath = document.querySelector("#note-sheet-path");

export const noteSheetBody = document.querySelector("#note-sheet-body");

export const closeNoteSheetBtn = document.querySelector("#close-note-sheet");

export const closeNoteSheetOk = document.querySelector("#close-note-sheet-ok");

export const copyNotePathBtn = document.querySelector("#copy-note-path");

export const currentBookTitle = document.querySelector("#current-book-title");

export const dropzone = document.querySelector("#dropzone");

export const importQueueEl = document.querySelector("#import-queue");

export const drawer = document.querySelector("#import-drawer");

export const backdrop = document.querySelector("#drawer-backdrop");

export const openImportBtns = [
  document.querySelector("#open-import"),
  document.querySelector("#open-import-top"),
];

export const closeImportBtn = document.querySelector("#close-import");

export const askFromSelectionBtn = document.querySelector("#ask-from-selection");

export const viewOriginalBtn = document.querySelector("#view-original");

export const pageSheet = document.querySelector("#page-sheet");

export const pageSheetBackdrop = document.querySelector("#page-sheet-backdrop");

export const pageSheetTitle = document.querySelector("#page-sheet-title");

export const pageSheetMeta = document.querySelector("#page-sheet-meta");

export const pageSheetImg = document.querySelector("#page-sheet-img");

export const pageStructureEl = document.querySelector("#page-structure");

export const pageStructureBtn = document.querySelector("#page-structure-btn");

export const pagePos = document.querySelector("#page-pos");

export const pagePrevBtn = document.querySelector("#page-prev");

export const pageNextBtn = document.querySelector("#page-next");

export const passageChip = document.querySelector("#passage-chip");

export const passagePreview = document.querySelector("#passage-preview");

export const clearPassageBtn = document.querySelector("#clear-passage");

export const deepAsk = document.querySelector("#deep-ask");

export const runs = new Map();

export const MAX_ACTIVE_RUNS = 3;

export const MAX_CACHED_RUNS = 20;

export const bookTextCache = new Map();

export const SESSION_MAP_KEY = "finrag_sessions_by_book";

export const SELECTED_KEY = "finrag_selected_book";

const storageIds=new WeakMap();

export async function storageDigest(parts) {
  try {
    if (!globalThis.crypto?.subtle) return "";
    const bytes=new TextEncoder().encode(JSON.stringify(parts));
    const id=new Uint8Array(await crypto.subtle.digest("SHA-256",bytes));
    return Array.from(id,c=>c.toString(16).padStart(2,"0")).join("");
  } catch { return ""; }
}

export async function prepareStorage(user) {
  if (!user?.username || storageIds.has(user)) return;
  const id=await storageDigest([user.id ?? null,user.username]);
  storageIds.set(user,id);
}

export async function noteReference(user,id) {
  const scope=storageIds.get(user);
  if (!scope) return id;
  const ref=await storageDigest([scope,id]);
  if (!ref) throw new Error("笔记标识暂不可用");
  return ref;
}

export function accountKey(name) {
  const id=storageIds.get(state.currentUser);
  if (!id) throw new Error("请先登录。");
  return name+":"+id;
}

export const CITE_RE = /\[([^\]\n]+?)\s+p\.\s*(\p{Decimal_Number}+)\]/gu;

export const DEFERRED_EXT = /\.(mobi|azw3?)$/i;

export const ALLOWED_EXT = /\.(pdf|txt|md|markdown|epub|docx|pptx)$/i;

export const LARGE_BOOK_CHARS = 80000;

export const BOOK_WINDOW_RADIUS = 14000;

export const confirmBackdrop = document.querySelector("#confirm-backdrop");

export const toastStack = document.querySelector("#toast-stack");

export const deletingBooks = new Set();

export const confirmMsg = document.querySelector("#confirm-msg");

export const confirmStatus = document.querySelector("#confirm-status");

export const confirmCancel = document.querySelector("#confirm-cancel");

export const confirmOk = document.querySelector("#confirm-ok");

export const closePageSheetBtn = document.querySelector("#close-page-sheet");

export const scopeChips = document.querySelector("#scope-chips");

export const authGate = document.querySelector("#auth-gate");

export const authForm = document.querySelector("#auth-form");

export const authUser = document.querySelector("#auth-user");

export const authPass = document.querySelector("#auth-pass");

export const authError = document.querySelector("#auth-error");

export const authSubmit = document.querySelector("#auth-submit");

export const logoutBtn = document.querySelector("#logout-btn");

export const currentUserEl = document.querySelector("#current-user");

export const state = {
  currentSessionId: "",
  sessionChoice: null,
  ownsChoice(choice) {
    return this.sessionChoice===choice && choice.user===this.currentUser &&
      choice.doc===this.selectedBook && choice.token===this.bookSwitchToken;
  },
  get sessionReady() {
    const choice=this.sessionChoice;
    return !choice || this.ownsChoice(choice) && choice.phase==="ready" && choice.sid===this.currentSessionId;
  },
  bookSwitching: false,
  bookSwitchToken: 0,
  stickToBottom: true,
  starting: false,
  lastHits: [],
  selectedBook: "",
  pendingPassage: "",
  liveSelection: "",
  bookLoadToken: 0,
  bookFullText: "",
  proof: null,
  evidenceToken: 0,
  evidenceDoc: "",
  evidenceText: "",
  bookPageTotal: 0,
  bookPageCurrent: 1,
  pageStructBlocks: [],
  bookIsLarge: false,
  midWindowCenter: 0,
  readerScrollTimer: null,
  lastLocate: null,
  lastAnswerText: "",
  lastQuestionText: "",
  openNotePath: "",
  queue: [],
  queueRunning: false,
  queueSeq: 0,
  confirmBusy: false,
  pendingDeleteName: "",
  scopeBooks: [],
  mentionPicker: null,
  mentionButtons: [],
  mentionIndex: 0,
  currentUser: null,
};

const drafts = new Map();
export function clearAccountState() {
  document.dispatchEvent?.(new Event("account-clearing"));
  for (const run of runs.values()) {
    run.done = true;
    run.es?.close();
    clearTimeout(run.tailTimer);
    if (run.raf) cancelAnimationFrame(run.raf);
  }
  runs.clear();
  drafts.clear();
  followDrafts.clear();
  document.dispatchEvent?.(new Event("proof-reset"));
  bookTextCache.clear();
  state.bookSwitchToken++;
  state.bookLoadToken++;
  state.currentUser = null;
  state.selectedBook = state.currentSessionId = "";
  state.sessionChoice=null;
  state.starting=false;
  state.lastQuestionText = state.lastAnswerText = "";
  state.bookFullText = state.pendingPassage = state.liveSelection = state.openNotePath = "";
  state.scopeBooks = [];
  state.queue = [];
  state.pageStructBlocks = [];
  input.value = bookFile.value = authPass.value = authUser.value = "";
  currentUserEl.textContent = "";
  for (const el of [thread,readerBody,bookList,notesList,passagePreview,sourcesList,scopeChips,
                    noteSheetBody,noteSheetPath,noteSheetTitle,importQueueEl,pageStructureEl]) {
    el.replaceChildren();
  }
  passageChip.classList.remove("on");
  scopeChips.hidden = true;
  clearEvidence();
}

function draftKey() {
  return JSON.stringify([state.selectedBook, state.sessionChoice?.draftId ?? state.currentSessionId]);
}

export function keepDraft() {
  if (!state.selectedBook) return;
  const text = input.value;
  const extra = [...state.scopeBooks];
  const passage = state.pendingPassage;
  if (text || extra.length || passage) drafts.set(draftKey(),{text,extra,passage});
  else drafts.delete(draftKey());
}

export function restoreDraft() {
  const draft = drafts.get(draftKey());
  input.value = draft?.text || "";
  state.scopeBooks = draft?.extra || [];
  drafts.delete(draftKey());
  document.dispatchEvent?.(new CustomEvent("draft-changed",{detail:draft?.passage || ""}));
}

export function clearEvidence() {
  state.proof=null;
  document.dispatchEvent?.(new Event("proof-clear"));
  state.evidenceToken++;
  state.lastLocate = null;
  state.evidenceText = state.evidenceDoc = "";
  state.lastHits = [];
  syncToMidBtn.disabled = true;
  evidenceMeta.textContent = "原文对照";
  evidenceBody.className = "book-stream empty";
  evidenceBody.textContent = "选择一条引证，在这里对照书中原文。";
}

export const turnProofs = new WeakMap();
const followDrafts = new Map();

function followKey(sid, turn) {
  return JSON.stringify([sid, turn]);
}

export function followDraft(proof) {
  const key=followKey(proof.sid,proof.turn);
  if (!followDrafts.has(key)) followDrafts.set(key,{text:"",selections:[],expanded:false});
  return followDrafts.get(key);
}

export function discardFollowDraft(sid,turn) {
  followDrafts.delete(followKey(sid,turn));
}

export function uniqueQuote(text, quote) {
  return typeof text==="string" && typeof quote==="string" && !!quote.trim() &&
    text.includes(quote) && text.indexOf(quote)===text.lastIndexOf(quote);
}

function sourceForHit(sources,hit) {
  const candidates=sources.filter(s=>s?.doc_id===hit.doc_id && String(s.page)===String(hit.page)
    && typeof s.id==="string" && s.id && typeof s.chunk_id==="string" && s.chunk_id);
  const exact=candidates.filter(s=>s.id===hit.id);
  const matches=exact.length?exact:candidates.filter(s=>s.chunk_id===hit.id);
  const source=matches[0];
  return matches.length===1 && sources.filter(s=>s?.id===source.id).length===1 ? source : null;
}

export function proofForAnswer(record,hits,report) {
  const valid=record?.version===1 && typeof record.turn_id==="string" && record.turn_id &&
    Array.isArray(record.sources) && Array.isArray(record.claims);
  const sources=hits.map((hit,index)=>({
    hit,index,info:valid?sourceForHit(record.sources,hit):null,links:[]
  }));
  const claims=[];
  const raw=report?.text || "";
  const body=raw.trimStart();
  const points=Array.from(body);
  for (const claim of valid?record.claims:[]) {
    if (!claim?.text || !Array.isArray(claim.refs)) continue;
    const range=Number.isInteger(claim.start) && Number.isInteger(claim.end) && claim.start>=0 &&
      claim.end<=points.length && points.slice(claim.start,claim.end).join("")===claim.text;
    const from=range ? raw.length-body.length+points.slice(0,claim.start).join("").length : -1;
    const node={text:String(claim.text).replace(CITE_RE,"").trim() || "相关原文",links:[]};
    for (const ref of claim.refs) {
      const entry=sources.find(item=>item.info && item.info.id===ref?.source_id);
      if (!entry || entry.info.cited===false) continue;
      const tags=report?.items.filter(item=>item.hit===entry.hit && !item.rejected &&
          (!ref.label || item.raw===ref.label) &&
          (!range || (item.index>=from && item.index<from+claim.text.length)));
      if (!tags?.length) continue;
      const quote=uniqueQuote(entry.info.text,ref.quote)?ref.quote:null;
      const link={source:entry,claim:node,quote,support:ref.support};
      if (range) for (const item of tags) item.link=link;
      entry.links.push(link);
      node.links.push(link);
    }
    if (node.links.length) claims.push(node);
  }
  return {sid:state.currentSessionId,turn:valid?record.turn_id:null,sources,claims,
    parent:valid?record.parent_turn_id:null,selections:valid?record.selections:null};
}
