const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../cphotos_gps/workbench/static/app.js'),'utf8');
const PlatformText=require('../cphotos_gps/workbench/static/platform.js');
const nodes=new Map(),calls=[];
let platform='mac';
let renders=0;
const ctx=vm.createContext({state:{roots:[],folder:{root_id:1},thumbnailRevision:0},
  PlatformText:{current:()=>PlatformText.of(platform)},
  $(id){if(!nodes.has(id))nodes.set(id,{});return nodes.get(id);},
  renderGallery(){renders++;},inspector(){},error(){},location:{hash:'#manual'},
  async api(path,payload){calls.push({path,payload});},async refresh(){}});
vm.runInContext(source.slice(source.indexOf('function sourceLabel('),source.indexOf('function page(')),ctx);
const root={id:1,path:'/Volumes/photos',status:'complete',availability:'offline'};
ctx.updateSourceHealth({roots:[root]});
assert.equal(nodes.get('#source-recovery').hidden,false);
assert.equal(nodes.get('#source-recovery-title').textContent,'來源未連接');
assert.equal(nodes.get('#manual-scan').disabled,true);
assert.match(nodes.get('#source-recovery-message').textContent,/Finder/);
platform='windows';ctx.sourceRecovery();
assert.match(nodes.get('#source-recovery-message').textContent,/檔案總管/);
platform='mac';
ctx.updateSourceHealth({roots:[{...root,availability:'changed'}]});
assert.equal(nodes.get('#manual-scan').disabled,false);
assert.match(nodes.get('#source-recovery-message').textContent,/核對照片/);
ctx.updateSourceHealth({roots:[{...root,availability:'online'}]});
assert.equal(nodes.get('#source-recovery').hidden,true);
const revision=ctx.state.thumbnailRevision;
ctx.updateSourceHealth({roots:[{...root,availability:'online'}]});
assert.equal(ctx.state.thumbnailRevision,revision,'unchanged polls do not reload thumbnails');
assert.equal(renders,3,'source transitions retry existing thumbnails');
ctx.updateSourceHealth({roots:[{...root,availability:'online'}],scan:{state:'running'}});
assert.equal(nodes.get('#manual-scan').disabled,true);
(async()=>{
 await ctx.startIndex(1);
 assert.equal(calls[0].path,'/api/scan');
 assert.deepEqual(Array.from(calls[0].payload.root_ids),[1]);
 assert.equal(ctx.location.hash,'#library');
 await ctx.retrySources();
 assert.equal(ctx.state.thumbnailRevision,revision+1);
 assert.equal(nodes.get('#retry-sources').disabled,false);
 console.log('Offline recovery, remount guidance, scoped indexing and thumbnail retries passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
