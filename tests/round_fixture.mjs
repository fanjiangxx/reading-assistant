import assert from "node:assert/strict";
import {mock} from "node:test";
import {setImmediate as flush, setTimeout as tick} from "node:timers/promises";

export async function bounded(task, label, limit=3000) {
  let timer;
  const timeout=new Promise((_,reject)=>{
    timer=setTimeout(()=>reject(Error("missing completion: "+label)),limit);
  });
  try { return await Promise.race([task,timeout]); }
  finally { clearTimeout(timer); }
}

export async function waitFor(ready, label, limit=3000) {
  const end=performance.now()+limit;
  while (!ready()) {
    if (performance.now()>=end) throw Error("missing completion: "+label);
    await tick(1);
  }
}

export async function waitForRun(run, limit) {
  await waitFor(()=>run.done===true,"run.done",limit);
  if (run.recovery) await bounded(run.recovery,"run.recovery",limit);
  await flush();
}

export async function withDigestHeld(text, work) {
  const entered=Promise.withResolvers(), gate=Promise.withResolvers();
  const subtle=globalThis.crypto.subtle, digest=subtle.digest.bind(subtle);
  let captured=false;
  const hook=mock.method(subtle,"digest",async (algorithm,bytes)=>{
    const hold=!captured && new TextDecoder().decode(bytes)===text;
    if (hold) captured=true;
    const result=await digest(algorithm,bytes);
    if (hold) {
      entered.resolve();
      await gate.promise;
    }
    return result;
  });
  try {
    await work({
      pending:()=>bounded(entered.promise,"answer digest"),
      release:async()=>{gate.resolve();await flush();}
    });
    assert(captured,"answer digest not requested");
  } finally {
    gate.resolve();
    hook.mock.restore();
  }
}

export function routeRequests(desk) {
  let stage="initial", remaining=[], issue;
  const pending=new Set();
  // The desk records the request synchronously just before taking its path callback.
  desk.requests.push=function(actual) {
    const size=Array.prototype.push.call(this,actual);
    const entry=remaining[0];
    if (!entry || actual.length!==entry.key.length || actual.some((v,i)=>v!==entry.key[i])) {
      issue??=Error(stage+" request "+actual.join("/")+" expected "+(entry?.key.join("/")??"none (unexpected or duplicate)"));
      desk.next(actual[0],()=>{throw issue;});
      return size;
    }
    remaining.shift();
    pending.add(entry);
    desk.next(actual[0],()=>{
      pending.delete(entry);
      return entry.respond();
    });
    return size;
  };
  function check() {
    if (issue) throw issue;
    const left=[...remaining,...pending];
    if (left.length) throw Error(stage+" unconsumed "+left.map(e=>e.key.join("/")).join(", "));
  }
  function expect(phase,...entries) {
    check();
    stage=phase;
    remaining=entries.map(([path,sid,doc,method,respond])=>({key:[path,sid,doc,method],respond}));
  }
  return {expect,check};
}
