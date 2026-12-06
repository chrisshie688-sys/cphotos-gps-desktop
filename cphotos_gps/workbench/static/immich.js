function initImmich(api){
  const $=s=>document.querySelector(s),fmt=n=>Number(n||0).toLocaleString('zh-TW');
  let initialized=false,busy=false,task=null,dirty=false;
  function feedback(message,bad=false){$('#im-feedback').textContent=message;$('#im-feedback').classList.toggle('immich-error',bad);}
  function step(name,state,caption){const el=document.querySelector(`.step[data-step="${name}"]`);el.dataset.state=state;$('#im-step-'+name).textContent=caption;}
  async function refresh(){
    if(task)return task;
    task=(async()=>{
      try{
        const data=await api('/api/immich/status'),c=data.counts,s=data.settings;
        const running=data.state==='running',pending=(c.pending||0)+(c.failed||0)+(c.writing||0),compared=Object.values(c).some(Boolean);
        const mapped=(s.mappings||[]).filter(m=>m.remote_path).length;
        $('#im-completed').textContent=fmt(data.completed);$('#im-synced').textContent=fmt(data.synced);
        $('#im-pending').textContent=fmt(pending);
        $('#im-bar').style.width=data.completed?`${Math.min(100,data.synced/data.completed*100)}%`:'0';
        $('#im-account').textContent=s.account?`已連線 · Immich ${s.account.version} · ${s.account.name}`:'尚未連線';$('#im-account').dataset.state=s.account?'ok':'';
        $('#im-settings-summary').textContent=s.url?`${s.url} · ${s.has_key?`金鑰已存於${PlatformText.current().credentialStore}`:'尚未儲存金鑰'} · ${mapped} 個來源已對應`:'尚未設定 Immich 伺服器';
        step('connect',s.account?'done':s.url?'current':'todo',s.account?s.url:s.url?'請測試連線':'尚未設定');
        step('map',mapped?'done':s.account?'current':'todo',mapped?`${mapped} 個來源已對應`:'尚未對應');
        step('compare',compared?'done':s.account&&mapped?'current':'todo',compared?`${fmt(pending)} 筆待同步`:'尚未比對');
        step('sync',running?'current':data.synced&&!pending?'done':compared?'current':'todo',running?`進行中 ${fmt(data.processed)}／${fmt(data.total)}`:data.synced?`已同步 ${fmt(data.synced)} 筆`:'尚未開始');
        // A finished run is not the same as "everything synced": say what was left out.
        const skipped=[[c.missing,'在 Immich 找不到'],[c.ambiguous,'對應到多張照片'],[c.conflict,'需要重新比對']].filter(([n])=>n).map(([n,t])=>`${fmt(n)} 筆${t}`);
        const summary=data.state==='complete'&&compared?[pending?`${fmt(pending)} 筆待同步`:`已同步 ${fmt(data.synced)} 筆`,...skipped].join('，'):'';
        $('#im-progress').textContent=summary||(data.message||(s.account?'按「重新比對」找出待同步的照片。':'請先完成連線設定。'))+(data.total?` · ${fmt(data.processed)}／${fmt(data.total)}`:'');
        $('#im-meter').hidden=!running;$('#im-meter').max=data.total||1;$('#im-meter').value=data.processed||0;
        const reasons=[['Immich 已是相同座標',c.same],['Immich 找不到相同路徑的照片',c.missing],['對應到多張照片，無法判斷',c.ambiguous],['需要重新比對',c.conflict],['提交後驗證失敗',c.failed],['本機來源不存在',data.source_missing]].filter(([,n])=>n);
        $('#im-reasons').innerHTML=reasons.map(([label,n])=>`<tr><td>${label}</td><td>${fmt(n)}</td></tr>`).join('');
        $('#im-result').textContent=compared?`本次已同步 ${fmt(c.synced)} 筆`:'';
        $('#im-preview').disabled=busy||running||!s.account||dirty;
        $('#im-preview').textContent=compared?'重新比對':'比對待同步照片';
        $('#im-sync').disabled=busy||running||dirty||!s.account||!pending;
        $('#im-sync').textContent=pending?`同步 ${fmt(pending)} 筆位置到 Immich`:'同步到 Immich';
        $('#im-stop').hidden=!running;
        for(const id of ['im-save','im-test','im-remove'])$('#'+id).disabled=busy||running;
        $('#im-test').disabled=busy||running||dirty||!s.has_key;
        $('#im-key-status').textContent=s.has_key?'金鑰已儲存。留白可保留目前金鑰。':`金鑰只存入這台電腦的${PlatformText.current().credentialStore}。`;
        $('#im-issues').hidden=!data.issues.length;
        $('#im-issue-list').replaceChildren(...data.issues.map(item=>{const li=document.createElement('li');li.textContent=`${item.note}：${item.remote_path}`;return li;}));
        const next=$('#next-immich-count');if(next)next.textContent=pending?`${fmt(pending)} 筆`:'';
        if(!initialized){
          $('#im-url').value=s.url;
          $('#im-mappings').replaceChildren(...data.roots.map(root=>{
            const label=document.createElement('label');label.className='immich-mapping';
            const text=document.createElement('span');text.textContent=root.path;
            const input=document.createElement('input');input.dataset.root=String(root.id);input.value=s.mappings.find(m=>m.root_id===root.id)?.remote_path||'';input.placeholder='例如 /mnt/photos';input.setAttribute('aria-label',`${root.label} 在 Immich 的資料夾路徑`);
            label.append(text,input);return label;
          }));
          $('#im-settings').open=!s.account;initialized=true;
        }
      }catch(e){feedback(e.message,true);$('#im-sync').disabled=true;$('#im-preview').disabled=true;}
    })().finally(()=>task=null);return task;
  }
  async function action(path,payload={}){
    busy=true;feedback('處理中…');await refresh();
    try{const data=await api(path,payload);feedback(path.endsWith('/test')?`已連線：${data.name} · Immich ${data.version}`:path.endsWith('/settings')?'設定已儲存。請按「測試連線」。':'操作已送出。');return data;}
    catch(e){feedback(e.message,true);return null;}
    finally{busy=false;await refresh();}
  }
  $('#im-form').oninput=()=>{dirty=true;$('#im-sync').disabled=true;$('#im-preview').disabled=true;$('#im-test').disabled=true;feedback('設定尚未儲存。');};
  $('#im-form').onsubmit=async e=>{
    e.preventDefault();const mappings=Array.from($('#im-mappings').querySelectorAll('input')).filter(el=>el.value.trim()).map(el=>({root_id:Number(el.dataset.root),remote_path:el.value}));
    const result=await action('/api/immich/settings',{url:$('#im-url').value,key:$('#im-key').value,mappings});
    if(result){dirty=false;$('#im-key').value='';await refresh();}
  };
  $('#im-test').onclick=()=>action('/api/immich/test');
  $('#im-remove').onclick=()=>action('/api/immich/remove-key');
  $('#im-preview').onclick=()=>action('/api/immich/preview');
  $('#im-sync').onclick=()=>action('/api/immich/sync');
  $('#im-stop').onclick=()=>action('/api/immich/stop');
  window.addEventListener('hashchange',()=>{if(location.hash==='#immich')refresh();});
  setInterval(()=>{if(location.hash==='#immich')refresh();},2000);
  refresh();
}
