"""Conservative provenance labels derived from indexed evidence, never image guesses."""
from pathlib import PurePosixPath
import re

SCREEN_FOLDER = {'screenshot', 'screenshots', 'screen shots', 'screen captures', '截圖', '螢幕截圖', '螢幕快照'}
DOWNLOAD_FOLDER = {'download', 'downloads', '下載', '下載圖片', '下载', '下载图片'}
SCREEN_NAME = re.compile(r'(?:screenshot|screen[ _-]?(?:shot|capture)|螢幕快照|螢幕截圖|截圖)', re.I)
PLACEHOLDERS = {'', 'unknown', 'none', 'null', 'n/a', '0', 'unknown camera'}


def photo_kind(make, model, screenshot, path):
    parts = PurePosixPath(str(path).replace('\\', '/')).parts
    folders = {p.casefold() for p in parts[:-1]}
    if screenshot == 'yes' or folders & SCREEN_FOLDER or (parts and SCREEN_NAME.search(parts[-1])):
        return 'screenshot'
    if folders & DOWNLOAD_FOLDER:
        return 'download'
    # Both device fields are required. Missing EXIF means uncertain provenance,
    # not proof of a download; copied photos may retain camera EXIF as well.
    if all(str(value or '').strip().casefold() not in PLACEHOLDERS for value in (make, model)):
        return 'camera'
    return 'unknown'


def classification_note(kind, make=None, model=None):
    if kind == 'screenshot':
        return '截圖標記、檔名或截圖資料夾；不自動補 GPS'
    if kind == 'download':
        return '位於下載資料夾；預設不補 GPS，無法僅靠檔案確定來源'
    if kind == 'camera':
        return f'相機資訊：{str(make).strip()} · {str(model).strip()}'
    return '缺少完整相機資訊；可能是下載、轉傳或已移除 EXIF，預設不補 GPS'
