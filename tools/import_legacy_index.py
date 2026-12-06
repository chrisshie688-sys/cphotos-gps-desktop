"""Operator-only, one-time index migration. Never imports write queues or scans photos."""
import argparse
import json
import sqlite3
import tempfile
import uuid
from contextlib import closing
from pathlib import Path

from cphotos_gps.workbench.store import Store, source_identity
from cphotos_gps.workbench.writer import InstanceLock


def migrate(source, destination):
    source=Path(source).resolve(strict=True)
    destination=Path(destination).resolve()
    if source==destination/'workbench.sqlite3':
        raise ValueError('Source and destination must differ')
    destination.mkdir(parents=True,exist_ok=True)
    with InstanceLock(destination/'instance.lock'):
        old=sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)
        old.row_factory=sqlite3.Row
        try:
            old.execute('BEGIN')
            if old.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise ValueError('Legacy database integrity check failed')
            roots=[dict(r) for r in old.execute('SELECT * FROM root')]
            if not roots or any(r['status']!='complete' for r in roots):
                raise ValueError('Legacy index must be complete')
            identities=[]
            for root in roots:
                path=Path(root['path']).resolve(strict=True)
                if not path.is_dir() or path==Path(path.anchor):
                    raise ValueError('Invalid photo root')
                root['path']=str(path)
                identities.append((root['id'],*source_identity(path.stat())))
            with tempfile.TemporaryDirectory(prefix='index-import-',dir=destination) as temporary:
                staging=Store(temporary)
                with staging.connect() as db:
                    root_columns=[r[1] for r in db.execute('PRAGMA table_info(root)')]
                    media_columns=[r[1] for r in db.execute('PRAGMA table_info(media_index)')]
                    old_columns={r[1] for r in old.execute('PRAGMA table_info(media_index)')}
                    if not set(media_columns)<=old_columns:
                        raise ValueError('Incompatible legacy index schema')
                    sql=lambda table,cols:f'INSERT INTO {table} ({",".join(cols)}) VALUES({",".join("?" for _ in cols)})'
                    db.executemany(sql('root',root_columns),[[r[c] for c in root_columns] for r in roots])
                    db.executemany('INSERT INTO wb_root VALUES(?,?,?)',identities)
                    cursor=old.execute('SELECT '+','.join(media_columns)+' FROM media_index ORDER BY id')
                    while rows:=cursor.fetchmany(2000):
                        db.executemany(sql('media_index',media_columns),[tuple(r) for r in rows])
                result=staging.summary()
                with staging.connect() as db:
                    if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                        raise ValueError('Staging integrity check failed')
                    if db.execute('PRAGMA foreign_key_check').fetchall():
                        raise ValueError('Staging foreign keys failed')
                    for table in ('manual_gps_batch','manual_gps_draft','gps_write_run','wb_desired','wb_flight','scan_run'):
                        assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]==0
                target=destination/'workbench.sqlite3'
                backup=destination/f'before-index-import-{uuid.uuid4().hex}.sqlite3'
                if target.exists():
                    with closing(sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)) as previous:
                        if previous.execute('SELECT count(*) FROM wb_desired').fetchone()[0]:
                            raise ValueError('Destination contains GPS changes; refusing replacement')
                        previous_roots={str(Path(r[0]).resolve()) for r in previous.execute('SELECT path FROM root')}
                        if not previous_roots<={r['path'] for r in roots}:
                            raise ValueError('Destination has unrelated sources; refusing replacement')
                        with closing(sqlite3.connect(backup)) as out:
                            previous.backup(out)
                # SQLite backup is a single destination transaction, not a live DB file copy.
                with closing(sqlite3.connect(staging.path)) as prepared,closing(sqlite3.connect(target)) as out:
                    prepared.backup(out)
                with closing(sqlite3.connect(target)) as check:
                    assert check.execute('PRAGMA quick_check').fetchone()[0]=='ok'
                    assert check.execute("SELECT count(*) FROM wb_desired WHERE state='pending'").fetchone()[0]==0
                return {'totals':result['totals'],'roots':[r['path'] for r in roots],
                        'backup':str(backup) if backup.exists() else None,'database':str(target),
                        'imported_write_jobs':0}
        finally:
            old.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    print(json.dumps(migrate(args.source,args.destination),ensure_ascii=False,indent=2))
