"""Durable, conservative local request budget; never a Google billing total."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

FREE_MONTHLY_CAP = 10_000  # Geocoding SKU, global PAYG price list, checked 2026-09-30.
DEFAULT_MONTHLY_LIMIT = 9_000
BILLING_ZONE = 'America/Los_Angeles'


class GeocodeUsage:
    def __init__(self, path, *, clock=None):
        self.path = Path(path)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.zone = ZoneInfo(BILLING_ZONE)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS settings(
                    id INTEGER PRIMARY KEY CHECK(id=1), monthly_limit INTEGER NOT NULL,
                    started_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS months(
                    period TEXT PRIMARY KEY, attempts INTEGER NOT NULL CHECK(attempts>=0));
            ''')
            db.execute('INSERT OR IGNORE INTO settings VALUES(1,?,?)',
                       (DEFAULT_MONTHLY_LIMIT, self.clock().isoformat()))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def period(self):
        now = self.clock().astimezone(self.zone)
        month, year = (1, now.year + 1) if now.month == 12 else (now.month + 1, now.year)
        reset = datetime(year, month, 1, tzinfo=self.zone)
        return now.strftime('%Y-%m'), reset.isoformat()

    def _snapshot(self, db):
        period, reset = self.period()
        settings = db.execute('SELECT * FROM settings WHERE id=1').fetchone()
        row = db.execute('SELECT attempts FROM months WHERE period=?', (period,)).fetchone()
        used = row['attempts'] if row else 0
        limit = settings['monthly_limit']
        return {'period': period, 'used': used, 'limit': limit,
                'remaining': max(0, limit-used), 'blocked': used >= limit,
                'warning': used >= limit * .8, 'resets_at': reset,
                'timezone': BILLING_ZONE, 'started_at': settings['started_at'],
                'free_cap': FREE_MONTHLY_CAP, 'scope': 'local',
                'pricing_checked': '2026-09-30'}

    def snapshot(self):
        with self.connect() as db:
            db.execute('BEGIN')
            return self._snapshot(db)

    def set_limit(self, value):
        if type(value) is not int or not 1 <= value <= FREE_MONTHLY_CAP:
            raise ValueError('每月本機上限需為 1 到 10,000 的整數')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE settings SET monthly_limit=? WHERE id=1', (value,))
            return self._snapshot(db)

    def reserve(self):
        # Commit BEFORE dispatch. Timeouts/crashes stay counted: never undercount a
        # request that Google might have processed. A failed commit prevents dispatch.
        # BEGIN IMMEDIATE prevents parallel requests from consuming the last slot twice.
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            info = self._snapshot(db)
            if info['blocked']:
                raise ValueError(f'已達本月本機 Google 搜尋上限（{info["limit"]:,} 次），已停止送出請求。可至設定改用免費搜尋。')
            db.execute('INSERT INTO months VALUES(?,1) ON CONFLICT(period) DO UPDATE SET attempts=attempts+1',
                       (info['period'],))
