"""Optional user supplied Google Geocoding key and address search.

The key stays in the operating system credential store; web clients receive
only a configured flag. Requests are made only after an explicit search.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
from .network import https_urlopen

SERVICE = 'CPhotos GPS Google Geocoding'
ACCOUNT = 'local-user'


class GoogleGeocoder:
    def __init__(self, credentials=None, opener=None, *, usage=None, settings_path=None):
        self.settings_path = Path(settings_path) if settings_path else None
        self._configured_hint = None
        self.usage = usage
        self.credentials = credentials
        self.opener = opener or https_urlopen

    def _credentials(self):
        if self.credentials is not None:
            return self.credentials
        try:
            import keyring
        except ImportError as exc:
            raise ValueError('系統憑證庫不可用；請重新安裝完整桌面版本') from exc
        return keyring

    def key(self):
        try:
            return self._credentials().get_password(SERVICE, ACCOUNT)
        except Exception as exc:
            raise ValueError('無法讀取系統憑證庫中的 Google 金鑰') from exc

    def configured(self):
        return bool(self.key())

    def settings(self):
        # Startup must never query Keychain: macOS may display a modal prompt.
        hint = self._configured_hint
        if hint is None and self.settings_path:
            try:
                value = json.loads(self.settings_path.read_text())
                hint = value.get('configured')
                if type(hint) is not bool:
                    hint = None
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        if hint is None and sys.platform == 'win32':
            # Windows Credential Manager reads silently, so a missing hint
            # (first start, or a key saved by an older version) is resolved now.
            try:
                return self._remember_settings(bool(self.key()))
            except ValueError:
                pass  # The store is unavailable: offer the reconnect button.
            except OSError:
                hint = self._configured_hint  # Known now; only the hint file failed.
        return {'provider': 'google' if hint else 'free', 'configured': bool(hint),
                'needs_reconnect': hint is None}

    def _remember_settings(self, configured):
        self._configured_hint = configured
        if self.settings_path:
            temporary = self.settings_path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'configured': configured}))
            temporary.replace(self.settings_path)
        return self.settings()

    def reconnect(self):
        return self._remember_settings(bool(self.key()))


    def save(self, value):
        value = str(value).strip()
        if not value or len(value) > 256 or not value.startswith('AIza'):
            raise ValueError('請輸入有效的 Google Maps Platform API 金鑰')
        try:
            self._credentials().set_password(SERVICE, ACCOUNT, value)
        except Exception as exc:
            raise ValueError('無法儲存到系統憑證庫') from exc
        return self._remember_settings(True)

    def remove(self):
        try:
            credentials = self._credentials()
            if credentials.get_password(SERVICE, ACCOUNT):
                credentials.delete_password(SERVICE, ACCOUNT)
        except Exception as exc:
            raise ValueError('無法從系統憑證庫移除 Google 金鑰') from exc
        return self._remember_settings(False)

    def search(self, query):
        query = str(query).strip()
        if not 1 <= len(query) <= 300:
            raise ValueError('請輸入 1 到 300 字的地點或地址')
        key = self.key()
        if not key:
            raise ValueError('尚未設定 Google API 金鑰')
        address = urllib.parse.quote(query, safe='')
        url = f'https://geocode.googleapis.com/v4/geocode/address/{address}?languageCode=zh-TW&regionCode=tw'
        request = urllib.request.Request(url, headers={
            'X-Goog-Api-Key': key,
            'X-Goog-FieldMask': 'results.formattedAddress,results.location,results.granularity,results.placeId',
        })
        if self.usage is None:
            raise ValueError('Google 用量紀錄尚未初始化，已停止搜尋')
        self.usage.reserve()
        try:
            with self.opener(request, timeout=12) as response:
                data = json.load(response)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise ValueError('Google 拒絕此金鑰；請確認已啟用 Geocoding API、帳單與金鑰限制') from exc
            if exc.code == 429:
                raise ValueError('Google 搜尋配額已用完；請稍後再試或移除金鑰使用免費搜尋') from exc
            raise ValueError(f'Google 搜尋失敗（HTTP {exc.code}）') from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ValueError('無法連接 Google 地點搜尋；請檢查網路') from exc
        if not isinstance(data, dict):
            raise ValueError('Google 地點搜尋回應格式異常')
        results = []
        for row in data.get('results', [])[:5]:
            loc = row.get('location') or {}
            lat, lon = loc.get('latitude'), loc.get('longitude')
            if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            results.append({'latitude': lat, 'longitude': lon,
                            'label': row.get('formattedAddress') or query,
                            'granularity': row.get('granularity') or '',
                            'place_id': row.get('placeId') or ''})
        return {'provider': 'google', 'results': results}
