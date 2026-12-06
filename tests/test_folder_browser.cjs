const assert=require('node:assert/strict');
const nav=require('../cphotos_gps/workbench/static/folders.js');
const folders=[
 {root_id:1,label:'相片',folder:'.',count:1,gps_count:0},
 {root_id:1,label:'相片',folder:'2020/旅遊',count:383,gps_count:383},
 {root_id:1,label:'相片',folder:'2020/旅遊/iphone',count:443,gps_count:380},
 {root_id:1,label:'相片',folder:'2020/旅遊/空拍',count:3,gps_count:3},
 {root_id:2,label:'相片',folder:'2020/別處',count:2,gps_count:0}
];
assert.equal(nav.children(folders,null).length,2,'equal source labels stay separate');
let current={root_id:1,label:'相片',folder:'2020/旅遊'};
assert.deepEqual(nav.children(folders,current).map(f=>f.name).sort(),['iphone','空拍']);
assert.equal(nav.children(folders,{...current,folder:'2020'})[0].count,829);
assert.equal(nav.children(folders,{...current,folder:'2020'})[0].own_count,383);
assert.deepEqual(nav.children(folders,{...current,folder:'2020/旅遊/iphone'}),[]);
assert.equal(nav.parent(current).folder,'2020');
assert.equal(nav.parent(nav.parent(current)).folder,'.');
assert.equal(nav.parent(nav.parent(nav.parent(current))),null);
assert.equal(nav.children(folders,{...current,folder:'202'}) .length,0,'path segments, not prefix matches');
console.log('Folder navigation checks passed');

const mixed=nav.children([{root_id:1,label:'Mixed',folder:'.',count:100,gps_count:2,camera_count:3}],null)[0];
assert.equal(mixed.camera_count,3,'screenshots and unknown images do not dilute camera GPS coverage');
