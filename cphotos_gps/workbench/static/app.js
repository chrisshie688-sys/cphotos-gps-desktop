'use strict';
const $=s=>document.querySelector(s), esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt=n=>Number.isFinite(Number(n))&&n!==null&&n!==undefined?Number(n).toLocaleString('zh-TW'):'—';
const state={token:null,page:'library',folder:null,items:[],selected:new Set(),active:null,pivot:null,destination:null,provider:'free',providerReady:false,usage:null,epoch:-1,plan:null,connected:false,submitting:false,load:0,preview:0,hideNonGps:true,hideDone:true,dense:false,saving:{},filter:'all',folderLoading:false,folderError:'',roots:[],scanning:false,thumbnailRevision:0,expanded:new Set(),saveTotal:0,quicklook:false};
const locationCache=new Map(), namesPending=new Set(), nameQueue=[];
let folderCatalog=[], usageLoad=0;
let refreshTask=null, folderTask=null;
let namesBusy=0, map=null, renderFrame=0, previewTimer, searchTime=0, searchVersion=0, selectionDrag=null, galleryMarkup='', dragEndedAt=0;
const searchCache=new Map();
const pinIcon='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21s-7-6-7-11a7 7 0 0 1 14 0c0 5-7 11-7 11z"/><circle cx="12" cy="10" r="2.5"/></svg>';
const folderIcon='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
function error(message){$('#error').textContent=message||'';$('#error').hidden=!message;}
async function api(path,payload){
  const response=await fetch(path,{method:payload?'POST':'GET',headers:payload?{'Content-Type':'application/json','X-CPhotos-Token':state.token}:{},body:payload?JSON.stringify(payload):undefined});
  const data=await response.json();if(!response.ok)throw Error(data.error||'無法完成操作');return data;
}
function position(item){
  if(!item)return null;
  if(item.save_state==='pending')return {latitude:item.desired_latitude,longitude:item.desired_longitude,label:item.label};
  if(!item.has_gps)return null;
  const current={latitude:item.latitude,longitude:item.longitude};
  if(item.save_state==='complete'&&Math.abs(item.latitude-item.desired_latitude)<1e-6&&Math.abs(item.longitude-item.desired_longitude)<1e-6)current.label=item.label;
  return current;
}
function key(pos){return `${Number(pos.latitude).toFixed(4)},${Number(pos.longitude).toFixed(4)}`;}
function placeName(pos){
  if(!pos)return '缺位置';if(pos.label)return pos.label;
  const id=key(pos);if(locationCache.has(id))return locationCache.get(id);
  if(!namesPending.has(id)){namesPending.add(id);nameQueue.push([id,pos]);pumpNames();}
  return '已有位置';
}
async function pumpNames(){
  if(namesBusy>=2||!nameQueue.length)return;
  const [id,pos]=nameQueue.shift();namesBusy++;
  try{const value=await api(`/api/location?lat=${pos.latitude}&lon=${pos.longitude}`);locationCache.set(id,value.label||'已有位置');}
  catch{locationCache.set(id,'已有位置');}
  finally{namesBusy--;namesPending.delete(id);document.querySelectorAll('[data-location]').forEach(el=>{if(el.dataset.location===id)el.textContent=locationCache.get(id);});pumpNames();}
}
function inventorySummary(info){
  const b=info.gps_breakdown||{};
  $('#indexed').textContent=fmt(info.totals?.indexed);
  for(const [id,k] of [['located','located'],['jpeg-missing','jpeg_missing'],['screenshot-missing','screenshots'],['not-needed','not_needed'],['other-missing','other_missing']])$('#'+id).textContent=fmt(b[k]);
  const ignored=(b.screenshots||0)+(b.not_needed||0)+(b.other_missing||0),total=(b.located||0)+(b.jpeg_missing||0)+ignored;
  $('#ignored-total').textContent=fmt(ignored);
  const pct=n=>total?`${n/total*100}%`:'0';
  $('#cov-located').style.width=pct(b.located||0);$('#cov-missing').style.width=pct(b.jpeg_missing||0);$('#cov-ignored').style.width=pct(ignored);
  const rows=info.roots.map(r=>{const c=r.gps_breakdown||{};return `<tr><th scope="row">${esc(r.label)}</th>${['located','jpeg_missing','screenshots','not_needed','other_missing'].map(k=>`<td>${fmt(c[k])}</td>`).join('')}</tr>`;}).join('');
  if($('#gps-source-breakdown').innerHTML!==rows)$('#gps-source-breakdown').innerHTML=rows;
  $('#gps-other-breakdown').textContent='其他無位置：'+[['疑似下載圖','downloads'],['來源未確認','unconfirmed'],['影片','videos'],['RAW','raw'],['其他圖片','other_images'],['附屬及其他檔案','other_files']].map(([label,k])=>`${label} ${fmt(b[k])}`).join(' · ');
  $('#next-manual-count').textContent=b.jpeg_missing?`${fmt(b.jpeg_missing)} 張`:'';
  $('#next-manual').textContent=b.jpeg_missing?'選照片，指定地點':'沒有缺位置的照片';
  $('#next-sync-count').textContent=state.plan?`${fmt(state.plan.matched)} 張`:'';
  $('#next-sync').textContent=state.plan?`${fmt(state.plan.total)} 張缺位置，可補 ${fmt(state.plan.matched)} 張`:'借用時間相近照片的位置';
}
function refresh(){
  // A large inventory can take longer than the polling interval. Share the
  // pending refresh so older responses cannot replace newer folder state.
  if(refreshTask)return refreshTask;
  refreshTask=refreshState().finally(()=>{refreshTask=null;});return refreshTask;
}
async function refreshState(){
  try{
    const info=await api('/api/status');state.connected=true;
    if(updateSourceHealth(info))renderFolders();
    $('#connection').textContent=info.roots.some(r=>r.availability!=='online')?'部分來源離線':'已連線';
    inventorySummary(info);
    renderSources(info.roots);renderAlerts(info.roots,info.saving||{});
    scanProgress(info.scan,info.roots);
    renderSaving(info.saving||{});
    if(state.epoch!==info.epoch){
      state.thumbnailRevision++;
      // Load the open album immediately, without waiting for the whole catalog.
      try{await Promise.all([loadFolders(),loadFolder()]);state.epoch=info.epoch;if(state.page==='sync'||state.page==='library')preview();}
      catch(e){error(e.message);}
    }
    controls();
  }catch(e){state.connected=false;$('#connection').textContent='未連線';$('#save-bar').textContent='重新開啟 App 後會接續寫入';controls();}
}
function renderSources(roots){
  const markup=(roots||[]).map(r=>{
    const c=r.gps_breakdown||{},located=c.located||0,missing=c.jpeg_missing||0,done=located+missing?Math.round(located/(located+missing)*100):null;
    return `<div class="source-row"><div class="source-name">${folderIcon}<div style="min-width:0"><strong>${esc(r.label)}</strong><small title="${esc(r.path)}">${esc(r.path)}</small></div></div><span class="source-count">${fmt(r.counts?.indexed||0)} 個檔案</span><div class="mini-meter" title="已有位置 ${fmt(located)} · 缺位置 ${fmt(missing)}"><i><span class="seg-ok" style="width:${done??0}%"></span></i>${done===null?'—':done+'% 有位置'}</div><span class="source-status"><span class="dot" data-state="${esc(r.availability)}"></span>${esc(sourceLabel(r))}</span><button data-scan-root="${r.id}" ${state.scanning||['offline','unreadable'].includes(r.availability)?'disabled':''}>更新索引</button></div>`;
  }).join('');
  if($('#sources').innerHTML!==markup)$('#sources').innerHTML=markup;
}
function savingText(saving){
  const remaining=saving.remaining||0,stuck=saving.error||saving.waiting;
  if(!stuck)return remaining?`寫入中 · 剩 ${fmt(remaining)} 張`:saving.complete?'已全部寫入':'無待寫入';
  const reason=saving.error&&saving.source_offline?'來源未連接':!saving.error?saving.waiting:saving.permission?`沒有「${saving.failed_folder}」的寫入權限`:`${saving.failed_name||'一張照片'} · ${saving.error}`;
  return `寫入暫停：${reason}${remaining?` · ${fmt(remaining)} 張待寫入`:''}`;
}
function renderAlerts(roots,saving){
  const icon='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 9v4M12 17h.01M10.3 3.9 2.6 17.2A2 2 0 0 0 4.3 20h15.4a2 2 0 0 0 1.7-2.8L13.7 3.9a2 2 0 0 0-3.4 0z"/></svg>';
  const s=saving||{},offline=Boolean(s.error&&s.source_offline),denied=!offline&&(s.permission||String(s.waiting||'').startsWith('沒有寫入權限'));
  // A paused write queue is the most urgent thing on the overview: say why and what to do.
  const waiting=String(s.waiting||''),hint=offline?'連接來源後按「重試」。':denied?`NAS 登入帳號無權寫入這個資料夾。在 NAS 開放讀寫權限後${s.error?'按「重試」。':'會自動繼續。'}`
    :s.error?'排除原因後按「重試」。':waiting.startsWith('檔案設為唯讀')?'在檔案「內容」取消勾選「唯讀」後會自動繼續。'
    :waiting.startsWith('檔案正被其他程式使用')?'關閉正在預覽或開啟這張照片的程式（例如檔案總管的預覽窗格、相片 App、OneDrive 同步）後會自動繼續。':'恢復後會自動繼續。';
  const write=s.error||s.waiting?`<div class="alert" data-state="unreadable">${icon}<div class="grow"><strong>${esc(savingText(s))}</strong><span>${hint}</span></div>${s.can_retry?`<button data-retry-write ${offline?'disabled':''}>重試</button>`:''}</div>`:'';
  const markup=write+(roots||[]).filter(r=>r.availability!=='online').map(r=>`<div class="alert" data-state="${esc(r.availability)}">${icon}<div class="grow"><strong>${esc(r.label)}：${esc(sourceLabel(r))}</strong><span>${r.availability==='changed'?'資料夾內容已變動。更新索引後才能寫入。':`先在 ${PlatformText.current().fileManager} 連接 NAS 或外接硬碟，再按「重新檢查」。`} ${esc(r.path)}</span></div>${r.availability==='changed'?`<button data-scan-root="${r.id}" ${state.scanning?'disabled':''}>更新索引</button>`:'<button data-retry-sources>重新檢查</button>'}</div>`).join('');
  if($('#source-alerts').innerHTML!==markup)$('#source-alerts').innerHTML=markup;
}
function renderSaving(saving){
  const bar=$('#status-bar'),remaining=saving.remaining||0,stuck=saving.error||saving.waiting;
  state.saving=saving;bar.dataset.failed=Boolean(saving.error);bar.dataset.waiting=Boolean(!saving.error&&saving.waiting);
  state.saveTotal=remaining?Math.max(state.saveTotal||0,remaining):0;
  $('#save-bar').textContent=savingText(saving);$('#save-bar').title=stuck||'';
  $('#save-dot').dataset.state=saving.error?'failed':saving.waiting?'warn':remaining?'busy':'ok';
  $('#save-meter').hidden=!remaining||Boolean(stuck);
  if(remaining&&state.saveTotal)$('#save-meter').value=Math.round((1-remaining/state.saveTotal)*100);
  $('#retry-failed').hidden=!saving.can_retry;$('#retry-failed').disabled=Boolean(saving.source_offline);
  $('#skip-failed').hidden=!saving.can_skip;$('#skip-failed').dataset.flight=saving.failed_flight_id||'';$('#skip-failed').dataset.name=saving.failed_name||'';
}
function sourceLabel(root){
  if(root.availability==='offline')return '來源未連接';
  if(root.availability==='unreadable')return '無法讀取來源';
  if(root.availability==='changed')return '來源已變動，請更新索引';
  return ({complete:'已連線',running:'索引未完成',scanning:'索引未完成',failed:'索引需處理',cancelled:'等待繼續索引',idle:'待更新索引'})[root.status]||root.status;
}
function updateSourceHealth(info){
  const before=JSON.stringify((state.roots||[]).map(r=>[r.id,r.availability]));
  state.roots=info.roots;state.scanning=info.scan?.state==='running';
  const changed=before!==JSON.stringify(state.roots.map(r=>[r.id,r.availability]));
  if(changed){
    state.thumbnailRevision=(state.thumbnailRevision||0)+1;
    renderGallery();inspector();
  }
  sourceRecovery();
  return changed;
}
function sourceRecovery(){
  const root=state.roots.find(r=>r.id===state.folder?.root_id),notice=$('#source-recovery');
  notice.hidden=!root||root.availability==='online';
  if(root){
    $('#source-recovery-title').textContent=sourceLabel(root);
    $('#source-recovery-message').textContent=root.availability==='changed'
      ?'NAS 重新連接或資料夾已變動。按「更新索引」核對照片後，才能寫入位置。'
      :`先在 ${PlatformText.current().fileManager} 連接 NAS 或外接硬碟，再按「重新檢查」。`;
    $('#source-recovery-path').textContent=root.path;
  }
  $('#manual-scan').hidden=!root||root.availability==='online';
  $('#manual-scan').disabled=!root||state.scanning||['offline','unreadable'].includes(root?.availability);
  $('#manual-scan').textContent=state.scanning?'更新中…':'更新索引';
}
async function startIndex(rootId){
  try{error();await api('/api/scan',rootId?{root_ids:[rootId]}:{});location.hash='#library';await refresh();}
  catch(e){error(e.message);}
}
async function retrySources(){
  const button=$('#retry-sources');button.disabled=true;button.textContent='檢查中…';
  try{await refresh();state.thumbnailRevision++;renderGallery();inspector();}
  finally{button.disabled=false;button.textContent='重新檢查';}
}
const pageNames={library:'總覽',sync:'自動補位置',manual:'手動補位置',immich:'Immich 同步',settings:'設定'};
function page(){
  state.page=Object.keys(pageNames).includes(location.hash.slice(1))?location.hash.slice(1):'library';
  document.querySelectorAll('.page').forEach(el=>el.hidden=el.id!==state.page);
  document.querySelectorAll('.side-nav a, .settings-link').forEach(el=>el.setAttribute('aria-current',el.hash===`#${state.page}`?'page':'false'));
  document.title=`CPhotos GPS — ${pageNames[state.page]}`;
  if(state.page==='sync'||state.page==='library')preview();
  if(state.page==='manual'){renderGallery();if(state.provider==='free'){ensureMap();map.resize();}}
  else closeQuicklook();
}
async function addSource(path){try{error();$('#add-source').disabled=true;if(!path&&window.pywebview?.api){path=await window.pywebview.api.choose_folder();if(!path)return;}await api('/api/source',path?{path}:{choose:true});await refresh();}catch(e){error(e.message);}finally{$('#add-source').disabled=false;}}
async function addSources(paths){for(const path of paths)await addSource(path);}
function scanProgress(scan,roots){
  const running=scan?.state==='running';$('#scan').disabled=running||!roots.length||roots.some(r=>['offline','unreadable'].includes(r.availability));$('#scan').textContent=running?'更新中…':'更新索引';
  $('#scan-progress').hidden=!scan;$('#stop-scan').hidden=!running;
  if(!running){$('#stop-scan').disabled=false;$('#stop-scan').textContent='停止';}
  if(!scan)return;
  $('#scan-status').textContent=scan.state==='failed'?`更新失敗：${scan.message}`:scan.state==='cancelled'?'已停止，可再按「更新索引」繼續':scan.state==='complete'?'索引已更新':scan.phase==='enumerating'?'正在列出檔案':'正在更新索引';
  const meter=$('#scan-meter');if(scan.total!==null&&scan.total!==undefined){meter.value=scan.total?scan.processed/scan.total*100:100;}else meter.removeAttribute('value');
  $('#scan-count').textContent=scan.total==null?`已找到 ${fmt(scan.enumerated||0)} 個檔案`:`${fmt(scan.processed||0)} / ${fmt(scan.total)} 個檔案 · 略過未變更 ${fmt(scan.skipped_unchanged||0)}`;
  $('#scan-eta').textContent=scan.state==='complete'?'已完成':!running?'':scan.eta_seconds==null?'預計剩餘：計算中':scan.eta_seconds<60?'預計剩餘：不到 1 分鐘':`預計剩餘：約 ${Math.ceil(scan.eta_seconds/60)} 分鐘`;
  $('#scan-path').textContent=[scan.root_label,scan.last_path].filter(Boolean).join(' / ');
}
async function loadFolders(){
  folderCatalog=await api('/api/folders');renderFolders();
}
function folderKey(node){return `${node.root_id}|${node.folder}`;}
function folderTag(node){
  // The number is what is left to do in this folder; nothing left shows a check.
  const missing=FolderBrowser.missing(node);
  return missing?`<span class="tag warn" title="${fmt(missing)} 張缺位置">${fmt(missing)}</span>`:node.pending_count?`<span class="tag busy" title="${fmt(node.pending_count)} 張已選好位置，等待寫入">待寫入</span>`:node.camera_count?'<span class="tag ok" title="都有位置">✓</span>':'';
}
function treeRow(node,depth,children){
  const selected=state.folder&&state.folder.root_id===node.root_id&&state.folder.folder===node.folder,expanded=state.expanded.has(folderKey(node));
  const root=depth===0?state.roots.find(r=>r.id===node.root_id):null;
  const dot=root?`<span class="dot" data-state="${esc(root.availability)}" title="${esc(sourceLabel(root))}"></span>`:'';
  return `<div class="tree-row" role="treeitem" style="--depth:${depth}" data-depth="${depth}" data-key="${esc(folderKey(node))}" data-root="${node.root_id}" data-folder="${esc(node.folder)}" data-label="${esc(node.label)}" aria-selected="${Boolean(selected)}" aria-expanded="${expanded}" data-children="${children}"><button class="disclosure" type="button" data-toggle aria-label="${expanded?'收合':'展開'}">▶</button><button class="tree-name" type="button" data-open title="${esc(node.name)} · ${fmt(node.count)} 張">${folderIcon}<span>${esc(node.name)}</span></button>${folderTag(node)}${dot}</div>`;
}
function folderOpen(node){
  const f=state.folder;
  return Boolean(f)&&f.root_id===node.root_id&&(f.folder===node.folder||f.folder.startsWith(node.folder+'/'));
}
function treeChildren(node){
  // Finished folders stay out of the way; the open folder never disappears under the user.
  const all=FolderBrowser.children(folderCatalog,node);
  return state.hideDone?all.filter(child=>FolderBrowser.missing(child)>0||folderOpen(child)):all;
}
function renderTree(){
  const rows=[];
  const walk=(node,depth)=>{
    const children=treeChildren(node);
    rows.push(treeRow(node,depth,children.length>0));
    if(state.expanded.has(folderKey(node)))for(const child of children)walk(child,depth+1);
  };
  const catalogRoots=new Map(FolderBrowser.children(folderCatalog,null).map(n=>[n.root_id,n]));
  for(const r of state.roots)walk(catalogRoots.get(r.id)||{root_id:r.id,label:r.label,folder:'.',name:r.label,count:0,camera_count:0,gps_count:0,own_count:0},0);
  const markup=rows.join('')||'<p class="tree-empty">在「總覽」加入資料夾後，會列在這裡。</p>';
  if($('#folder-tree').innerHTML!==markup)$('#folder-tree').innerHTML=markup;
  $('#hide-done').setAttribute('aria-pressed',String(state.hideDone));$('#hide-done').textContent=state.hideDone?'顯示全部':'隱藏已完成';
  $('#hide-done').title=state.hideDone?'目前只列出還有照片缺位置的資料夾':'隱藏沒有照片缺位置的資料夾';
}
function renderBreadcrumb(){
  const f=state.folder,crumbs=[];
  if(!f){$('#breadcrumb').innerHTML='<span class="crumb current" id="folder-name">選資料夾</span>';return;}
  const parts=FolderBrowser.parts(f.folder);
  crumbs.push(parts.length?`<button type="button" class="crumb" data-root="${f.root_id}" data-folder="." data-label="${esc(f.label)}">${esc(f.label)}</button>`:'');
  parts.forEach((name,i)=>{if(i<parts.length-1)crumbs.push(`<span class="sep">›</span><button type="button" class="crumb" data-root="${f.root_id}" data-folder="${esc(parts.slice(0,i+1).join('/'))}" data-label="${esc(f.label)}">${esc(name)}</button>`);});
  const current=$('#folder-name')?.textContent||'';
  crumbs.push(`${parts.length?'<span class="sep">›</span>':''}<span class="crumb current" id="folder-name">${esc(current)}</span><span class="count" id="folder-count">${state.items.length?`${fmt(state.items.length)} 張`:''}</span>`);
  $('#breadcrumb').innerHTML=crumbs.join('');
}
function renderFolders(){
  sourceRecovery();renderTree();renderBreadcrumb();
}
function expandTo(folder){
  if(!folder)return;
  const parts=FolderBrowser.parts(folder.folder);
  state.expanded.add(`${folder.root_id}|.`);
  for(let i=1;i<parts.length;i++)state.expanded.add(`${folder.root_id}|${parts.slice(0,i).join('/')}`);
}
async function navigateFolder(folder){
  error();
  ++state.load;state.folder=folder;state.selected.clear();state.active=null;state.pivot=null;state.items=[];state.folderLoading=Boolean(folder);state.folderError='';
  expandTo(folder);
  $('#gallery').scrollTop=0;$('#folder-name').textContent=folder?'載入中…':'選資料夾';$('#folder-path').textContent='';$('#select-all').disabled=true;
  renderFolders();renderGallery();inspector();
  if(folder)try{await loadFolder();}catch(e){error(e.message);}
}
function loadFolder(){
  if(!state.folder)return Promise.resolve();const f=state.folder;
  if(folderTask&&folderTask.version===state.load&&folderTask.root===f.root_id&&folderTask.folder===f.folder)return folderTask.promise;
  const version=++state.load;state.folderLoading=true;state.folderError='';renderGallery();
  const promise=(async()=>{
    try{
      const items=await api(`/api/media?root=${f.root_id}&folder=${encodeURIComponent(f.folder)}`);if(version!==state.load)return;
      const present=new Set(items.map(p=>p.id));
      state.items=items;state.selected=new Set([...state.selected].filter(id=>present.has(id)));if(!present.has(state.active))state.active=null;
    }catch(e){if(version!==state.load)return;state.folderError=e.message;throw e;}
    finally{
      if(version===state.load){
        state.folderLoading=false;$('#folder-name').textContent=f.folder==='.'?f.label:f.folder.split(/[\\/]/).pop();
        $('#folder-path').textContent=[f.label,...(f.folder==='.'?[]:f.folder.split(/[\\/]/))].join(' / ');renderGallery();inspector();
      }
      if(folderTask?.version===version)folderTask=null;
    }
  })();folderTask={root:f.root_id,folder:f.folder,version,promise};return promise;
}
const kindLabels={camera:'相機拍攝',screenshot:'截圖',download:'疑似下載圖',unknown:'來源未確認'};
function photoStatus(p){return p.writable?'缺位置':p.photo_kind==='screenshot'?'截圖，不需補':p.photo_kind==='camera'?'非 JPEG，僅供瀏覽':'預設不補';}
function visible(){return GalleryFilter.visible(state.items,state.filter,state.hideNonGps,position);}
function applyGalleryFilters(){
  const list=visible();state.selected=GalleryFilter.selection(state.selected,list);
  if(!list.some(p=>p.id===state.active))state.active=null;
  if(!list.some(p=>p.id===state.pivot))state.pivot=null;
  $('#gallery').scrollTop=0;renderGallery();inspector();
}
function setFilter(value){
  state.filter=value;
  document.querySelectorAll('#filter-seg [data-filter]').forEach(b=>b.setAttribute('aria-checked',String(b.dataset.filter===value)));
  applyGalleryFilters();
}
function savePreference(values){api('/api/preferences',values).catch(e=>error(e.message));}
async function saveVisibility(hide){
  const button=$('#hide-non-gps');button.disabled=true;
  try{
    const preferences=await api('/api/preferences',{hide_non_gps:hide});state.hideNonGps=preferences.hide_non_gps;
    applyGalleryFilters();
  }catch(e){error(e.message);}
  finally{button.disabled=false;}
}
function geometry(){const width=$('#gallery').clientWidth,cols=Math.max(1,Math.floor(width/(state.dense?118:176))),tile=(width-24-(cols-1)*10)/cols;return {cols,tile,row:tile*.75+10,head:34};}
function dayLabel(day){
  const date=new Date(day+'T00:00:00');
  return !day||Number.isNaN(date.getTime())?'日期不明':date.toLocaleDateString('zh-TW',{year:'numeric',month:'numeric',day:'numeric',weekday:'short'});
}
function tileBadge(p,pos){
  if(pos){const saving=p.save_state==='pending';return `<span class="pin ${saving?'saving':''}" title="${saving?'已選好位置，等待寫入':'已有位置'}">${pinIcon}<span data-location="${esc(pos.label?'':key(pos))}">${esc(placeName(pos))}</span>${saving?'<span> · 待寫入</span>':''}</span>`;}
  if(p.writable)return `<span class="pin none">${pinIcon}<span>缺位置</span></span>`;
  return `<span class="pin kind" title="${esc(p.classification_note||photoStatus(p))}"><span>${esc(kindLabels[p.photo_kind]||'來源未確認')}</span></span>`;
}
function emptyGallery(){
  if(!state.folder)return '<p class="folder-empty">從左側選資料夾</p>';
  if(state.folderLoading)return '<p class="folder-empty">載入中…</p>';
  if(state.folderError)return '<p class="folder-empty">載入失敗 <button data-reload-gallery>重試</button></p>';
  if(state.items.length)return `<p class="folder-empty">${state.filter==='missing'?'這裡沒有缺位置的照片':state.filter==='located'?'這裡沒有已有位置的照片':'這裡只有截圖等不需補位置的圖片'}</p>`;
  // A folder that only holds folders: offer them here instead of a dead end.
  const children=FolderBrowser.children(folderCatalog,state.folder);
  if(!children.length)return '<p class="folder-empty">沒有照片</p>';
  return `<div class="subfolders"><p class="caption">這一層沒有照片，選子資料夾：</p>${children.map(c=>`<button type="button" class="subfolder" data-root="${c.root_id}" data-folder="${esc(c.folder)}" data-label="${esc(c.label)}">${folderIcon}<span>${esc(c.name)}</span>${folderTag(c)}</button>`).join('')}</div>`;
}
function renderGallery(){
  const gallery=$('#gallery'),canvas=$('#gallery-canvas'),list=visible(),g=geometry();
  if(g.tile<1)return;
  const layout=galleryLayout(list,g),top=gallery.scrollTop-g.row,bottom=gallery.scrollTop+gallery.clientHeight+g.row*2;
  canvas.style.height=`${Math.max(layout.height+12,gallery.clientHeight)}px`;
  const markup=layout.rows.filter(r=>r.y+r.h>=top&&r.y<=bottom).map(r=>{
    if(r.head){
      let chosen=0;for(let i=r.start;i<r.end;i++)if(state.selected.has(list[i].id))chosen++;
      const total=r.end-r.start;
      return `<div class="day-head" data-day="${r.start}" data-state="${chosen===total?'all':chosen?'some':'none'}" style="top:${r.y}px" title="選取這天的 ${fmt(total)} 張"><span class="check" aria-hidden="true">✓</span><strong>${esc(dayLabel(r.day))}</strong><span>${fmt(total)} 張${chosen&&chosen<total?` · 已選 ${fmt(chosen)}`:''}</span></div>`;
    }
    return list.slice(r.start,r.end).map((p,i)=>{const pos=position(p),name=p.relative_path.split(/[\\/]/).pop();return `<button class="photo ${!p.writable?'reference-only':''} ${state.selected.has(p.id)?'selected':''} ${state.active===p.id?'active':''}" data-photo="${p.id}" aria-label="${esc(name)} · ${esc(kindLabels[p.photo_kind]||'')} · ${esc(pos?placeName(pos):photoStatus(p))}" aria-pressed="${state.selected.has(p.id)}" title="${esc(name)}" style="top:${r.y}px;left:${12+i*(g.tile+10)}px;width:${g.tile}px;height:${g.row-10}px"><img src="/api/thumbnail/${p.id}?v=${p.mtime_ns}&retry=${state.thumbnailRevision}" loading="lazy" alt=""><span class="check" title="加入或移出選取" aria-hidden="true">✓</span>${tileBadge(p,pos)}</button>`;}).join('');
  }).join('');
  const content=markup||emptyGallery();
  gallery.setAttribute('aria-busy',String(state.folderLoading));gallery.dataset.selecting=String(state.selected.size>0);
  if(content!==galleryMarkup){canvas.innerHTML=content;galleryMarkup=content;}
  if(selectionDrag?.armed)canvas.append(selectionDrag.box);
  const base=state.items.filter(p=>!state.hideNonGps||p.writable),excluded=state.items.filter(p=>!p.writable).length;
  $('#count-all').textContent=state.items.length?fmt(base.length):'';
  $('#count-missing').textContent=state.items.length?fmt(base.filter(p=>p.writable&&!position(p)).length):'';
  $('#count-located').textContent=state.items.length?fmt(base.filter(p=>position(p)).length):'';
  $('#hide-non-gps').hidden=!excluded;$('#hide-non-gps').textContent=`${state.hideNonGps?'顯示':'隱藏'}截圖等 ${fmt(excluded)} 張`;
  const count=$('#folder-count');if(count)count.textContent=state.items.length?`${fmt(state.items.length)} 張`:'';
  $('#selection-count').textContent=!state.folder?'':state.selected.size?`已選 ${fmt(state.selected.size)}／${fmt(list.length)} 張`:`${fmt(list.length)} 張`;
  $('#clear-selection-foot').hidden=!state.selected.size;
  const all=state.selected.size&&state.selected.size===list.length;
  $('#select-all').textContent=all?'取消全選':'全選';$('#select-all').disabled=!list.length;
  document.querySelectorAll('#tile-size [data-dense]').forEach(b=>b.setAttribute('aria-checked',String((b.dataset.dense==='true')===state.dense)));
  controls();
}
function selectPhoto(id,event){
  const item=state.items.find(p=>p.id===id),ids=visible().map(p=>p.id);
  if(!item||!ids.includes(id))return;
  // With several photos selected, a click adds or removes one. Nothing drops the batch by accident.
  const many=state.selected.size>1;
  if(event.shiftKey&&ids.includes(state.pivot)){const a=ids.indexOf(state.pivot),b=ids.indexOf(id);if(!many&&!event.metaKey&&!event.ctrlKey)state.selected.clear();ids.slice(Math.min(a,b),Math.max(a,b)+1).forEach(i=>state.selected.add(i));}
  else if(event.metaKey||event.ctrlKey||many){state.selected.has(id)?state.selected.delete(id):state.selected.add(id);state.pivot=id;}
  else{state.selected=new Set([id]);state.pivot=id;}
  state.active=id;renderGallery();inspector();
}
function renderGoogleUsage(info){
  const previous=state.usage;state.usage=info;
  const panel=$('#google-usage');
  $('#search-usage').hidden=state.provider!=='google';
  if(!info){
    $('#usage-used').textContent='—';$('#usage-remaining').textContent='—';$('#usage-period').textContent='無法取得';
    $('#usage-meter').hidden=true;$('#usage-message').textContent='無法讀取本機用量，請稍後重試。';
    $('#usage-reset').textContent='';$('#search-usage').textContent='Google 本機用量暫時無法取得';$('#search-usage').dataset.warning='false';return;
  }
  panel.dataset.warning=String(info.warning);panel.dataset.blocked=String(info.blocked);
  $('#usage-period').textContent=info.period.replace('-',' / ');
  $('#usage-used').textContent=fmt(info.used);$('#usage-remaining').textContent=fmt(info.remaining);
  $('#usage-meter').hidden=false;$('#usage-meter').max=info.limit;$('#usage-meter').value=Math.min(info.used,info.limit);
  $('#usage-message').textContent=info.blocked?'已達本機上限，Google 搜尋已停止。':info.warning?'即將達到本機上限，請留意剩餘次數。':`本機上限 ${fmt(info.limit)} 次 · 達上限自動停止`;
  if(!previous||Number($('#usage-limit').value)===previous.limit)$('#usage-limit').value=info.limit;
  $('#usage-reset').textContent=`下次重置：${new Date(info.resets_at).toLocaleString('zh-TW',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})}（此電腦時間；依美國太平洋時間每月 1 日計算）`;
  $('#usage-started').textContent=`本機紀錄起始：${new Date(info.started_at).toLocaleString('zh-TW')}。紀錄保存在這台電腦，重開 App 會保留。`;
  $('#search-usage').textContent=`Google 本月 ${fmt(info.used)} / ${fmt(info.limit)} 次${info.blocked?' · 已停止':''}`;
  $('#search-usage').dataset.warning=String(info.used>info.limit*.8);
}
async function refreshGoogleUsage(){
  const version=++usageLoad;
  try{const info=await api('/api/geocode/usage');if(version===usageLoad)renderGoogleUsage(info);}
  catch{if(version===usageLoad)renderGoogleUsage(null);}
}
function renderPhotoMap(item){
  // One map at a time: the photo's stored position only shows for Google users
  // (no OpenStreetMap picker) and only until a destination is chosen.
  const urls=state.provider==='google'&&!state.destination?GalleryFilter.photoMap(item):null,frame=$('#photo-map'),section=$('#photo-map-section');
  section.hidden=!urls;
  if(!urls){frame.removeAttribute('src');frame.dataset.point='';$('#photo-map-open').removeAttribute('href');$('#photo-map-coordinates').textContent='';return;}
  if(frame.dataset.point!==urls.point){frame.dataset.point=urls.point;frame.src=urls.embed;}
  $('#photo-map-open').href=urls.external;$('#photo-map-coordinates').textContent=urls.point+' · 照片目前位置';
}
function inspector(){
  const item=state.items.find(p=>p.id===state.active),pos=position(item);
  $('#active-name').textContent=item?.relative_path.split(/[\\/]/).pop()||'先選照片';
  $('#active-name').title=item?.relative_path||'';
  $('#active-preview').innerHTML=item?`<img src="/api/thumbnail/${item.id}?variant=grid&v=${item.mtime_ns}&retry=${state.thumbnailRevision}" alt="照片預覽">`:'<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="9" cy="9" r="2"/><path d="m3 18 6-6 4 4 3-3 5 5"/></svg>';
  $('#photo-context-note').textContent=item?item.classification_note:'可一次選多張';
  $('#current-location').textContent=item?(pos?placeName(pos):photoStatus(item)):'—';
  $('#current-location').dataset.location=pos&&!pos.label?key(pos):'';
  $('#copy-location').hidden=!pos;$('#copy-location').disabled=!pos;
  if(pos&&!state.destination&&state.provider==='free'){ensureMap();map.focus(pos.latitude,pos.longitude);}
  if(state.quicklook)renderQuicklook();
  controls();
}
function controls(){
  const targets=GalleryFilter.manualTargets(state.items,state.selected),n=targets.length,selected=state.selected.size,unsupported=selected-n,existing=targets.filter(p=>position(p)).length;
  $('#inspector-count').textContent=selected?`已選 ${fmt(selected)} 張`:'未選照片';
  $('#clear-selection').hidden=!selected;
  $('#change').disabled=!n||!state.destination||!state.connected||state.submitting||state.scanning||state.roots.some(r=>r.id===state.folder?.root_id&&r.availability!=='online');
  $('#change').innerHTML=state.submitting?'套用中…':n?`套用到 ${fmt(n)} 張<kbd>${PlatformText.current().applyShortcut}</kbd>`:'套用';
  const summary=!selected?'先選照片':!n?'只有 JPEG 能寫入位置':!state.destination?'再選地點':existing?`${fmt(existing)} 張原有位置會被取代`:`${fmt(n)} 張將加上位置`;
  $('#apply-summary').textContent=summary+(unsupported&&n?`；略過 ${fmt(unsupported)} 張非 JPEG`:'');
  $('#sync-change').disabled=!state.plan?.matched||!state.connected||state.submitting;
  renderPhotoMap(state.items.find(p=>p.id===state.active));
}
function renderSearchMap(pos){
  const urls=pos?GalleryFilter.coordinateMap(Number(pos.latitude),Number(pos.longitude)):null,frame=$('#search-map');
  $('#search-map-section').hidden=state.provider!=='google'||!urls;
  if(!urls){frame.removeAttribute('src');frame.dataset.point='';return;}
  if(frame.dataset.point!==urls.point){frame.dataset.point=urls.point;frame.src=urls.embed;}
  $('#search-map-open').href=urls.external;$('#search-map-caption').textContent=(pos.label||'搜尋位置')+' · '+urls.point;
}
function destination(pos){
  state.destination={...pos};$('#destination-card').dataset.ready='true';
  $('#destination').textContent=pos.label;$('#destination-detail').textContent=pos.detail||'地圖上選的位置';
  $('#destination-coordinates').textContent=`${Number(pos.latitude).toFixed(6)}, ${Number(pos.longitude).toFixed(6)}`;
  $('#destination-coordinates').hidden=false;$('#clear-destination').hidden=false;$('#apply-feedback').hidden=true;
  if(state.provider==='free'){ensureMap();map.setPosition(pos.latitude,pos.longitude);}else renderSearchMap(pos);controls();
}
function ensureMap(){if(map)return;map=new LightweightMapPicker($('#map'),(latitude,longitude)=>{searchVersion++;searchBusy(false);$('#search-results').replaceChildren();searchFeedback();destination({latitude,longitude,label:'自訂位置'});});}
function clearDestination(){
  state.destination=null;$('#destination-card').dataset.ready='false';$('#destination').textContent='未選地點';
  $('#destination-detail').textContent=state.provider==='google'?'搜尋地點，或輸入座標。':'搜尋，或點地圖。';
  $('#destination-coordinates').hidden=true;$('#clear-destination').hidden=true;$('#apply-feedback').hidden=true;
  renderSearchMap(null);if(map)map.clearPosition();controls();
}
function searchFeedback(message='',failed=false){const el=$('#search-feedback');el.textContent=message;el.hidden=!message;el.dataset.failed=String(failed);}
function searchBusy(busy){$('#search-button').disabled=busy||state.providerReady===false;$('#search-button').textContent=busy?'搜尋中…':'搜尋';}
function providerSettings(settings){
  const next=settings.configured?'google':'free',changed=state.provider!==next;
  state.provider=next;state.providerReady=true;searchBusy(false);renderGoogleUsage(state.usage);
  $('#map-section').hidden=next==='google';$('#google-search-hint').hidden=next!=='google';
  $('#search-provider').textContent=next==='google'?'已啟用 Google 地址搜尋。每次搜尋使用你的 API 額度。':'用自己的 Google Maps Platform 金鑰。儲存金鑰後，地址搜尋改用 Google。';
  const words=PlatformText.current();
  $('#geocode-status').textContent=next==='google'?`金鑰已儲存於這台電腦的${words.credentialStore}。`:settings.needs_reconnect?words.reconnectHint:'尚未設定金鑰，目前使用免費搜尋。';
  $('#geocode-reconnect').hidden=!settings.needs_reconnect;
  $('#geocode-remove').hidden=next!=='google';$('#geocode-key').value='';
  $('#free-provider-badge').hidden=next!=='free';$('#google-provider-badge').hidden=next!=='google';
  $('#free-provider-card').dataset.active=String(next==='free');$('#google-provider-card').dataset.active=String(next==='google');
  if(changed){searchVersion++;searchBusy(false);searchFeedback();$('#search-results').replaceChildren();$('#google-attribution').hidden=true;clearDestination();}
  if(next==='free'&&state.page==='manual'){ensureMap();map.resize();}
}
function withoutVillage(query){
  const compact=query.replace(/\s+/g,'');
  const area=compact.match(/^(.+?[縣市])(.+?[鄉鎮市區])/u);
  if(!area)return null;
  const normalized=area[0]+compact.slice(area[0].length).replace(/^.{1,8}[里村](?=.{2,12}(?:路|街|大道))/u,'');
  return normalized===compact?null:normalized;
}
function broaderAddressQuery(query){
  const compact=(withoutVillage(query)||query).replace(/\s+/g,'');
  const number=compact.match(/^(.*?)(?:\d+|[〇零一二三四五六七八九十百千兩]+)(?:之\d+)?號.*$/u);
  if(!number)return null;
  const road=number[1];
  return /[路街道巷弄]/u.test(road)&&road!==compact?road:null;
}
function isTaiwanQuery(query){return /(?:臺灣|台灣|(?:臺|台)(?:北|中|南|東)市|新北市|桃園市|高雄市|基隆市|新竹[縣市]|苗栗縣|彰化縣|南投縣|雲林縣|嘉義[縣市]|屏東縣|宜蘭縣|花蓮縣|臺東縣|台東縣|澎湖縣|金門縣|連江縣)/u.test(query);}
async function lookupPlaces(query){
  if(searchCache.has(query))return searchCache.get(query);
  const wait=Math.max(0,1100-(Date.now()-searchTime));
  if(wait)await new Promise(resolve=>setTimeout(resolve,wait));
  searchTime=Date.now();
  const params=new URLSearchParams({q:query,format:'jsonv2',limit:'5','accept-language':'zh-TW,en'});
  if(isTaiwanQuery(query))params.set('countrycodes','tw');
  const response=await fetch(`https://nominatim.openstreetmap.org/search?${params}`);
  if(!response.ok)throw Error('地點搜尋暫時無法使用，可輸入緯度,經度');
  const results=await response.json();
  if(!Array.isArray(results))throw Error('地點搜尋回應異常，請稍後重試');
  if(searchCache.size>=50)searchCache.delete(searchCache.keys().next().value);
  searchCache.set(query,results);
  return results;
}
function resultButton(title,detail){
  const button=document.createElement('button');button.type='button';button.className='search-result';
  const name=document.createElement('strong');name.textContent=title;button.append(name);
  if(detail){const address=document.createElement('span');address.textContent=detail;button.append(address);}
  return button;
}
function showSearchResults(results,approximate){
  $('#google-attribution').hidden=true;
  const container=$('#search-results');container.replaceChildren();
  searchFeedback(approximate?'未找到完整門牌。請選擇附近道路，再在地圖上點選實際位置。':'');
  let previewed=false;
  for(const result of results){
    const lat=Number(result.lat),lon=Number(result.lon);
    if(!Number.isFinite(lat)||!Number.isFinite(lon)||Math.abs(lat)>90||Math.abs(lon)>180)continue;
    const label=result.name||result.display_name.split(',')[0];
    if(!previewed){ensureMap();map.focus(lat,lon);previewed=true;}
    const button=resultButton((approximate?'附近道路 · ':'')+label,result.display_name);
    button.onclick=()=>{if(approximate){clearDestination();ensureMap();map.focus(lat,lon);$('#destination-detail').textContent='請在地圖點選實際位置';searchFeedback('道路已顯示在地圖上，請點選實際位置。');}else{destination({latitude:lat,longitude:lon,label,detail:result.display_name});searchFeedback();}container.replaceChildren();};
    container.append(button);
  }
  if(!container.querySelector('button'))searchFeedback('找不到地點。可改查附近地標，或在地圖上選點。');
}
function showGoogleResults(results){
  const container=$('#search-results');container.replaceChildren();$('#google-attribution').hidden=false;
  searchFeedback();
  let previewed=false;
  for(const result of results){
    const lat=Number(result.latitude),lon=Number(result.longitude);
    if(!Number.isFinite(lat)||!Number.isFinite(lon)||Math.abs(lat)>90||Math.abs(lon)>180)continue;
    const approximate=['APPROXIMATE','GEOMETRIC_CENTER','ROUTE'].includes(result.granularity);
    if(!previewed){renderSearchMap(result);previewed=true;}
    const button=resultButton(result.label,approximate?'約略位置 · 套用前請確認':'選擇此地點');
    button.onclick=()=>{destination({latitude:lat,longitude:lon,label:result.label,detail:approximate?'Google 提供約略座標，套用前請確認':'Google 地址搜尋結果'});container.replaceChildren();};
    container.append(button);
  }
  if(!container.querySelector('button'))searchFeedback('Google 未找到可用的地點。請確認名稱或輸入緯度、經度。');
}
async function search(event){
  if(state.providerReady===false){event.preventDefault();searchFeedback('搜尋設定讀取中…');return;}
  event.preventDefault();const q=$('#place-search').value.trim(),version=++searchVersion;
  searchBusy(false);searchFeedback();
  if(!q)return;
  error();clearDestination();$('#search-results').replaceChildren();$('#google-attribution').hidden=true;
  const coord=q.match(/^(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)$/);
  if(coord){const lat=Number(coord[1]),lon=Number(coord[2]);if(Math.abs(lat)>90||Math.abs(lon)>180)return searchFeedback('座標超出範圍：緯度需介於 −90 至 90，經度介於 −180 至 180。',true);destination({latitude:lat,longitude:lon,label:'自訂位置',detail:'使用輸入的緯度、經度'});return;}
  searchBusy(true);searchFeedback('搜尋中…');
  try{
    if(state.provider==='google'){
      const response=await api('/api/geocode/search',{query:q});
      if(version===searchVersion)showGoogleResults(response.results);
      return;
    }
    let results=await lookupPlaces(q),approximate=false;
    if(version!==searchVersion)return;
    if(!results.length){const normalized=withoutVillage(q);if(normalized)results=await lookupPlaces(normalized);}
    if(version!==searchVersion)return;
    if(!results.length){const broader=broaderAddressQuery(q);if(broader){results=await lookupPlaces(broader);approximate=true;}}
    if(version===searchVersion)showSearchResults(results,approximate);
  }catch(e){if(version===searchVersion){$('#search-results').replaceChildren();searchFeedback(e.message,true);}}finally{if(version===searchVersion)searchBusy(false);if(state.provider==='google')await refreshGoogleUsage();}
}
function exampleFigure(id,path,kind,caption){
  // A video gets a play badge; clicking it streams the file in Quick Look.
  const video=kind==='video',name=path.split(/[\\/]/).pop();
  return `<figure title="${esc(path)}" ${video?`data-video="${id}" data-name="${esc(name)}" role="button" tabindex="0" aria-label="播放影片：${esc(name)}"`:''}><figcaption>${caption}</figcaption><img src="/api/thumbnail/${id}" alt="${caption}：${esc(path)}" title="${esc(path)}" loading="lazy">${video?'<span class="play-badge" aria-hidden="true">▶</span>':''}</figure>`;
}
function matchExample(p){
  const target=p.target_path||p.path,anchor=p.anchor_path||'路徑未提供';
  return `<article class="match-example"><div class="pair">${exampleFigure(p.id,target,p.target_kind,'缺位置')}${exampleFigure(p.anchor,anchor,p.anchor_kind,'參考照片')}</div><div class="example-info"><strong>${esc(p.path.split(/[\\/]/).pop())}</strong><span class="caption">時間差 ${p.delta===0?'0 秒':p.delta<60?'不到 1 分鐘':Math.round(p.delta/60)+' 分鐘'}</span><details class="match-paths"><summary>檔案位置</summary><div><span>缺位置</span><code>${esc(target)}</code></div><div><span>參考照片</span><code>${esc(anchor)}</code></div></details></div></article>`;
}
function renderPlan(plan,message){
  state.plan=plan;
  $('#match-matched').textContent=plan?fmt(plan.matched):'—';
  $('#match-summary').textContent=plan?`／ ${fmt(plan.total)} 張缺位置`:message||'索引完成後顯示';
  $('#match-percent').textContent=plan&&plan.percent!==null?`${plan.percent}% 可補`:'';
  $('#anchor-summary').textContent=plan?`參考照片 ${fmt(plan.anchors)} 張`:'';
  $('#match-bar').style.width=plan&&plan.percent!==null?`${plan.percent}%`:'0';
  $('#sync-change').textContent=plan?.matched?`補上 ${fmt(plan.matched)} 張`:'補上位置';
  $('#examples').innerHTML=plan?plan.examples.map(matchExample).join(''):'';
  $('#next-sync-count').textContent=plan?`${fmt(plan.matched)} 張`:'';
  $('#next-sync').textContent=plan?`${fmt(plan.total)} 張缺位置，可補 ${fmt(plan.matched)} 張`:message||'借用時間相近照片的位置';
  controls();
}
async function preview(){const version=++state.preview;state.plan=null;controls();try{const plan=await api(`/api/preview?hours=${encodeURIComponent($('#hours').value)}&same_day=${$('#same-day').checked}`);if(version!==state.preview)return;renderPlan(plan);}catch(e){if(version!==state.preview)return;renderPlan(null,e.message);}}
async function change(kind){if(state.submitting)return;let payload;if(kind==='sync'){if(!state.plan)return;payload={kind,token:state.plan.token};}else{const ids=GalleryFilter.manualTargets(state.items,state.selected).map(p=>p.id);if(!state.destination||!ids.length)return;payload={kind:'manual',...state.destination,ids};}
  payload.request_id=crypto.randomUUID();state.submitting=true;controls();error();
  try{
    // A dropped response is reconciled with the SAME durable request id, not a new write.
    let result;try{result=await api('/api/change',payload);}catch(e){if(!(e instanceof TypeError))throw e;result=await api('/api/change',payload);}
    if(kind==='manual'){$('#apply-feedback').textContent=result.accepted?`已排入 ${fmt(result.accepted)} 張，寫入中`:'位置相同，沒有變更';$('#apply-feedback').hidden=false;if(result.accepted){state.selected.clear();state.active=null;state.pivot=null;}}await refresh();renderGallery();inspector();
  }catch(e){error(e instanceof TypeError?'無法確認是否送出。連線恢復後先看狀態列，不要重複套用。':e.message);}finally{state.submitting=false;controls();}
}
function openFolderFromRow(el){
  const folder={root_id:Number(el.dataset.root),folder:el.dataset.folder,label:el.dataset.label};
  if(location.hash!=='#manual')location.hash='#manual';
  navigateFolder(folder);
}
$('#folder-tree').onclick=event=>{
  const row=event.target.closest('.tree-row');if(!row)return;
  if(event.target.closest('[data-toggle]')){const k=row.dataset.key;state.expanded.has(k)?state.expanded.delete(k):state.expanded.add(k);renderTree();return;}
  openFolderFromRow(row);
};
$('#folder-tree').ondblclick=event=>{const row=event.target.closest('.tree-row');if(row&&row.dataset.children==='true'&&!event.target.closest('[data-toggle]')){const k=row.dataset.key;state.expanded.has(k)?state.expanded.delete(k):state.expanded.add(k);renderTree();}};
$('#breadcrumb').onclick=event=>{const b=event.target.closest('button.crumb');if(b)openFolderFromRow(b);};
$('#gallery-canvas').onclick=e=>{
  if(Date.now()-dragEndedAt<300)return; // The click that ends a drag is not a selection.
  if(e.target.closest('[data-reload-gallery]')){error();loadFolder().catch(e=>error(e.message));return;}
  const day=e.target.closest('[data-day]');if(day){toggleDay(Number(day.dataset.day));return;}
  const folder=e.target.closest('.subfolder');if(folder){openFolderFromRow(folder);return;}
  const b=e.target.closest('[data-photo]');if(b)selectPhoto(Number(b.dataset.photo),e.target.closest('.check')?{metaKey:true,shiftKey:e.shiftKey}:e);
};
$('#gallery-canvas').ondblclick=e=>{const b=e.target.closest('[data-photo]');if(b){state.active=Number(b.dataset.photo);openQuicklook();}};
$('#gallery').onscroll=()=>{cancelAnimationFrame(renderFrame);renderFrame=requestAnimationFrame(renderGallery);};
// Marquee selects metadata, including virtualized rows; no thumbnail decoding is involved.
function galleryPoint(event){const el=$('#gallery'),rect=el.getBoundingClientRect();return {x:event.clientX-rect.left+el.scrollLeft,y:event.clientY-rect.top+el.scrollTop};}
function dayKey(p){return (p.capture_time_normalized||'').slice(0,10);}
// Rows of one capture day sit under a header; the header selects the whole day.
function galleryLayout(list,g){
  const rows=[],head=g.head??34;let y=12,i=0;
  while(i<list.length){
    const day=dayKey(list[i]);let end=i+1;
    while(end<list.length&&dayKey(list[end])===day)end++;
    rows.push({head:true,day,y,h:head,start:i,end});y+=head;
    for(let start=i;start<end;start+=g.cols){rows.push({y,h:g.row,start,end:Math.min(end,start+g.cols)});y+=g.row;}
    i=end;
  }
  return {rows,height:y};
}
function marqueeSelect(d,p){
  const g=geometry(),list=visible();
  const left=Math.min(d.start.x,p.x),right=Math.max(d.start.x,p.x),top=Math.min(d.start.y,p.y),bottom=Math.max(d.start.y,p.y);
  Object.assign(d.box.style,{left:left+'px',top:top+'px',width:(right-left)+'px',height:(bottom-top)+'px'});
  const selected=d.add?new Set(d.before):new Set();
  for(const r of galleryLayout(list,g).rows){
    if(r.y>bottom)break;
    if(r.head||r.y+r.h-10<top)continue;
    for(let n=r.start;n<r.end;n++){const x=12+(n-r.start)*(g.tile+10);if(x<=right&&x+g.tile>=left)selected.add(list[n].id);}
  }
  state.selected=selected;renderGallery();
}
function marqueeScroll(d){
  // Dragging past the top or bottom edge scrolls, so one drag can cover a whole album.
  if(d.timer)return;
  const el=$('#gallery'),rect=el.getBoundingClientRect(),over=d.y<rect.top+40?d.y-rect.top-40:d.y>rect.bottom-40?d.y-rect.bottom+40:0;
  if(!over)return;
  d.timer=setTimeout(()=>{
    d.timer=0;if(selectionDrag!==d)return;
    el.scrollTop+=Math.max(-30,Math.min(30,over*.5));
    marqueeSelect(d,galleryPoint({clientX:d.x,clientY:d.y}));marqueeScroll(d);
  },16);
}
$('#gallery').onpointerdown=e=>{
  if(e.button!==0||e.pointerType==='touch'||e.target.closest('[data-reload-gallery],[data-day],.subfolder'))return;
  const onPhoto=Boolean(e.target.closest('[data-photo]')),box=document.createElement('div');box.className='selection-box';
  selectionDrag={id:e.pointerId,start:galleryPoint(e),box,before:new Set(state.selected),add:e.metaKey||e.ctrlKey||e.shiftKey||state.selected.size>1,armed:!onPhoto,x:e.clientX,y:e.clientY};
  if(onPhoto)return; // On a photo this is a click until the pointer really moves.
  e.preventDefault();
  $('#gallery').focus();$('#gallery').setPointerCapture(e.pointerId);if(!selectionDrag.add)state.selected.clear();renderGallery();
};
$('#gallery').onpointermove=e=>{
  if(!selectionDrag||selectionDrag.id!==e.pointerId)return;
  const d=selectionDrag,p=galleryPoint(e);d.x=e.clientX;d.y=e.clientY;
  if(!d.armed){
    if(e.buttons!==1){selectionDrag=null;return;}
    if(Math.abs(p.x-d.start.x)+Math.abs(p.y-d.start.y)<8)return;
    d.armed=d.moved=true;$('#gallery').setPointerCapture(e.pointerId);
  }
  marqueeSelect(d,p);marqueeScroll(d);
};
function finishMarquee(e,cancelled=false){
  if(!selectionDrag||selectionDrag.id!==e.pointerId)return;
  const d=selectionDrag;selectionDrag=null;d.box.remove();
  if(!d.armed)return; // A plain click on a photo; the click handler selects it.
  if(d.moved)dragEndedAt=Date.now();
  if(cancelled)state.selected=d.before;
  if($('#gallery').hasPointerCapture(e.pointerId))$('#gallery').releasePointerCapture(e.pointerId);
  if(!state.selected.has(state.active))state.active=state.selected.values().next().value??null;
  state.pivot=state.active;renderGallery();inspector();
}
$('#gallery').onpointerup=e=>finishMarquee(e);$('#gallery').onpointercancel=e=>finishMarquee(e,true);
$('#gallery').onkeydown=e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='a'){e.preventDefault();e.stopPropagation?.();selectAll();}};
function selectAll(){state.selected=new Set(visible().map(p=>p.id));if(!state.selected.has(state.active))state.active=state.selected.values().next().value??null;renderGallery();inspector();}
$('#select-all').onclick=()=>{const n=visible().length;state.selected.size&&state.selected.size===n?clearSelection():selectAll();};
function clearSelection(){state.selected.clear();state.active=null;state.pivot=null;renderGallery();inspector();}
function toggleDay(start){
  const list=visible(),row=galleryLayout(list,geometry()).rows.find(r=>r.head&&r.start===start);if(!row)return;
  const ids=list.slice(row.start,row.end).map(p=>p.id),all=ids.every(id=>state.selected.has(id));
  ids.forEach(id=>all?state.selected.delete(id):state.selected.add(id));
  if(!state.selected.has(state.active))state.active=all?state.selected.values().next().value??null:ids[0];
  state.pivot=state.active;renderGallery();inspector();
}
$('#clear-selection').onclick=clearSelection;$('#clear-selection-foot').onclick=clearSelection;$('#hide-non-gps').onclick=()=>saveVisibility(!state.hideNonGps);
$('#hide-done').onclick=()=>{state.hideDone=!state.hideDone;renderTree();savePreference({hide_done:state.hideDone});};
$('#tile-size').onclick=e=>{const b=e.target.closest('[data-dense]');if(!b)return;state.dense=b.dataset.dense==='true';renderGallery();savePreference({dense:state.dense});};
async function retryWrite(){
  const flight=state.saving?.failed_flight_id;if(!flight)return;
  try{error();await api('/api/save/retry-failed',{flight_id:flight});await refresh();}catch(e){error(e.message);}
}
$('#retry-failed').onclick=retryWrite;
$('#filter-seg').onclick=e=>{const b=e.target.closest('[data-filter]');if(b)setFilter(b.dataset.filter);};
$('#copy-location').onclick=()=>{const pos=position(state.items.find(p=>p.id===state.active));if(pos)destination({...pos,label:placeName(pos)});};
$('#place-form').onsubmit=search;$('#change').onclick=()=>change('manual');$('#sync-change').onclick=()=>change('sync');
$('#clear-destination').onclick=()=>{searchVersion++;searchBusy(false);searchFeedback();$('#search-results').replaceChildren();$('#google-attribution').hidden=true;clearDestination();};
// Quick Look: Space shows the active photo large; arrows move through the album.
function showQuicklookMedia(videoId){
  const img=$('#quicklook-image'),video=$('#quicklook-video');
  video.onerror=video.onloadedmetadata=null;video.pause();video.removeAttribute('src');video.load();
  img.hidden=Boolean(videoId);video.hidden=!videoId;$('#quicklook-video-error').hidden=true;
  if(videoId){
    // A codec the embedded player lacks (often HEVC in WebView2) would leave a black box:
    // the file fails to load, or only its sound plays and the picture has no size.
    const unplayable=()=>{video.pause();video.hidden=true;$('#quicklook-video-error').hidden=false;};
    video.onerror=unplayable;video.onloadedmetadata=()=>{if(!video.videoWidth)unplayable();};
    video.src=`/api/video/${videoId}`;video.play().catch(()=>{});
  }
  else img.removeAttribute('src');
}
function openVideo(id,name){
  state.quicklook=true;$('#quicklook').hidden=false;
  showQuicklookMedia(id);
  $('#quicklook-name').textContent=name||'';
  $('#quicklook-location').textContent='';$('#quicklook-location').dataset.location='';
}
function renderQuicklook(){
  const item=state.items.find(p=>p.id===state.active);
  if(!item){closeQuicklook();return;}
  const pos=position(item);
  showQuicklookMedia(null);
  $('#quicklook-image').src=`/api/thumbnail/${item.id}?variant=detail&v=${item.mtime_ns}&retry=${state.thumbnailRevision}`;
  $('#quicklook-name').textContent=item.relative_path.split(/[\\/]/).pop();
  $('#quicklook-location').textContent=pos?placeName(pos):photoStatus(item);
  $('#quicklook-location').dataset.location=pos&&!pos.label?key(pos):'';
}
function openQuicklook(){if(!state.items.find(p=>p.id===state.active))return;state.quicklook=true;$('#quicklook').hidden=false;renderQuicklook();}
function closeQuicklook(){state.quicklook=false;$('#quicklook').hidden=true;showQuicklookMedia(null);}
function stepActive(delta){
  const ids=visible().map(p=>p.id),i=ids.indexOf(state.active);
  if(i<0||!ids.length)return;
  const next=ids[Math.max(0,Math.min(ids.length-1,i+delta))];
  if(next===state.active)return;
  // Arrow keys browse; they only move the selection while a single photo is selected.
  if(state.selected.size<=1){state.selected=new Set([next]);state.pivot=next;}
  state.active=next;renderGallery();inspector();
  const tile=document.querySelector(`[data-photo="${next}"]`);if(tile)tile.scrollIntoView({block:'nearest'});
}
$('#quicklook').onclick=e=>{if(e.target.id!=='quicklook-video'&&e.target.id!=='quicklook-video-error')closeQuicklook();};
$('#examples').onclick=e=>{const figure=e.target.closest('[data-video]');if(figure)openVideo(Number(figure.dataset.video),figure.dataset.name);};
$('#examples').onkeydown=e=>{if(e.key!=='Enter'&&e.key!==' ')return;const figure=e.target.closest('[data-video]');if(figure){e.preventDefault();openVideo(Number(figure.dataset.video),figure.dataset.name);}};
document.addEventListener('keydown',e=>{
  const typing=['INPUT','TEXTAREA','SELECT'].includes(e.target.tagName);
  if((e.metaKey||e.ctrlKey)&&!e.shiftKey&&!e.altKey&&'1234'.includes(e.key)&&e.key){const target=['library','sync','manual','immich'][Number(e.key)-1];if(target){e.preventDefault();location.hash='#'+target;}return;}
  if((e.metaKey||e.ctrlKey)&&e.key==='Enter'&&state.page==='manual'){if(!$('#change').disabled){e.preventDefault();change('manual');}return;}
  if(e.key==='Escape'&&state.quicklook){e.preventDefault();closeQuicklook();return;}
  if(state.page!=='manual'||typing)return;
  if(e.key==='Escape'&&state.selected.size){e.preventDefault();clearSelection();return;}
  if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='a'){e.preventDefault();selectAll();return;}
  if(e.key===' '){e.preventDefault();state.quicklook?closeQuicklook():openQuicklook();return;}
  if(e.key==='ArrowLeft'||e.key==='ArrowRight'){if(state.active){e.preventDefault();stepActive(e.key==='ArrowLeft'?-1:1);}return;}
  if(e.key==='ArrowUp'||e.key==='ArrowDown'){if(state.active){e.preventDefault();stepActive((e.key==='ArrowUp'?-1:1)*geometry().cols);}}
});
async function saveSearchSettings(remove=false){
  const feedback=$('#settings-feedback');feedback.hidden=true;
  $('#geocode-save').disabled=true;$('#geocode-remove').disabled=true;$('#geocode-key').disabled=true;
  try{
    const settings=await api(remove?'/api/geocode/remove-key':'/api/geocode/key',remove?{}:{key:$('#geocode-key').value});
    providerSettings(settings);feedback.textContent=remove?'已改用 OpenStreetMap 免費搜尋。':'金鑰已儲存，地址搜尋已改用 Google。';feedback.dataset.failed='false';
  }catch(e){feedback.textContent=e.message;feedback.dataset.failed='true';}
  finally{feedback.hidden=false;$('#geocode-save').disabled=false;$('#geocode-remove').disabled=false;$('#geocode-key').disabled=false;}
}
$('#usage-limit-form').onsubmit=async event=>{
  event.preventDefault();const button=$('#usage-limit-save'),feedback=$('#usage-limit-feedback');
  button.disabled=true;feedback.hidden=true;
  try{++usageLoad;const info=await api('/api/geocode/limit',{limit:Number($('#usage-limit').value)});++usageLoad;renderGoogleUsage(info);feedback.textContent='本機上限已儲存。';feedback.dataset.failed='false';}
  catch(e){feedback.textContent=e.message;feedback.dataset.failed='true';}
  finally{button.disabled=false;feedback.hidden=false;}
};
$('#geocode-key-form').onsubmit=event=>{event.preventDefault();saveSearchSettings();};
$('#geocode-reconnect').onclick=async()=>{
  const button=$('#geocode-reconnect'),feedback=$('#settings-feedback');
  button.disabled=true;feedback.hidden=false;feedback.textContent=PlatformText.current().reconnectPrompt;
  try{providerSettings(await api('/api/geocode/reconnect',{}));feedback.textContent=state.provider==='google'?'已啟用 Google 搜尋。':'找不到已儲存的 Google 金鑰。';}
  catch(e){feedback.textContent=e.message;feedback.dataset.failed='true';}
  finally{button.disabled=false;}
};
$('#geocode-remove').onclick=()=>saveSearchSettings(true);
$('#skip-failed').onclick=async()=>{const button=$('#skip-failed');if(!button.dataset.flight)return;if(!confirm(`略過「${button.dataset.name}」，繼續寫入其他照片？原檔沒有被修改。`))return;try{button.disabled=true;error();await api('/api/save/skip-failed',{flight_id:button.dataset.flight});await refresh();}catch(e){error(e.message);}finally{button.disabled=false;}};
$('#add-source').onclick=()=>addSource();$('#drop-zone').onclick=()=>addSource();$('#drop-zone').onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();addSource();}};
$('#drop-zone').ondragover=e=>{e.preventDefault();$('#drop-zone').classList.add('dragging');};$('#drop-zone').ondragleave=()=>$('#drop-zone').classList.remove('dragging');
$('#drop-zone').ondrop=e=>{e.preventDefault();$('#drop-zone').classList.remove('dragging');if(window.pywebview?.api)return;const path=e.dataTransfer.files[0]?.path;if(path)addSource(path);else error('拖曳拿不到資料夾路徑。請按「加入資料夾」，或輸入路徑。');};
$('#source-form').onsubmit=e=>{e.preventDefault();addSource($('#source-path').value);};$('#scan').onclick=()=>startIndex();
$('#manual-scan').onclick=()=>startIndex(state.folder?.root_id);
$('#retry-sources').onclick=retrySources;
$('#sources').onclick=e=>{const button=e.target.closest('[data-scan-root]');if(button)startIndex(Number(button.dataset.scanRoot));};
$('#source-alerts').onclick=async e=>{if(e.target.closest('[data-retry-write]'))return retryWrite();const scan=e.target.closest('[data-scan-root]');if(scan)return startIndex(Number(scan.dataset.scanRoot));const retry=e.target.closest('[data-retry-sources]');if(retry){retry.disabled=true;retry.textContent='檢查中…';try{await refresh();state.thumbnailRevision++;renderGallery();inspector();}finally{retry.disabled=false;retry.textContent='重新檢查';}}};
$('#stop-scan').onclick=async()=>{try{await api('/api/scan/cancel',{});$('#stop-scan').disabled=true;$('#stop-scan').textContent='正在停止…';}catch(e){error(e.message);}};
function hoursChanged(){state.preview++;state.plan=null;controls();clearTimeout(previewTimer);previewTimer=setTimeout(preview,250);document.querySelectorAll('#hour-presets button').forEach(b=>b.dataset.active=String(Number(b.dataset.hours)===Number($('#hours').value)));}
$('#hours').oninput=()=>{$('#hour-slider').value=$('#hours').value;hoursChanged();};$('#hour-slider').oninput=()=>{$('#hours').value=$('#hour-slider').value;hoursChanged();};$('#same-day').onchange=hoursChanged;
$('#hour-presets').onclick=e=>{const b=e.target.closest('[data-hours]');if(b){$('#hours').value=b.dataset.hours;$('#hour-slider').value=b.dataset.hours;hoursChanged();}};
document.querySelectorAll('#hour-presets button').forEach(b=>b.dataset.active=String(Number(b.dataset.hours)===Number($('#hours').value)));
window.addEventListener('hashchange',page);new ResizeObserver(()=>{if(state.page==='manual'){renderGallery();if(map)map.resize();}}).observe($('#gallery'));
async function initialize(){
  try{
    const session=await api('/api/session');state.token=session.token;const preferences=await api('/api/preferences');
    state.hideNonGps=preferences.hide_non_gps;state.hideDone=preferences.hide_done!==false;state.dense=preferences.dense===true;$('#app-version').textContent=`v${session.version}`;
    initImmich(api);page();$('#map-section').hidden=true;searchBusy(false);searchFeedback('搜尋設定讀取中…');
    // Credential-store permission can wait for user input. It must never delay
    // connecting to the library or starting the inventory/save-progress polls.
    await refresh();setInterval(refresh,2000);refreshGoogleUsage();setInterval(refreshGoogleUsage,30000);
  }catch(e){error(e.message);return;}
  try{providerSettings(await api('/api/geocode/settings'));searchFeedback();}
  catch(e){searchFeedback(e.message,true);$('#geocode-status').textContent=e.message;}
}
initialize();
