const {createHash}=require("node:crypto");
const digest=text=>createHash("sha256").update(text).digest("hex");
const length=text=>Array.from(text).length;
function source(hit,extra={}) {
  const raw=extra.retrieved_text ?? hit.text;
  return {...hit,chunk_id:hit.id,title:hit.doc_id.replace(/\.pdf$/,""),retrieved:true,provided:true,cited:true,
    boundary:"chunk",origin:"search",start:0,end:length(hit.text),clipped:false,
    version:digest(hit.text),chunk_version:digest(raw),...extra};
}

function selected(parent,quote,id=parent.id) {
  const index=parent.text.indexOf(quote);
  if (index<0) throw Error("unknown selection");
  const start=parent.start+length(parent.text.slice(0,index));
  return {...parent,origin:"selection",id,parent_source_id:parent.id,retrieved:false,
    text:quote,start,end:start+length(quote),clipped:quote!==parent.text};
}

function record(turn_id,raw,sources,parts,parent_turn_id) {
  let cursor=0;
  const claims=parts.map(([text,quotes],i)=>{
    const start=length(raw.slice(0,raw.indexOf(text,cursor)));
    cursor=raw.indexOf(text,cursor)+text.length;
    const refs=sources.flatMap((source,j)=>{
      const label="["+source.id+" p."+source.page+"]";
      if (!text.includes(label)) return [];
      const ref={source_id:source.id,label,support:null};
      const quote=quotes?.[j];
      if (quote) {
        const start=length(source.text.slice(0,source.text.indexOf(quote)));
        Object.assign(ref,{quote,start,end:start+length(quote)});
      }
      return [ref];
    });
    return {id:"c"+(i+1),start,end:start+length(text),text,refs,unresolved:[]};
  });
  const data={version:1,turn_id,answer_version:digest(raw.trim()),sources,claims};
  if (parent_turn_id) {
    data.parent_turn_id=parent_turn_id;
    data.selections=sources.map(s=>({source_id:s.parent_source_id,quote:s.text}));
  }
  return data;
}
const hits=sources=>sources.map(({id,doc_id,page,text})=>({id,doc_id,page,text}));
module.exports={source,selected,record,hits};
