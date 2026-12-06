const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../cphotos_gps/workbench/static/app.js'),'utf8');
function deferred(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};}
function elements(){const nodes=new Map();return selector=>{if(!nodes.has(selector))nodes.set(selector,{parentElement:{dataset:{}},dataset:{},textContent:'',disabled:false});return nodes.get(selector);};}
function folderContext(){
  const requests=[],$=elements();
  const context=vm.createContext({state:{folder:{root_id:1,folder:'旅行',label:'Photos'},load:0,
    items:[{id:1}],selected:new Set([1]),active:1,folderLoading:false,folderError:''},folderTask:null,$,
    renderGallery(){},inspector(){},api(path){const request=deferred();requests.push({path,...request});return request.promise;}});
  vm.runInContext(source.slice(source.indexOf('function loadFolder('),source.indexOf('const kindLabels=')),context);
  return {context,requests,$};
}
async function run(){
  // Keychain permission may stay pending; it must not block library readiness.
  const credentials=deferred(),intervals=[],startupNodes=elements();let libraryReady=false;
  const startup=vm.createContext({state:{providerReady:false},$:selector=>{
      const node=startupNodes(selector);node.setAttribute=()=>{};return node;
    },async api(route){
      if(route==='/api/session')return {token:'test-token',version:'test'};
      if(route==='/api/preferences')return {hide_non_gps:false};
      if(route==='/api/geocode/settings')return credentials.promise;
      throw Error('Unexpected startup request');
    },initImmich(){},page(){},searchBusy(){},searchFeedback(){},error(){throw Error('Library startup unexpectedly failed');},
    async refresh(){libraryReady=true;},refreshGoogleUsage(){},
    setInterval(callback,delay){intervals.push(delay);},providerSettings(){startup.state.providerReady=true;}});
  vm.runInContext(source.slice(source.indexOf('async function initialize(){'),source.lastIndexOf('initialize();')),startup);
  const initializing=startup.initialize();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(libraryReady,true);assert.deepEqual(intervals,[2000,30000]);
  assert.equal(startup.state.providerReady,false,'only search waits for credential permission');
  credentials.resolve({configured:true});await initializing;assert.equal(startup.state.providerReady,true);

  // Polls/submission refreshes must share one slow request and release it on failure.
  const gate=deferred();let statusCalls=0,folderCalls=0,mediaCalls=0,feedback='';
  const catalog=deferred(),media=deferred(),$=elements();
  const ctx=vm.createContext({state:{epoch:0,page:'manual'},refreshTask:null,$,
    api(){statusCalls++;return gate.promise;},inventorySummary(){},scanProgress(){},controls(){},
    loadFolders(){folderCalls++;return catalog.promise;},loadFolder(){mediaCalls++;return media.promise;},
    error(message){feedback=message;}});
  vm.runInContext(source.slice(source.indexOf('function refresh('),source.indexOf('function page(')),ctx);
  const first=ctx.refresh();assert.equal(ctx.refresh(),first);assert.equal(statusCalls,1);
  gate.resolve({epoch:1,roots:[],saving:{}});await new Promise(resolve=>setImmediate(resolve));
  assert.equal(folderCalls,1);assert.equal(mediaCalls,1,'open album starts before slow catalog resolves');
  assert.equal(ctx.state.epoch,0,'failed/incomplete refresh is not marked current');
  media.reject(Error('照片暫時無法載入'));catalog.resolve();await first;
  assert.equal(ctx.state.epoch,0);assert.equal(ctx.state.connected,true,'a gallery error is not a lost server connection');
  assert.equal(feedback,'照片暫時無法載入');
  ctx.api=async()=>({epoch:1,roots:[],saving:{}});ctx.loadFolders=ctx.loadFolder=async()=>{};
  await ctx.refresh();assert.equal(ctx.state.epoch,1,'failed refresh can retry');

  // A heartbeat must not cancel the same album the user has just opened.
  let {context,requests}=folderContext();
  const album=context.loadFolder();assert.equal(context.loadFolder(),album);assert.equal(requests.length,1);
  assert.equal(context.state.items.length,1,'background loading preserves displayed photos');
  assert.equal(context.state.selected.size,1);
  requests[0].resolve([{id:1},{id:2}]);await album;
  assert.equal(context.state.items.length,2);assert.equal(context.state.selected.size,1);
  assert.equal(context.state.folderLoading,false);

  // An older response/error must never replace or poison the newly opened album.
  ({context,requests}=folderContext());const old=context.loadFolder();
  context.state.load++;context.state.folder={root_id:2,folder:'新相簿',label:'Other'};
  const current=context.loadFolder();requests[1].resolve([{id:20}]);await current;
  requests[0].resolve([{id:10}]);await old;
  assert.deepEqual(Array.from(context.state.items,p=>p.id),[20]);
  assert.equal(context.state.folderLoading,false);

  // A failed current load stops the spinner and can be retried successfully.
  ({context,requests}=folderContext());const failed=context.loadFolder();
  requests[0].reject(Error('來源暫時無法讀取'));await assert.rejects(failed,/來源暫時無法讀取/);
  assert.equal(context.state.folderLoading,false);assert.equal(context.state.folderError,'來源暫時無法讀取');
  const retry=context.loadFolder();requests[1].resolve([{id:1}]);await retry;
  assert.equal(context.state.folderError,'');assert.equal(context.state.folderLoading,false);
  console.log('Slow refresh coalescing, album priority, navigation races, selection preservation and retry passed');
}
run().catch(error=>{console.error(error);process.exitCode=1;});
