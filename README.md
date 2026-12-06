# CPhotos GPS

<img src="assets/app-icon.png" alt="CPhotos GPS：照片與定位" width="112">

CPhotos GPS 是一個在你自己電腦上執行的桌面 App。它幫你替 JPEG 照片補上 GPS 位置。你的照片不會上傳到任何地方。App 先替照片資料夾建立索引。接著它用拍攝時間，從有位置的照片推算沒有位置的照片。你也可以在地圖上手動選位置。照片可以放在電腦、外接硬碟或 NAS 上。App 支援 Mac 和 Windows。

**English summary.** CPhotos GPS is a local-first desktop app for Mac and Windows. It indexes your photo folders and writes GPS coordinates into JPEG files. Install the packaged app from the Releases page. Or clone the source and let an AI coding agent set it up. See [AGENTS.md](AGENTS.md) for the agent instructions.

## 功能

App 分成三個區域。另有一個選用的同步功能。

- **總覽（影像資料庫）**：加入照片資料夾並建立索引。畫面顯示每個資料夾有位置和缺位置的張數。
- **自動補位置**：依拍攝時間，從最近的有位置照片推算缺位置的照片。規則不跨日。
- **手動補位置**：搜尋地點或在地圖上點選。再把位置套用到你選的照片。
- **Immich 同步（選用）**：把已寫入的位置同步到你的 Immich 伺服器。

## 下載

最新版見 [Releases 頁面](https://github.com/chrisshie688-sys/cphotos-gps-desktop/releases)。

| 你的電腦 | 下載什麼 |
|---|---|
| Mac（Apple Silicon，M1 以後） | `CPhotos-GPS-v<版本>-Mac.zip` |
| Windows 10／11（64 位元） | `CPhotos-GPS-v<版本>-PC.zip` |
| Intel Mac、Linux 或其他電腦 | 沒有安裝包。請從原始碼建置，見 [AGENTS.md](AGENTS.md)。 |

App 不需要安裝 Python 或 ExifTool。App 尚未簽章，也尚未經 Apple 公證。第一次開啟時，系統會擋一下。[INSTALL.md](docs/INSTALL.md) 會說明怎麼做。

## 文件

- [安裝與使用（給一般使用者）](docs/INSTALL.md)
- [AGENTS.md](AGENTS.md)：給 AI 寫程式助理。內容包含安裝、執行、測試、建置與改造。
- [桌面工作台技術說明](docs/WORKBENCH.md)
- [舊版 NAS 服務](docs/NAS-LEGACY.md)
- [更新紀錄 CHANGELOG](CHANGELOG.md)
- [授權 LICENSE（MIT）](LICENSE)

## 安全邊界

- App 只會修改 JPEG 的 GPS。其他格式只能瀏覽，或當作位置參考。
- 寫入照片是不可逆的操作。使用前請先備份照片。
- 掃描時，App 只讀取檔案資訊和 metadata。
- 每張照片的寫入都在交易中進行。App 先備份，再寫入，再讀回驗證。驗證失敗會還原原檔。
- App 的網頁介面只綁定 `127.0.0.1`。區域網路的其他裝置連不到它。
- 照片和檔名不會傳給地圖服務。你主動搜尋地點時，搜尋文字會送到 OpenStreetMap。設定 Google 金鑰後，搜尋文字會送到 Google。
- API 金鑰存放在系統的鑰匙圈（Mac）或認證管理員（Windows）。App 不會顯示或記錄金鑰。
- 照片、索引資料庫、縮圖和金鑰都不會放進這個倉庫。

## 開發

用 AI 助理最快。請它讀 [AGENTS.md](AGENTS.md)。要自己動手，請看同一份文件的「Setup」和「Tests」兩節。
