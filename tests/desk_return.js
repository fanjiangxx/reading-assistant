function page(d,width,height) {
  const thread=d.get("thread");
  thread.clientHeight=height;
  thread.clientWidth=width;
  thread.scrollHeight=width===320?11311:10243;
  thread.scrollTop=thread.scrollHeight;
  return thread;
}
function geometry(d,el,columns,line=20) {
  const node={parentElement:el,get length(){return this.data.length;},get data(){return el.textContent;}};
  d.document.createTreeWalker=body=>{
    let used=false;
    return {currentNode:node,nextNode:()=>body===el&&!used&&(used=true)};
  };
  const grid={columns,line};
  grid.top=i=>Math.floor(i/grid.columns)*grid.line-el.scrollTop;
  d.document.createRange=()=>({
    setStart(_,i){this.i=i;},setEnd(){},
    getBoundingClientRect(){return {top:grid.top(this.i),height:grid.line};}
  });
  grid.point=()=>{
    const index=Math.ceil(el.scrollTop/grid.line)*grid.columns;
    return {index,anchor:el.textContent.slice(index,index+12),inset:grid.top(index),px:el.scrollTop};
  };
  return grid;
}
function turns(d,thread) {
  const grid={line:thread.scrollHeight/thread.children.length};
  const top=i=>i*grid.line-thread.scrollTop;
  const offset=i=>thread.children.slice(0,i).reduce((v,n)=>v+n.textContent.length,0);
  d.document.createTreeWalker=body=>{
    let i=0;
    return {nextNode(){
      if(body!==thread || i===body.children.length)return false;
      const item=body.children[i],data=item.textContent;
      this.currentNode={parentElement:item,length:data.length,data,row:i++};
      return true;
    }};
  };
  d.document.createRange=()=>({
    setStart(n){this.i=n.row;},setEnd(){},
    getBoundingClientRect(){return {top:top(this.i),height:grid.line};}
  });
  grid.point=()=>{
    const i=Math.ceil(thread.scrollTop/grid.line);
    return {row:i,index:offset(i),anchor:thread.children[i]?.textContent.slice(0,24),
      inset:top(i),px:thread.scrollTop};
  };
  grid.top=index=>top(thread.children.findIndex((_,i)=>offset(i)===index));
  return grid;
}
function hide(d) {
  const code=fs.readFileSync("static/js/desk.js","utf8");
  const fn=code.slice(code.indexOf("function buttonLabel("),code.indexOf("function navigate("));
  vm.runInContext(`(()=>{
    const $=s=>document.querySelector(s),all=()=>[],root=$("#root"),readerBody=$("#reader-body");
    const view="library",tab="reader",prefs={},maximized=false,comparison=null,panes={left:{},right:{}};
    const columns=()=>({}),width=()=>320,panel=()=>"library",syncReading=()=>{},syncShelf=()=>{};
    ${fn}
    paint();
  })()`,d.context);
}
if(!sample){
  for(const width of [320,1480]){
    for(const key of ["Enter"," "])for(const i of [0,1,2]){
      await scenario("focus",width+"-"+key+"-"+i,async(d,row)=>{
        const chips=d.get("scope-chips"),input=d.get("problem");
        d.context.innerWidth=width;
        d.state.scopeBooks=[b,"丙.pdf","丁.pdf"];
        const expected=d.state.scopeBooks.filter((_,j)=>j!==i);
        input.value="正在输入🧭é\n草稿";input.selectionStart=1;input.selectionEnd=5;
        input.selectionDirection="backward";
        const draft=input.value;
        const native=[];
        for(const kind of ["input","beforeinput","paste","compositionstart","compositionend"])
          input.addEventListener(kind,()=>native.push(kind));
        d.scope.renderScopeChips();
        const remove=chips.querySelectorAll("button")[i];
        remove.focus();
        for(const type of ["keydown","keyup"]){
          remove.dispatchEvent(Object.assign(new Event(type),{key}));
          if((type==="keydown")===(key==="Enter"))remove.click();
        }
        row.target=d.document.activeElement?.tag;
        equal(d.snap().scope,expected);
        equal([input.value,input.selectionStart,input.selectionEnd,input.selectionDirection],
          [draft,1,5,"backward"]);
        equal(native,[]);equal(d.calls,[]);
        assert.equal(d.snap().sid,a);assert.equal(row.target,"problem");
        assert.equal(input.options?.preventScroll,true);
      });
    }
    await scenario("focus",width+"-ime-first",async d=>{
      const input=d.get("problem"), form=d.get("ask-form");
      let asks=0;form.addEventListener("submit",()=>asks++);
      input.value="首稿🧭é";input.selectionStart=input.selectionEnd=input.value.length;
      d.scope.renderScopeChips();d.get("scope-chips").querySelector("button").click();
      input.dispatchEvent(new Event("compositionstart"));
      input.dispatchEvent(Object.assign(new Event("keydown"),{key:"Enter",isComposing:true}));
      input.dispatchEvent(new Event("compositionend"));
      for(const type of ["insertFromPaste","historyUndo","historyRedo"]){
        const event=Object.assign(new Event("beforeinput",{cancelable:true}),{inputType:type});
        input.dispatchEvent(event);assert(!event.defaultPrevented);
        input.value=type==="historyUndo"?"首稿🧭é":"首稿🧭é\n续";
        input.dispatchEvent(Object.assign(new Event("input"),{inputType:type}));
      }
      assert.equal(asks,0);equal(d.calls,[]);assert.equal(input.value,"首稿🧭é\n续");
      assert.equal(d.document.activeElement===input,true);
    });
    await scenario("focus",width+"-retrieve-first",async d=>{
      d.menus.push([]);await go(d,b);
      const input=d.get("problem");
      assert(!d.state.currentSessionId);
      input.value="未发首稿";d.state.scopeBooks=[a];d.scope.renderScopeChips();
      await go(d,a);await go(d,b);
      const take=d.get("scope-row").children.find(c=>c.id==="recover-first-draft");
      assert(take);take.click();assert.equal(input.value,"未发首稿");
      const before=d.calls.length;
      d.get("scope-chips").querySelector("button").click();
      assert.equal(d.calls.length,before);
      assert.equal(input.value,"未发首稿");assert(d.document.activeElement===input);
      equal(d.snap().scope,[]);
    });
    for(const change of ["move","book","account"])await scenario("focus",width+"-"+change,async d=>{
      d.scope.renderScopeChips();
      const remove=d.get("scope-chips").querySelector("button");
      remove.focus();
      if(change==="account")d.clearAccountState();
      if(change==="book")await go(d,b);
      if(change!=="move"){d.state.scopeBooks=[b];d.scope.renderScopeChips();}
      const to=d.get("elsewhere");to.focus();
      remove.dispatchEvent(new Event("click"));
      assert(d.document.activeElement===to);
      equal(d.snap().scope,change==="move"?[]:[b]);
    });
    for(const timing of ["now","settled","hide","resize","end","other-user","different"]) {
      await scenario("reading",width+"-"+timing,async(d,row)=>{
        const body=d.get("reader-body");
        const text=Array.from({length:300},(_,i)=>String(i).padStart(3,"0")+"河").join("");
        body.clientWidth=width;body.clientHeight=120;body.scrollHeight=2400;
        const g=geometry(d,body,10);
        d.texts.push(content(a,text));await d.reader.loadBook(a);
        body.scrollTop=timing==="end"?2280:241;
        if(!["now","hide"].includes(timing))body.dispatchEvent(new Event("scroll"));
        row.before=g.point();
        if(timing==="hide"){
          hide(d);body.clientHeight=0;body.dispatchEvent(new Event("scroll"));
          body.clientHeight=120;
          for(const [el,fn] of d.watchers)if(el===body)fn();
          assert.equal(body.scrollTop,241);
        }
        await go(d,b);
        body.scrollTop=81;body.dispatchEvent(new Event("scroll"));
        if(timing==="other-user"){
          d.clearAccountState();d.state.currentUser={username:"乙"};
        }
        if(timing==="resize"){g.columns=16;body.scrollHeight=1500;}
        await go(d,a,timing==="different"?"另"+text.slice(1):text);
        row.after=g.point();
        const expected=["different","other-user"].includes(timing)?0:row.before.px;
        if(timing==="resize")assert.equal(g.top(row.before.index),row.before.inset);
        else assert.equal(body.scrollTop,expected);
        assert.equal(d.snap().selected,a);
      });
    }
    await scenario("reading",width+"-late-text",async d=>{
      const hold=defer();d.texts.push(hold.wait);
      const old=d.reader.loadBook(a);await go(d,b,"本页");
      const el=d.get("reader-body");el.scrollTop=130;el.dispatchEvent(new Event("scroll"));
      hold.resolve(content(a,"旧页"));await old;
      assert.equal(d.snap().text,"本页");assert.equal(el.scrollTop,130);
    });
    await scenario("reading",width+"-clamp",async d=>{
      const el=d.get("reader-body"),g=geometry(d,el,10);
      const text="春夏秋冬".repeat(200);
      d.texts.push(content(a,text));await d.reader.loadBook(a);
      el.scrollTop=691;el.dispatchEvent(new Event("scroll"));
      const before=g.point();
      el.scrollHeight=500;el.scrollTop=400;el.dispatchEvent(new Event("scroll"));
      el.scrollHeight=1100;
      for(const [node,fn] of d.watchers)if(node===el)fn();
      assert.equal(g.top(before.index),before.inset);
    });
    await scenario("history",width+"-account-clear",async d=>{
      const thread=page(d,width,487);turns(d,thread);
      thread.scrollTop=9256;await go(d,b);
      d.clearAccountState();d.state.currentUser={username:"另一读者"};
      await go(d,a);assert.equal(thread.scrollTop,thread.scrollHeight-thread.clientHeight);
      assert(!d.snap().draft&&!d.snap().scope.length);
    });
    for(const mode of ["now","settled","resize","changed","bottom","late","hidden"]){
      await scenario("history",width+"-"+mode,async(d,row)=>{
        const thread=page(d,width,width===320?298:487);
        const g=turns(d,thread);
        if(mode!=="bottom")thread.scrollTop=9256;
        if(mode!=="now")thread.dispatchEvent(new Event("scroll"));
        row.before=g.point();
        if(mode==="hidden"){hide(d);thread.clientHeight=0;}
        await go(d,b);
        const held=defer();
        if(mode==="late"){
          d.history.push(held.wait);d.texts.push(content("第三册","晚回"));
          d.library.setSelectedBook("第三册");await idle();
        }
        if(mode==="changed")d.history.push(messages(a).slice(-4));
        if(mode==="resize"){thread.scrollHeight=9540;g.line=thread.scrollHeight/80;}
        const height=width===320?298:487;
        if(mode==="hidden")thread.clientHeight=0;
        await go(d,a);
        if(mode==="hidden"){
          thread.clientHeight=height;
          for(const [el,fn] of d.watchers)if(el===thread)fn();
        }
        if(mode==="late"){held.resolve(messages("第三册"));await idle();}
        row.after=g.point();
        assert.equal(d.snap().selected,a);
        assert.equal(d.snap().draft,"待发问题");
        equal(d.snap().scope,[b]);
        if(["changed","bottom"].includes(mode)){
          assert.equal(thread.scrollTop,thread.scrollHeight-thread.clientHeight);
        }else{
          assert.equal(g.top(row.before.index),row.before.inset);
          assert.equal(row.before.anchor,row.after.anchor);
          if(mode!=="resize")assert.equal(row.before.px,row.after.px);
        }
      });
    }
  }
}
console.log(JSON.stringify(results));
