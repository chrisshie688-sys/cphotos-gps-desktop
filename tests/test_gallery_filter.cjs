const assert=require('node:assert/strict');
const filter=require('../cphotos_gps/workbench/static/gallery.js');
const folders=require('../cphotos_gps/workbench/static/folders.js');
const fs=require('node:fs'),vm=require('node:vm');
const items=[
 {id:1,writable:1,manual_writable:1,photo_kind:'camera',has_gps:1,latitude:25.033964,longitude:121.564468,save_state:'pending',desired_latitude:1,desired_longitude:2},
 {id:2,writable:1,manual_writable:1,photo_kind:'camera',has_gps:0},
 {id:3,writable:0,manual_writable:0,photo_kind:'screenshot',has_gps:0},
 {id:4,writable:0,manual_writable:1,photo_kind:'unknown',has_gps:1},
 {id:5,writable:0,manual_writable:1,photo_kind:'download',has_gps:0}
];
const position=p=>p.has_gps?{}:null;
assert.deepEqual(filter.visible(items,'all',true,position).map(p=>p.id),[1,2]);
assert.equal(filter.visible(items,'all',false,position).length,5);
const missing=filter.visible(items,'missing',true,position);
assert.deepEqual(missing.map(p=>p.id),[2]);
assert.deepEqual([...filter.selection(new Set([1,2,3]),missing)],[2],'hidden selections must not remain in a write batch');
assert.deepEqual(filter.visible(items,'screenshot',false,position).map(p=>p.id),[3]);
assert.deepEqual([...filter.selection(new Set([3,4,5]),items)],[3,4,5],'unhidden screenshots and downloads must remain selectable');
assert.deepEqual(filter.manualTargets(items,new Set([1,2,3,4,5])).map(p=>p.id),[1,2,4,5],'manual JPEG targets include excluded images but not PNG');
assert.equal(folders.coverage({camera_count:2,gps_count:1,count:100}),50);
assert.equal(folders.coverage({camera_count:0,gps_count:0,count:100}),null);
const urls=filter.photoMap(items[0]);
assert.match(urls.embed,/q=25.033964%2C121.564468/,'map must use saved coordinates, not pending destination');
assert.ok(!urls.embed.includes('key=')&&!urls.embed.includes('geocode'));
assert.equal(filter.photoMap(items[1]),null);
assert.equal(filter.photoMap({...items[0],latitude:NaN}),null);
assert.equal(filter.photoMap({...items[0],longitude:181}),null);
assert.equal(filter.photoMap({...items[0],latitude:0,longitude:0}).point,'0.000000,0.000000');

// Exercise the actual selection handlers with more metadata than rendered tiles.
const source=fs.readFileSync(require('node:path').join(__dirname,'../cphotos_gps/workbench/static/app.js'),'utf8');
const bulk=Array.from({length:3000},(_,i)=>({...items[i%items.length],id:i+1}));
const gallery={scrollLeft:0,scrollTop:0,focus(){},setPointerCapture(){},hasPointerCapture(){return false;},
  getBoundingClientRect(){return {left:0,top:0};}};
const context=vm.createContext({state:{items:bulk,selected:new Set(),active:null,pivot:null},
  visible:()=>bulk,renderGallery(){},inspector(){},selectionDrag:null,
  geometry:()=>({cols:3,tile:100,row:120}),$:()=>gallery,
  document:{createElement:()=>({style:{},remove(){}})}});
vm.runInContext(source.slice(source.indexOf('function selectPhoto('),source.indexOf('function renderGoogleUsage(')),context);
vm.runInContext(source.slice(source.indexOf('function galleryPoint('),source.indexOf("$('#select-all').onclick=")),context);
context.selectPhoto(3,{});
assert.deepEqual([...context.state.selected],[3],'a visible screenshot must be selectable');
context.selectPhoto(5,{shiftKey:true});
assert.deepEqual([...context.state.selected],[3,4,5],'Shift selection must include excluded images');
context.selectPhoto(4,{ctrlKey:true});
assert.deepEqual([...context.state.selected],[3,5]);
context.selectAll();
assert.equal(context.state.selected.size,3000,'bulk selection includes unloaded tiles and unsupported formats');
context.state.selected.clear();
let prevented=false;
gallery.onkeydown({ctrlKey:true,key:'a',preventDefault(){prevented=true;}});
assert.ok(prevented);assert.equal(context.state.selected.size,3000);
gallery.onpointerdown({button:0,pointerType:'mouse',pointerId:1,clientX:0,clientY:0,
  target:{closest:()=>null},preventDefault(){}});
gallery.onpointermove({pointerId:1,clientX:400,clientY:120000});
assert.equal(context.state.selected.size,3000,'marquee selection covers every visible metadata row');
gallery.onpointerup({pointerId:1});
assert.equal(context.state.active,4,'marquee keeps the active photo while it remains selected');
// With several photos selected, a plain click adds or removes one; the batch is never dropped.
context.state.selected=new Set([1,2,3]);
context.selectPhoto(7,{});assert.equal(context.state.selected.size,4);
context.selectPhoto(7,{});assert.equal(context.state.selected.size,3);
// A drag that starts on a photo is a click until the pointer moves, then a marquee that adds.
const onPhoto={closest:selector=>selector.includes('[data-photo]')&&!selector.includes('[data-day]')?{}:null};
gallery.onpointerdown({button:0,pointerType:'mouse',pointerId:2,clientX:20,clientY:60,target:onPhoto,preventDefault(){throw Error('a click on a photo must stay a click');}});
gallery.onpointermove({pointerId:2,buttons:1,clientX:22,clientY:61});
assert.equal(context.state.selected.size,3,'small movement is still a click');
gallery.onpointermove({pointerId:2,buttons:1,clientX:400,clientY:1000});
assert.ok(context.state.selected.size>3&&context.state.selected.has(1),'drag from a photo adds to the batch');
gallery.onpointerup({pointerId:2});
// Photos are grouped under one header per capture day; undated photos share a group.
const days=[{id:1,capture_time_normalized:'2024-01-02T10:00:00'},{id:2,capture_time_normalized:'2024-01-02T09:00:00'},
  {id:3,capture_time_normalized:'2024-01-01T09:00:00'},{id:4}];
const layout=context.galleryLayout(days,{cols:3,tile:100,row:120});
assert.equal(JSON.stringify(layout.rows.filter(r=>r.head).map(r=>[r.day,r.start,r.end])),
  JSON.stringify([['2024-01-02',0,2],['2024-01-01',2,3],['',3,4]]));
assert.equal(layout.height,12+3*34+3*120);
assert.equal(folders.missing({camera_count:10,gps_count:4,pending_count:6}),0,'photos waiting to be written are not missing');
assert.equal(folders.missing({camera_count:10,gps_count:4}),6);
console.log('Gallery filters, excluded selection, 3000-photo bulk/marquee, batch clicks, day groups and photo maps passed');
