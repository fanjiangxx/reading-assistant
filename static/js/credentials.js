export function bindCredentials(panel) {
  panel.innerHTML = `
    <p id="owner-hint"></p>
    <button type="button" class="btn secondary" id="edit-owner" aria-expanded="false"
      aria-controls="owner-form">修改登录信息</button>
    <form id="owner-form" method="post" hidden>
      <label>登录名<input name="username" autocomplete="username" required maxlength="64"></label>
      <label>当前密码<input name="current" type="password" autocomplete="current-password" required></label>
      <label>新密码<input name="next" type="password" autocomplete="new-password" required
        aria-describedby="owner-help"></label>
      <p id="owner-help">使用 15 至 128 个字符，可以是一句容易记住的长句。</p>
      <label>确认新密码<input name="repeat" type="password" autocomplete="new-password" required></label>
      <p>原有书籍、笔记和对话都会保留。保存后所有设备需要重新登录，临时模型连接会重置。请先保存草稿。</p>
      <p role="status" aria-live="polite" id="owner-status"></p>
      <div><button type="button" class="btn secondary" id="cancel-owner">取消</button>
        <button type="submit" class="btn" id="save-owner">保存并重新登录</button></div>
    </form>`;
  const get = id => panel.querySelector("#"+id);
  const form = get("owner-form"), edit = get("edit-owner"), save = get("save-owner");
  const field = name => form.elements.namedItem(name);
  const status = get("owner-status");
  let reader=null, saving=false;

  function reset() {
    form.reset();
    form.hidden=true;
    edit.hidden=false;
    edit.setAttribute("aria-expanded","false");
    status.textContent="";
  }
  edit.onclick=()=>{
    if (!reader || saving) return;
    form.hidden=false;
    edit.hidden=true;
    edit.setAttribute("aria-expanded","true");
    field("username").value=reader.username;
    field("username").focus();
  };
  get("cancel-owner").onclick=()=>{ reset(); edit.focus(); };
  form.onsubmit=async event=>{
    event.preventDefault();
    if (!reader || saving) return;
    const password=field("next").value;
    if (Array.from(password).length<15 || Array.from(password).length>128 || !password.trim()) {
      status.textContent="新密码请使用 15 至 128 个字符。";
      field("next").focus();
      return;
    }
    if (field("repeat").value!==password) {
      status.textContent="两次输入的新密码不一致。";
      field("repeat").focus();
      return;
    }
    const owner=reader;
    saving=save.disabled=edit.disabled=get("cancel-owner").disabled=true;
    status.textContent="正在保存…";
    try {
      const response=await fetch("/auth/credentials",{
        method:"PUT",headers:{"Content-Type":"application/json"},cache:"no-store",
        body:JSON.stringify({username:field("username").value.trim(),
          current_password:field("current").value,new_password:password})
      });
      if (response.status===204) {
        reset();
        try { sessionStorage.setItem("zhiye:relogin","1"); } catch {}
        location.reload();
        return;
      }
      const {detail}=await response.json();
      if (reader===owner) status.textContent=typeof detail==="string" ? detail : "没有保存，请检查登录信息。";
    } catch {
      if (reader===owner) status.textContent="保存结果未确认，请刷新后检查登录状态。";
    } finally {
      saving=save.disabled=edit.disabled=get("cancel-owner").disabled=false;
    }
  };
  return {
    open(user) {
      reset();
      reader=user?.local_owner ? user : null;
      panel.hidden=!reader;
      if (!reader) return;
      get("owner-hint").textContent=reader.personalized
        ? "这是你的个人书库。修改登录名不会改变书籍归属。"
        : "建议先设置个人登录名和密码，继续使用现在的书库。";
      edit.textContent=reader.personalized ? "修改登录信息" : "设置个人登录信息";
    },
    clear() { reader=null; reset(); panel.hidden=true; }
  };
}
