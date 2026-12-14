const assert = require("node:assert/strict");
const {origin,primary,turns} = JSON.parse(require("node:fs").readFileSync(0,"utf8"));
exports.origin=origin;
exports.label="Replay";
exports.check=async ({size,navigate,until,js,click,press,text})=>{
  await size(1280,800);
  await navigate(origin+"/");
  await until("document.querySelectorAll('.book-node').length===2");
  await until("document.querySelector('#current-book-title').title==="+JSON.stringify(primary));
  await until("document.querySelector('#reader-body').textContent.includes('节录')");
  await click("#open-settings");
  await click("#model-tab");
  await until("document.querySelector('#model-status').dataset.kind==='error'");
  assert(await js("document.querySelector('#model-editor').hidden && document.querySelector('#model-save').hidden"));
  await click("#account-tab");
  await press("Escape");
  await click("#type-settings");
  assert(await js("document.querySelector('#reading-panel').open"));
  await press("Escape");
  for(const [i,turn] of turns.entries()) {
    if(i===1) {
      await click("#add-book");
      await click(".mention-item");
    }
    await click("#problem");
    await text(turn.question);
    await click("#go");
    const answer=JSON.stringify(turn.assistant_text.split("[")[0]);
    await until("document.querySelector('.answer')?.textContent.includes("+answer+") && !document.querySelector('#go').disabled");
    assert.equal(await js("document.querySelectorAll('.answer .cite').length"),turn.citations.length);
    for(const [j,cite] of turn.citations.entries()) {
      await click(".answer .cite[data-cite-page='"+cite.page+"']:nth-of-type("+(j+1)+")");
      await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(cite.quote));
      await click("#assistant [data-go=chat]");
    }
    console.log("Replay turn",i+1,"verified citations",turn.citations.length);
  }
};
