'use strict';
// Words that differ between macOS and Windows. The server marks the page with
// <html data-platform="mac|windows|linux"> before any script runs.
const PlatformText={
  words:{
    mac:{fileManager:'Finder',credentialStore:'鑰匙圈',applyShortcut:'⌘↩',
      reconnectPrompt:'請在 macOS 提示中允許或拒絕。其他功能仍可使用。',
      reconnectHint:'啟動時不讀取鑰匙圈。若曾設定金鑰，請按下方按鈕啟用。'},
    windows:{fileManager:'檔案總管',credentialStore:'Windows 認證管理員',applyShortcut:'Ctrl+Enter',
      reconnectPrompt:'正在讀取 Windows 認證管理員…',
      reconnectHint:'尚未讀取 Windows 認證管理員。若曾設定金鑰，請按下方按鈕啟用。'},
    linux:{fileManager:'檔案管理員',credentialStore:'系統憑證庫',applyShortcut:'Ctrl+Enter',
      reconnectPrompt:'若系統要求解鎖憑證庫，請允許或拒絕。其他功能仍可使用。',
      reconnectHint:'啟動時不讀取系統憑證庫。若曾設定金鑰，請按下方按鈕啟用。'}
  },
  of(name){return this.words[name]||this.words.mac;},
  current(){return this.of(typeof document==='undefined'?'':document.documentElement.dataset.platform);},
  // Static page text marks platform words with data-platform-text="<key>".
  apply(root){root.querySelectorAll('[data-platform-text]').forEach(el=>{el.textContent=this.current()[el.dataset.platformText]??el.textContent;});}
};
if(typeof module!=='undefined')module.exports=PlatformText;
else PlatformText.apply(document);
