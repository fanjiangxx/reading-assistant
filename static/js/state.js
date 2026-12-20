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

export const bookTextCache = new class extends Map {
  tables=new Map();
  set(doc,text,tables) {
    if (tables || this.get(doc)!==text) this.tables.set(doc,tables || []);
    return super.set(doc,text);
  }
  delete(doc) {
    this.tables.delete(doc);
    return super.delete(doc);
  }
  clear() {
    this.tables.clear();
    super.clear();
  }
}();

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
  // The dedicated library originally keyed reading positions by its bootstrap name.
  const id=await storageDigest([user.id ?? null,user.local_owner ? "demo" : user.username]);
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
  sessionOps: new Map(),
  uncertainCreates: new Set(),
  temporaryHistory: false,
  sessionKey(doc,sid) {
    return JSON.stringify([doc,sid]);
  },
  sessionOp(doc,sid) {
    return this.sessionOps.get(this.sessionKey(doc,sid));
  },
  ownsChoice(choice) {
    return this.sessionChoice===choice && choice.user===this.currentUser &&
      choice.doc===this.selectedBook && choice.token===this.bookSwitchToken;
  },
  get sessionReady() {
    const choice=this.sessionChoice;
    if (this.sessionOp(this.selectedBook,this.currentSessionId)) return false;
    return !choice || this.ownsChoice(choice) && choice.phase==="ready" && choice.sid===this.currentSessionId;
  },
  bookSwitching: false,
  bookSwitchToken: 0,
  stickToBottom: true,
  starting: false,
  lastHits: [],
  selectedBook: "",
  pendingPassage: "",
  passageRef: null,
  reading: null,
  editions: new Map(),
  observeCatalog(entries,atLoad) {
    for (const [doc,edition] of this.editions) {
      const listed=entries.get(doc);
      if (edition.load>atLoad && listed && listed===edition.replaced) continue;
      if (listed!==edition.version) this.editions.delete(doc);
    }
    for (const [doc,version] of entries) {
      if (!this.editions.has(doc)) this.editions.set(doc,{doc,version});
    }
    const source=this.reading;
    const edition=this.editions.get(source?.doc);
    if (source?.version && !source.edition && source.version===edition?.version) {
      this.reading={...source,edition};
    }
    this.refreshPassage();
  },
  bindReading(source) {
    const {doc,version,load}=source;
    const known=this.editions.get(doc);
    if (known?.rejectedAt>=load && (known.invalid==="denied" || known.version===version)) return;
    if (!version || known && known.version!==version && known.rejectedAt==null) {
      if (known && !known.invalid) known.invalid="unverified";
      return;
    }
    // A rejection retires the binding, never the version required for a library write.
    if (!known || known.invalid) {
      this.editions.set(doc,{doc,version,load,replaced:known?.version});
    }
    source.edition=this.editions.get(doc);
  },
  openReading(doc,version) {
    const verified=typeof version==="string" && /^[a-f0-9]{64}$/.test(version);
    this.reading={user:this.currentUser,doc,version:verified?version:null,edition:null,load:this.bookLoadToken};
    this.bindReading(this.reading);
    this.refreshPassage();
  },
  rejectReading(origin,status) {
    const source=this.reading;
    if (!origin?.edition || origin.user!==this.currentUser || this.editions.get(origin.doc)!==origin.edition) return;
    origin.edition.invalid=status===403 ? "denied" : "stale";
    origin.edition.rejectedAt=this.bookLoadToken;
    if (source?.doc===origin.doc && source.user===this.currentUser && source.load===this.bookLoadToken &&
        source.version && source.version!==origin.version && !source.edition) this.bindReading(source);
    this.refreshPassage();
  },
  withdrawPassages(missing) {
    if (this.selectedBook && missing(this.selectedBook)) {
      this.editions.delete(this.selectedBook);
      if (this.passageRef || this.pendingPassage) this.passageRef=withdrawn;
      this.pendingPassage=this.liveSelection="";
      this.reading=null;
      this.refreshPassage();
    }
    for (const draft of drafts.values()) if (missing(draft.book)) redactPassage(draft);
    for (const run of runs.values()) if (run.draft && missing(run.docId)) redactPassage(run.draft);
  },
  passageReady() {
    const ref=this.passageRef;
    if (!ref) return true;
    if (ref===withdrawn || ref.origin?.doc!==this.selectedBook) return false;
    const source=this.reading;
    return source?.edition && !source.edition.invalid && source.edition===ref.origin.edition &&
      source.version===ref.origin.version && source.version===source.edition.version &&
      this.editions.get(this.selectedBook)===source.edition &&
      this.currentUser && source.user===this.currentUser && ref.origin.user===this.currentUser &&
      source.doc===this.selectedBook && source.load===this.bookLoadToken &&
      this.bookFullText.includes(ref.quote);
  },
  syncMode() {
    const passage=!!(this.pendingPassage || this.passageRef);
    deepAsk.disabled=button.disabled || passage;
    deepAsk.setAttribute?.("aria-pressed",String(this.deepMode && !passage));
    deepAsk.title=passage ? "选段提问使用普通问答" : "多次查阅所选资料，交叉核对答案";
  },
  refreshPassage() {
    const ref=this.passageRef;
    const ok=this.passageReady();
    if (ref) {
      const local=ref!==withdrawn && this.reading && !this.reading.version && !ref.origin?.version &&
        this.bookFullText.includes(ref.quote);
      this.pendingPassage=ok || local ? ref.quote : "";
    }
    passagePreview.textContent=ok ? this.pendingPassage : "";
    const heading=passageChip.querySelector?.("strong");
    if (heading) heading.textContent=ok ? "选中段落" : "选文待核，请重选或清除";
    passageChip.classList.toggle("on",!!(ref || this.pendingPassage));
    this.syncMode();
  },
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
  bookOffsets: new Map(),
  deepMode: false,
  get thinking() {
    try { return localStorage.getItem(accountKey("zhiye.thinking")) !== "off"; }
    catch { return true; }
  },
  setThinking(enabled) {
    try {
      localStorage.setItem(accountKey("zhiye.thinking"),enabled ? "on" : "off");
      return this.thinking===enabled;
    } catch { return false; }
  },
  mentionPicker: null,
  mentionButtons: [],
  mentionIndex: 0,
  currentUser: null,
};

const drafts = new Map();
const withdrawn = Object.freeze({withdrawn:true});

function redactPassage(draft) {
  if (draft.passage || draft.passageRef) draft.passageRef=withdrawn;
  draft.passage="";
}

let recoveryButton;

function hideRecovery() {
  if (!recoveryButton) return;
  recoveryButton.hidden=true;
  recoveryButton.onclick=null;
  recoveryButton.remove();
  recoveryButton=null;
}

export function clearAccountState() {
  document.dispatchEvent?.(new Event("account-clearing"));
  for (const run of runs.values()) {
    run.done = true;
    run.es?.close();
    clearTimeout(run.tailTimer);
    if (run.raf) cancelAnimationFrame(run.raf);
  }
  runs.clear();
  hideRecovery();
  drafts.clear();
  state.editions.clear();
  state.passageRef=state.reading=null;
  state.sessionOps.clear();
  state.uncertainCreates.clear();
  state.temporaryHistory=false;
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
  state.bookOffsets = new Map();
  state.deepMode = false;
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

function draftKey(sid=state.sessionChoice?.draftId ?? state.currentSessionId) {
  return state.sessionKey(state.selectedBook,sid);
}

function restorePassage(draft) {
  state.passageRef=draft?.passageRef || null;
  state.pendingPassage=draft?.passage || "";
  state.refreshPassage();
  document.dispatchEvent?.(new CustomEvent("draft-changed",{detail:state.pendingPassage}));
}

export function returnQuestion(run,rejection=null) {
  if (!run.draft || run.parent || runs.get(run.sid)!==run) return;
  if (rejection) {
    state.rejectReading(run.draft.passageRef?.origin,rejection);
    redactPassage(run.draft);
  }
  const key=state.sessionKey(run.docId,run.sid);
  const active=key===draftKey();
  if (active && state.following) return;
  const current=active ? {text:input.value,extra:state.scopeBooks,passageRef:state.passageRef,
    passage:state.pendingPassage} : drafts.get(key);
  const ref=current?.passageRef;
  const suggested=rejection && ref?.suggestion && ref.suggestion===current.text &&
    !current.extra.length && ref.origin?.user===state.currentUser && ref.origin.doc===run.docId;
  if (!suggested && (current?.text || current?.extra.length || current?.passage || ref)) return;
  const restored={...run.draft,book:run.docId,user:state.currentUser,deepMode:current?.deepMode ?? run.draft.deepMode};
  if (suggested) {
    delete ref.suggestion;
    restored.passageRef=ref;
    restored.passage=current.passage;
  }
  if (!active) drafts.set(key,restored);
  else {
    input.value=restored.text;
    state.scopeBooks=restored.extra;
    state.bookOffsets=restored.bookOffsets || new Map();
    restorePassage(restored);
  }
}

export function keepDraft() {
  hideRecovery();
  if (!state.selectedBook) return;
  document.dispatchEvent?.(new Event("proof-closed"));
  const text = input.value;
  const extra = [...state.scopeBooks];
  const {pendingPassage:passage,passageRef}=state;
  if (text || extra.length || passage || passageRef || state.deepMode) {
    drafts.set(draftKey(),{text,extra,passage,passageRef,bookOffsets:new Map(state.bookOffsets),deepMode:state.deepMode,book:state.selectedBook,user:state.currentUser});
  }
  else if (draftKey()!==draftKey("")) drafts.delete(draftKey());
}

export function reconcileDraftBooks(available) {
  state.withdrawPassages(doc=>!available.has(doc));
  for (const draft of drafts.values()) {
    draft.extra=draft.extra.filter(name=>available.has(name));
  }
  for (const {draft} of runs.values()) {
    if (draft?.extra) draft.extra=draft.extra.filter(name=>available.has(name));
  }
}

function loadDraft(key) {
  const saved=drafts.get(key);
  const draft=saved?.user && saved.user!==state.currentUser ? null : saved;
  drafts.delete(key);
  input.value=draft?.text || "";
  state.scopeBooks=draft?.extra || [];
  state.bookOffsets=draft?.bookOffsets || new Map();
  state.deepMode=!!draft?.deepMode;
  restorePassage(draft);
}

export function restoreDraft() {
  loadDraft(draftKey());
}

export function offerFirstDraft(choice,onBusy) {
  hideRecovery();
  const key=draftKey("");
  const saved=drafts.get(key);
  if (!choice.sid || !saved || saved.user!==choice.user || !(saved.text || saved.extra.length || saved.passageRef || saved.passage)) return;
  const take=document.createElement("button");
  take.type="button";
  take.id="recover-first-draft";
  take.textContent="取回首稿";
  take.title="取回这本书未发出的首问和选段";
  take.onclick=()=>{
    if (take!==recoveryButton || !state.ownsChoice(choice) || drafts.get(key)!==saved) return;
    if (!state.sessionReady || state.starting || state.bookSwitching || state.following ||
        input.value || state.scopeBooks.length || state.pendingPassage || state.passageRef) return onBusy();
    hideRecovery();
    loadDraft(key);
    input.focus();
  };
  recoveryButton=take;
  document.querySelector(".scope-row").append(take);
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
  evidenceBody.textContent = "选择来源";
}

export const turnProofs = new WeakMap();
const followDrafts = new Map();

function followKey(sid, turn) {
  return JSON.stringify([sid, turn]);
}

export function followDraft(proof) {
  const key=followKey(proof.sid,proof.turn);
  if (followDrafts.get(key)?.version!==proof.version || !followDrafts.has(key)) {
    followDrafts.set(key,{version:proof.version,text:"",selections:[],expanded:false});
  }
  return followDrafts.get(key);
}

export function discardFollowDraft(sid,turn) {
  followDrafts.delete(followKey(sid,turn));
}

export function uniqueQuote(text, quote) {
  return typeof text==="string" && typeof quote==="string" && !!quote.trim() &&
    text.includes(quote) && text.indexOf(quote)===text.lastIndexOf(quote);
}

// The protocol counts Unicode code points, including each separator character.
export function sourceWindow(info) {
  const {text,window_breaks:breaks}=info;
  if (breaks===undefined) return {points:[],legacy:info.boundary==="page_window"};
  const chars=Array.from(text);
  if (!Array.isArray(breaks) || breaks.some((p,i)=>!Number.isSafeInteger(p) ||
      p<0 || p>=chars.length || chars[p]!=="\n" || (i>0 && p<=breaks[i-1]))) return null;
  return {points:breaks,legacy:false};
}

export function windowPieces(info) {
  const window=sourceWindow(info);
  if (!window || window.legacy) return [];
  const chars=Array.from(info.text), pieces=[];
  let start=0;
  for (const end of [...window.points,chars.length]) {
    if (end>start) pieces.push(chars.slice(start,end).join(""));
    start=end+1;
  }
  return pieces.every(quote=>uniqueQuote(info.text,quote)) ? pieces : [];
}

export function withinWindow(info,start,end) {
  const window=sourceWindow(info);
  return !!window && start<end && !(window.legacy && start===0 && end===Array.from(info.text).length)
    && !window.points.some(point=>start<=point && point<end);
}

export function eligibleQuote(info,quote) {
  if (!uniqueQuote(info.text,quote)) return false;
  const start=Array.from(info.text.slice(0,info.text.indexOf(quote))).length;
  return withinWindow(info,start,start+Array.from(quote).length);
}
