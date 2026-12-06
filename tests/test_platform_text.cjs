const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const PlatformText=require('../cphotos_gps/workbench/static/platform.js');
const keys=Object.keys(PlatformText.words.mac).sort();
for(const name of ['windows','linux'])assert.deepEqual(Object.keys(PlatformText.words[name]).sort(),keys,`${name} defines every platform word`);
assert.equal(PlatformText.of('windows').fileManager,'檔案總管');
assert.equal(PlatformText.of('windows').credentialStore,'Windows 認證管理員');
assert.equal(PlatformText.of('windows').applyShortcut,'Ctrl+Enter');
assert.equal(PlatformText.of('mac').applyShortcut,'⌘↩');
assert.equal(PlatformText.of('unknown'),PlatformText.words.mac,'an unmarked page keeps the macOS words');
for(const word of Object.values(PlatformText.words.windows))assert.doesNotMatch(word,/Finder|鑰匙圈|macOS|⌘/);
// Static text that names a platform word must use data-platform-text, not a fixed Mac word.
const static_=path.join(__dirname,'../cphotos_gps/workbench/static');
const html=fs.readFileSync(path.join(static_,'index.html'),'utf8');
assert.ok(html.indexOf('/platform.js')<html.indexOf('/app.js')&&html.indexOf('/platform.js')<html.indexOf('/immich.js'),'platform words load first');
const marked=html.replace(/<span data-platform-text="[^"]+">[^<]*<\/span>/g,'');
for(const file of ['app.js','immich.js','folders.js','gallery.js','map.js']){
  const text=fs.readFileSync(path.join(static_,file),'utf8');
  assert.doesNotMatch(text,/Finder|鑰匙圈|macOS|⌘/,`${file} must take platform words from PlatformText`);
}
assert.doesNotMatch(marked,/Finder|鑰匙圈|macOS|⌘/,'index.html must mark platform words');
// apply() fills marked elements from the current platform.
const elements=[{dataset:{platformText:'credentialStore'},textContent:'鑰匙圈'},{dataset:{platformText:'missing'},textContent:'keep'}];
const windows=Object.create(PlatformText);windows.current=()=>PlatformText.of('windows');
windows.apply({querySelectorAll:()=>elements});
assert.equal(elements[0].textContent,'Windows 認證管理員');assert.equal(elements[1].textContent,'keep');
console.log('Platform words for macOS, Windows and Linux passed');
