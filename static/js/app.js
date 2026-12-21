import { bindCitationPreview } from "./markdown.js";
import { bindDesk } from "./desk.js";
import { bindAuth } from "./auth.js";
import { bindComposer, bindFollowups } from "./chat.js";
import { bindThreadScroll } from "./chat-render.js";
import { bindRunUnload } from "./chat-stream.js";
import { bindEvidenceSync } from "./evidence.js";
import { bindLibraryDeletion } from "./library.js";
import { bindNotebook } from "./notebook.js";
import { bindNoteSheet } from "./notes.js";
import { bindClips } from "./clips.js";
import { bindOriginalPage } from "./page-preview.js";
import { bindReaderScroll, bindSelectionActions } from "./reader.js";
import { bindScopePicker } from "./scope.js";
import { currentUserEl, state } from "./state.js";
import { bindImportDrawer, bindImportFiles } from "./upload.js";

import { bindPageLayout } from "./page-layout.js";
import { bindPassageHistory } from "./passage-history.js";

bindPageLayout();
bindPassageHistory();
bindDesk();
bindCitationPreview();
bindFollowups();
bindThreadScroll();
bindReaderScroll();
bindEvidenceSync();
bindSelectionActions();
bindLibraryDeletion();
bindClips();
bindOriginalPage();
bindNoteSheet();
bindNotebook();
bindImportDrawer();
bindImportFiles();
bindScopePicker();
bindComposer();
bindAuth();
bindRunUnload();

const accountReady = new MutationObserver(loadPractice);
accountReady.observe(currentUserEl, {childList:true});
window.addEventListener("online",loadPractice);
async function loadPractice() {
  if (!state.currentUser?.id || !navigator.onLine) return;
  const style = document.createElement("link");
  style.rel = "stylesheet";
  style.href = new URL("../css/practice.css",import.meta.url);
  const loaded = new Promise((resolve,reject)=>{
    style.onload = resolve;
    style.onerror = reject;
  });
  accountReady.disconnect();
  window.removeEventListener("online",loadPractice);
  document.head.append(style);
  try {
    const [practice] = await Promise.all([import(new URL("./practice.js",import.meta.url)),loaded]);
    practice.bindPractice();
  } catch {
    // 练习资源不可用时，保留阅读和问答。
  }
}
