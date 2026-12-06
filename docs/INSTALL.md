# 安裝與使用 CPhotos GPS

這份文件寫給一般使用者。你不需要會寫程式。

## 1. 這是什麼、會改什麼

CPhotos GPS 是一個桌面 App。它替沒有位置的 JPEG 照片補上 GPS 位置。GPS 是照片檔裡記錄拍攝地點的經緯度。

- App 只會改 JPEG 照片的 GPS。其他檔案不會被改。
- 寫入無法復原。寫入後，原本的位置資料就不在了。
- **使用前請先備份你的照片。**
- App 寫入前會先備份該張照片。寫入後它會讀回檢查。檢查失敗時，它會還原原檔。這只是額外的保護，不能代替你自己的備份。

## 2. 系統需求

| 項目 | 需求 |
|---|---|
| Mac | Apple Silicon（M1 以後），macOS 11 以上 |
| Windows | Windows 10 或 11，64 位元 |
| Windows 另需 | Microsoft WebView2 Runtime（Windows 11 和多數 Windows 10 已內建） |
| ffmpeg | 選用。有它才能顯示影片縮圖 |
| 網路 | 搜尋地點和顯示地圖時需要 |

你不需要另外安裝 Python 或 ExifTool。安裝包已經內附。

不是 Apple Silicon 的 Mac（例如 Intel Mac）沒有安裝包。請看第 10 節。

## 3. 下載與核對

1. 打開 [Releases 頁面](https://github.com/chrisshie688-sys/cphotos-gps-desktop/releases)。
2. 選最新的版本。這些版本標示為「Pre-release」（預覽版）。
3. 下載你的電腦需要的 ZIP 檔。
   - Mac：`CPhotos-GPS-v<版本>-Mac.zip`
   - Windows：`CPhotos-GPS-v<版本>-PC.zip`
4. 同一頁也下載 `SHA256SUMS.txt`。它列出每個 ZIP 檔的校驗碼。

接著核對檔案。核對可以確認檔案下載完整，也沒有被改過。

**Mac：** 打開「終端機」。執行下面的指令。把檔名換成你下載的檔名。

```sh
shasum -a 256 CPhotos-GPS-v<版本>-Mac.zip
```

**Windows：** 打開 PowerShell。執行下面的指令。

```powershell
Get-FileHash CPhotos-GPS-v<版本>-PC.zip
```

把輸出的一長串字元，和 `SHA256SUMS.txt` 裡同一個檔名那一行比對。兩者必須完全相同。不同時，請重新下載。

## 4. Mac 安裝

1. 雙擊 ZIP 檔解壓縮。ZIP 裡除了 App，還有 `LICENSE.txt`（授權）和 `INSTALL.md`（這份說明）。
2. 把 `CPhotos GPS.app` 拖到「應用程式」資料夾。
3. 雙擊開啟。

App 沒有經過 Apple 公證（Apple 的線上安全檢查）。第一次開啟時，macOS 會擋下它。這是正常的。請照下面的步驟操作。

**macOS 15 以後：**

1. 雙擊 App。看到被擋的訊息時，按「完成」。
2. 打開「系統設定」，進入「隱私權與安全性」。
3. 往下找到關於 CPhotos GPS 的訊息。按「強制打開」。
4. 輸入你的 Mac 密碼確認。

**較舊的 macOS：** 在 App 上按右鍵，選「打開」。再按一次「打開」。

**進階做法（終端機）：**

```sh
xattr -dr com.apple.quarantine "/Applications/CPhotos GPS.app"
```

這個指令會移除 App 上的「隔離」標記。macOS 對每個從網路下載的檔案加上這個標記。有了標記，系統才會擋住未公證的 App。只對你信任的 App 使用這個指令。

**照片放在 NAS 時：** macOS 可能問你是否允許 CPhotos GPS 尋找區域網路上的裝置。請按「允許」。不允許的話，App 連不到 NAS 上的照片。之後要改，到「系統設定 → 隱私權與安全性 → 區域網路」。

## 5. Windows 安裝

1. 在 ZIP 檔上按右鍵，選「全部解壓縮」。
2. 解壓縮後，你會得到一個 `CPhotos GPS` 資料夾，和旁邊的 `LICENSE.txt`、`INSTALL.md`。請保留整個 `CPhotos GPS` 資料夾。
3. **不要只複製 `CPhotos GPS.exe`。** 它需要同一層的 `_internal` 資料夾。少了它，App 打不開。
4. 把整個資料夾放在你想放的位置。例如 `C:\Users\你的名字\CPhotos GPS`。
5. 雙擊 `CPhotos GPS.exe`。

App 沒有簽章。第一次開啟時，Windows SmartScreen 可能顯示「Windows 已保護您的電腦」。請按「其他資訊」。再按「仍要執行」。

**確認 WebView2：** WebView2 是 Windows 顯示 App 視窗用的元件。App 開啟視窗前會先檢查它。

如果電腦沒有 WebView2，會出現一個對話框。內容是「這台電腦缺少 Microsoft Edge WebView2 執行階段，CPhotos GPS 無法開啟視窗。」，並附下載網址。

- 按「確定」：App 改用預設瀏覽器開啟介面。接著會出現第二個對話框，顯示網址。**使用期間請保留這個對話框。** 按它的「確定」會結束 App。
- 按「取消」：結束 App。

要用正常的視窗，請安裝 WebView2。安裝方式：

1. 到 <https://developer.microsoft.com/microsoft-edge/webview2/>。
2. 下載「Evergreen Standalone Installer」（x64）。
3. 執行安裝程式。
4. 重新開啟 CPhotos GPS。

## 6. 第一次使用

1. 開啟 App。
2. 按「加入資料夾」。或把照片資料夾拖進視窗。可以加入多個。
3. 加入只是登記資料夾。App 此時不會掃描。
4. 全部加入後，按一次「更新索引」。App 這時才讀取照片，建立索引。索引是照片清單，記錄每張照片的拍攝時間和有沒有位置。
5. 索引完成後，「總覽」會顯示每個資料夾缺位置的張數。

之後有兩種補位置的方法。

**自動補位置：** App 看每張缺位置照片的拍攝時間。它在同一天裡，找時間最近的有位置照片（例如手機拍的照片）。它借用那個位置。你先設定前後幾小時的範圍，再預覽結果，確認後套用。

**手動補位置：**

1. 在左側選一個資料夾。
2. 選要補位置的照片。可以點選、框選，或用日期列選整天。
3. 搜尋地點，或在地圖上點選位置。
4. 按主按鈕「套用到 N 張」。Mac 的快速鍵是 ⌘↩。Windows 是 Ctrl+Enter。

按下套用後，App 會自動開始寫入照片。寫入進度顯示在視窗底部。App 沒有草稿或隊列。關掉 App 後，下次開啟會接續未完成的寫入。

**照片資料夾和索引不會被搬動。** 照片留在原處。

**資料存放位置：** 索引、縮圖和設定存在下面的資料夾。

- Mac：`~/Library/Application Support/CPhotos GPS`
- Windows：`%LOCALAPPDATA%\CPhotos GPS`

資料夾裡沒有你的照片。

**重設：** 先關閉 App。再刪掉上面的資料夾。下次開啟，App 會像第一次使用一樣。重設不會改動照片。重設會清掉索引、來源清單和 Immich 設定。Google 和 Immich 的金鑰存在系統憑證庫，要另外刪除（見第 9 節）。

## 7. 選用功能

### Google 地點搜尋

App 預設用免費的 OpenStreetMap 搜尋地點。你也可以改用 Google。

1. 你需要自己的 Google Maps Platform API 金鑰。API 金鑰是 Google 給你的一串密碼。
2. 在 Google Cloud 啟用 Geocoding API。這項服務需要帳單帳戶。
3. 在 App 側欄底部點「設定」，進入「地點搜尋」。貼上金鑰。

金鑰存在系統憑證庫。App 不會顯示或記錄它。每次按「搜尋」才會送出一個 Google 請求。Google 依用量收費。App 有本機用量計數，預設上限是每月 9,000 次。這個計數只是估計，不是 Google 的帳單。

### Immich 同步

Immich 是一套自架的照片管理服務。如果你用它，可以把寫入的位置同步過去。

1. 在 Immich 建立 API 金鑰。只需要 `asset.read`、`asset.update`、`user.read` 三個權限。
2. 在 App 左側開啟「Immich 同步」。填入伺服器網址和金鑰。
3. 設定每個照片資料夾在 Immich 裡的完整路徑。
4. 測試連線。按「比對待同步照片」。確認結果後，按「同步 N 筆位置到 Immich」。

需要 Immich 3.2 以上。同步會修改 Immich 上的照片資料。請先確認要同步的照片。細節見 [WORKBENCH.md](https://github.com/chrisshie688-sys/cphotos-gps-desktop/blob/main/docs/WORKBENCH.md)。

### ffmpeg（影片縮圖）

ffmpeg 是一個免費的影片處理工具。有它，App 才能為影片產生縮圖。沒有它，影片仍能列出，只是沒有縮圖。

App 依序在三個地方找 ffmpeg：App 旁邊（`CPhotos GPS.exe` 所在的資料夾）、系統路徑（PATH）、Homebrew 資料夾（`/opt/homebrew/bin` 和 `/usr/local/bin`）。

- Mac：用 Homebrew 安裝。指令是 `brew install ffmpeg`。
- Windows：從 <https://ffmpeg.org/download.html> 下載。把 `ffmpeg.exe` 放在 `CPhotos GPS.exe` 旁邊，或把它的資料夾加入 PATH。

Mac 的影片縮圖主要由系統的 Quick Look 產生。ffmpeg 是備用方式。

## 8. 疑難排解

**系統擋住 App。**
Mac 請看第 4 節。Windows 請看第 5 節。

**視窗是空白的。**
先關閉 App，再重開一次。Windows 請確認已安裝 WebView2（第 5 節）。仍然空白時，請回報問題，並附上你的系統版本。

**資料夾選擇器打不開。**
App 會提示你按「輸入路徑」。按它，貼上照片資料夾的完整路徑，再按「加入」。

**加入整個磁碟後，索引停住。**
你可以加入外接磁碟的根目錄（例如 `E:\`）和網路共用資料夾（例如 `\\NAS\photos`）。系統磁碟和 `/` 不能加入。App 會略過資源回收筒和系統索引資料夾。但整個磁碟裡還有其他讀不到的資料夾（例如 `WindowsApps`）。遇到這種資料夾，索引會停住。請改為加入存放照片的資料夾，不要加入整個磁碟。

**寫入暫停：檔案設為唯讀。**
畫面顯示「檔案設為唯讀」。請在檔案的「內容」取消勾選「唯讀」。App 每 30 秒自動重試，之後會自動繼續。

**寫入暫停：檔案正被其他程式使用。**
畫面顯示「檔案正被其他程式使用」。請關閉正在預覽或開啟這張照片的程式。例如檔案總管的預覽窗格、相片 App、OneDrive 同步。App 每 30 秒自動重試，之後會自動繼續。

**NAS 資料夾的寫入暫停。**
畫面頂端會說明原因。最常見的原因是：你登入 NAS 的帳號對該資料夾只有讀取權限。請到 NAS 管理介面，給這個帳號該資料夾的寫入權限。App 每 30 秒自動重試。你也可以按「重試」。權限開放後，寫入會自動繼續。

**NAS 資料夾顯示未連線。**
確認 NAS 已開機，也已掛載到電腦上。Mac 要確認第 4 節的「區域網路」權限已允許。

**影片無法播放。**
Windows 內建播放器可能無法播放 HEVC 格式的 .MOV 影片。這是播放器的限制。App 會在這時顯示提示。影片本身沒有損壞。你可以用其他播放器開啟原檔。

**路徑太長（Windows）。**
Windows 的路徑超過 260 個字元時，寫入可能失敗。請把照片資料夾移到路徑較短的位置。

## 9. 更新與解除安裝

**更新：**

1. 到 Releases 頁面下載新版 ZIP，並核對。
2. 關閉 App。
3. 用新版取代舊版。Mac 取代「應用程式」裡的 App。Windows 刪掉舊的整個資料夾，再放新的整個資料夾。

資料資料夾不用動。索引和設定會保留。

**解除安裝：**

1. 關閉 App。
2. 刪除 App。Mac 是 `CPhotos GPS.app`。Windows 是整個 `CPhotos GPS` 資料夾。
3. 刪除資料資料夾（第 6 節的位置）。
4. 刪除金鑰（若你設定過）。
   - Mac：打開「鑰匙圈存取」。搜尋 `CPhotos GPS`。刪除找到的項目。
   - Windows：打開「控制台」的「認證管理員」，進入「Windows 認證」。刪除名稱含 `CPhotos GPS` 的項目。

解除安裝不會動你的照片。已寫入照片的位置會保留。

## 10. Intel Mac 或其他電腦

Intel Mac、Linux 和 Windows on ARM 沒有安裝包。你可以從原始碼建置。最簡單的做法是請 AI 寫程式助理（例如 Claude Code 或 Codex）幫你做。

1. 下載或複製這個專案的原始碼。
2. 在該資料夾開啟你的 AI 助理。
3. 告訴它：「請讀 AGENTS.md，幫我在這台電腦安裝並建置 CPhotos GPS。」

助理會依 [AGENTS.md](https://github.com/chrisshie688-sys/cphotos-gps-desktop/blob/main/AGENTS.md) 的步驟操作。它在動你的照片之前，必須先問你。
