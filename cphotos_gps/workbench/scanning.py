"""Explicit scan with a disk-backed inventory and honest two-phase progress."""
import json
import sqlite3
import tempfile
import time
from dataclasses import asdict
from contextlib import closing
from pathlib import Path

from ..db import InventoryRecord
from ..indexer import MediaIndexer, ScanCancelled


def run_scan(store, roots, cancel, emit, exiftool=None):
    started = time.monotonic()
    status = dict(state='running',phase='enumerating',enumerated=0,processed=0,
                  total=None,metadata=0,skipped_unchanged=0,errors=0,
                  eta_seconds=None,elapsed_seconds=0,root_label='',last_path='')
    def publish(**changes):
        status.update(changes)
        status['elapsed_seconds'] = round(time.monotonic()-started,1)
        emit(dict(status))
    publish()
    try:
        # Only metadata/stat records, not photos, enter this disposable local spool.
        with tempfile.TemporaryDirectory(prefix='scan-list-',dir=store.directory) as temp:
            with closing(sqlite3.connect(str(Path(temp)/'inventory.sqlite3'))) as spool:
                spool.execute('CREATE TABLE records(root_id INTEGER,payload TEXT)')
                spool.execute('CREATE INDEX record_root ON records(root_id)')
                listed = 0
                last_emit = 0
                for root in roots:
                    path = store.reconcile_root_for_scan(root['id'])
                    publish(root_label=root['label'],last_path='')
                    for record in MediaIndexer._walk(path,cancel):
                        spool.execute('INSERT INTO records VALUES(?,?)',(root['id'],json.dumps(asdict(record))))
                        listed += 1
                        if listed%250==0:
                            spool.commit()
                        if time.monotonic()-last_emit >= .25:
                            publish(enumerated=listed,last_path=record.relative_path)
                            last_emit = time.monotonic()
                spool.commit()
                if cancel.is_set():
                    raise ScanCancelled
                publish(phase='indexing',enumerated=listed,total=listed,last_path='')
                processing_started = time.monotonic()
                completed = metadata = skipped = errors = 0
                for root in roots:
                    if cancel.is_set():
                        raise ScanCancelled
                    store.check_root(root['id'])
                    def update(progress):
                        done = completed+progress.enumerated
                        elapsed = time.monotonic()-processing_started
                        eta = round((listed-done)*elapsed/done) if done and elapsed>=2 else None
                        publish(processed=done,metadata=metadata+progress.metadata,
                            skipped_unchanged=skipped+progress.skipped_unchanged,errors=errors+progress.errors,
                            eta_seconds=0 if done==listed else eta,root_label=root['label'],last_path=progress.last_path or '')
                    class ListedIndexer(MediaIndexer):
                        def _walk(self, path, event):
                            for row in spool.execute('SELECT payload FROM records WHERE root_id=?',(root['id'],)):
                                if event.is_set():
                                    raise ScanCancelled
                                yield InventoryRecord(**json.loads(row[0]))
                    result = ListedIndexer(store.path,exiftool_path=exiftool,
                        metadata_batch_size=25,inventory_batch_size=100,progress_callback=update).scan_root(root['id'],cancel)
                    if result.state=='cancelled':
                        raise ScanCancelled
                    completed += result.enumerated
                    metadata += result.metadata
                    skipped += result.skipped_unchanged
                    errors += result.errors
                publish(state='complete',processed=listed,eta_seconds=0)
    except ScanCancelled:
        publish(state='cancelled',eta_seconds=None,message='已停止；按更新索引可繼續，未變更檔案會略過')
    except Exception as error:
        publish(state='failed',eta_seconds=None,message=str(error))
