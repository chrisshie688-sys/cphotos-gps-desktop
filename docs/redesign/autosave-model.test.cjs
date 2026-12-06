const {test} = require('node:test');
const assert = require('node:assert/strict');
const Model = require('./autosave-model.js');
const A = {name: '哈修塔特'}, B = {name: '京都'}, C = {name: '東京'};
function storage() { const data = new Map(); return {getItem: k => data.get(k) ?? null, setItem: (k,v) => data.set(k,v)}; }
function finish(m) { for (let i=0; m.remaining() && i<1000; i++) m.step(); assert.equal(m.remaining(), 0); }
test('submit is persistent; latest pending edit wins; duplicate submit is a no-op', () => {
  const s=storage(), m=new Model(s);
  m.submit([[1,A],[2,A]]); m.submit([[1,B]]); m.submit([[1,B]]);
  assert.equal(m.data.revision, 3);
  const resumed=new Model(s); finish(resumed);
  assert.deepEqual(resumed.location(1,null),B);
  assert.equal(resumed.data.completed,2);
});
test('edit during write preserves in-flight snapshot and latest follow-up', () => {
  const m=new Model(storage()); m.submit([[1,A]]); m.step();
  m.submit([[1,B]]); m.submit([[1,C]]);
  assert.deepEqual(m.data.flight.location,A);
  finish(m); assert.deepEqual(m.location(1,null),C);
  assert.equal(m.data.completed,2);
});
test('reopen after every processing phase resumes without replaying completed items', () => {
  const s=storage(); let m=new Model(s); m.submit([[1,A],[2,B]]);
  for (let i=0;i<6;i++) { m.step(); m=new Model(s); }
  assert.equal(m.data.completed,2); assert.equal(m.remaining(),0);
  m.step(); assert.equal(m.data.completed,2);
});
test('offline accepts durable modifications and continues after reconnect', () => {
  const s=storage(); let m=new Model(s); m.setOffline(true); m.submit([[1,A]]);
  assert.equal(m.step(),false); m=new Model(s); assert.equal(m.remaining(),1);
  m.setOffline(false); finish(m);
});
test('failed persistence never acknowledges or advances an edit', () => {
  const s=storage(),m=new Model(s); m.submit([[1,A]]); const before=JSON.stringify(m.data);
  s.setItem=()=>{throw new Error('disk full');};
  assert.throws(()=>m.submit([[1,B]]),/disk full/);
  assert.throws(()=>m.step(),/disk full/);
  assert.equal(JSON.stringify(m.data),before);
});
test('corrupt or unsupported saved state is not silently reset', () => {
  const s=storage(); s.setItem('cphotos-gps-design-autosave-v1','broken');
  assert.throws(()=>new Model(s));
  s.setItem('cphotos-gps-design-autosave-v1',JSON.stringify({version:8}));
  assert.throws(()=>new Model(s));
});
