function eventReader(target,signal) {
  let buffer="", type="", lines=[];
  function line(value) {
    if (value==="") {
      if (lines.length) target.dispatchEvent(new MessageEvent(type || "message",{data:lines.join("\n")}));
      type="";
      lines=[];
      return;
    }
    const i=value.indexOf(":");
    const field=i<0 ? value : value.slice(0,i);
    const data=i<0 ? "" : value.slice(i+1).replace(/^ /,"");
    if (field==="event") type=data;
    if (field==="data") lines.push(data);
  }
  return (chunk,finished)=>{
    buffer+=chunk;
    let start=0;
    for (let i=0;i<buffer.length && !signal.aborted;i++) {
      const c=buffer[i];
      if (c!=="\n" && c!=="\r") continue;
      if (c==="\r" && i+1===buffer.length && !finished) break;
      line(buffer.slice(start,i));
      if (c==="\r" && buffer[i+1]==="\n") i++;
      start=i+1;
    }
    buffer=buffer.slice(start);
  };
}

async function receive(url,target,signal,payload) {
  const headers={Accept:"text/event-stream"};
  const init={headers,cache:"no-store",signal};
  if (payload) {
    headers["Content-Type"]="application/json";
    init.method="POST";
    init.body=JSON.stringify(payload);
  }
  const response=await fetch(url,init);
  if (payload && !response.ok) {
    target.dispatchEvent(new MessageEvent("rejected",{data:response.status}));
    return;
  }
  if (response.status!==200 || !/^text\/event-stream(?:;|$)/i.test(response.headers.get("Content-Type"))) return;
  const reader=response.body.getReader();
  target.dispatchEvent(new Event("open"));
  const decode=new TextDecoder();
  const feed=eventReader(target,signal);
  try {
    while (!signal.aborted) {
      const {done,value}=await reader.read();
      feed(decode.decode(value,{stream:!done}),done);
      if (done) break;
    }
  } finally {
    reader.releaseLock();
  }
}

export function openStream(url,payload) {
  const controller=new AbortController();
  const events=new EventTarget();
  events.close=()=>controller.abort();
  function disconnected() {
    if (!controller.signal.aborted) events.dispatchEvent(new Event("error"));
  }
  receive(url,events,controller.signal,payload).then(disconnected,disconnected);
  return events;
}

export function stopOnUnload(url) {
  fetch(url,{method:"POST",keepalive:true}).catch(()=>{});
}
