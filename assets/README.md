# 品牌圖示

可編輯來源：`cphotos_gps/workbench/static/brand.svg`。藍色相片框搭配薄荷綠定位點，代表相片 GPS 整理。

`app-icon.png`（1024 px）、`app-icon.icns`（macOS）與 `app-icon.ico`（Windows）由同一份 SVG 匯出。安裝 Pillow 與 librsvg 的 `rsvg-convert` 後執行：

```sh
python tools/build_icons.py
```

一般桌面建置直接使用已提交的圖示，不必安裝 SVG 轉換工具。
