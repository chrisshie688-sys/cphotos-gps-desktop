from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image

from cphotos_gps.db import InventoryDatabase
from cphotos_gps.exiftool import ExifToolSession, resolve_exiftool
from cphotos_gps.indexer import MediaIndexer
from cphotos_gps.workbench.matching import load_candidates, nearest_pairs
from cphotos_gps.workbench.server import Server, Workbench
from cphotos_gps.workbench.geocoding import GoogleGeocoder
from cphotos_gps.workbench.store import Store
from cphotos_gps.workbench.writer import DurableWriter, InstanceLock, digest


def fixture(base):
    source = base/'旅行照片'
    source.mkdir()
    for name,stamp in [('reference.jpg','2024:01:01 12:00:00'),('one.jpg','2024:01:01 12:15:00'),('two.jpg','2024:01:01 16:00:00')]:
        exif=Image.Exif();exif[36867]=stamp;exif[271]='Test Camera';exif[272]='Local'
        Image.new('RGB',(32,24),(80,100,120)).save(source/name,exif=exif)
    with ExifToolSession(resolve_exiftool()) as tool:
        tool.write_gps(str(source/'reference.jpg'),47.562,13.649)
    store=Store(base/'data')
    root=store.add_root(source)
    MediaIndexer(store.path).scan_root(root)
    with store.connect() as db:
        ids={r['relative_path']:r['id'] for r in db.execute('SELECT id,relative_path FROM media_index')}
    return store,source,ids


def submit(store,ids,lat=35.0,lon=135.0,request='request-0001'):
    return store.submit(request,{'ids':ids,'latitude':lat,'longitude':lon,'label':'京都'})


class WorkbenchTests(unittest.TestCase):
    def test_preview_includes_both_absolute_paths_without_changing_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory))
            app=Workbench(store.directory,start_worker=False)
            try:
                plan=app.preview(3,True)
                item=next(p for p in plan['examples'] if p['id']==ids['one.jpg'])
                self.assertEqual(item['target_path'],str(root.resolve()/'one.jpg'))
                self.assertEqual(item['anchor_path'],str(root.resolve()/'reference.jpg'))
                self.assertEqual((item['target_kind'],item['anchor_kind']),('image','image'))
                self.assertNotEqual(item['id'],item['anchor'])
                self.assertNotIn('target_path',app.plans[plan['token']]['pairs'][0])
                self.assertEqual(store.summary()['saving']['remaining'],0)
            finally:
                app.close()

    def test_real_jpeg_write_updates_gps_only_and_preserves_mtime(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));path=root/'one.jpg';mtime=path.stat().st_mtime_ns
            with ExifToolSession(resolve_exiftool()) as tool:
                before=tool.extract([str(path)])[0][0]
            submit(store,[ids['one.jpg']]);self.assertEqual(store.summary()['saving']['remaining'],1)
            DurableWriter(store).step()
            with ExifToolSession(resolve_exiftool()) as tool:
                after=tool.extract([str(path)])[0][0]
            self.assertEqual(before['ImageDataHash'],after['ImageDataHash'])
            self.assertAlmostEqual(after['GPSLatitude'],35.0)
            self.assertEqual(path.stat().st_mtime_ns,mtime)
            self.assertEqual(store.summary()['saving']['complete'],1)
            self.assertEqual(list(root.glob('.cphotos-save-*')),[])

    def test_latest_pending_and_idempotency(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));first=submit(store,[ids['one.jpg']])
            self.assertEqual(submit(store,[ids['one.jpg']]),first)
            with self.assertRaises(ValueError):submit(store,[ids['one.jpg']],lat=25)
            submit(store,[ids['one.jpg']],lat=25,request='request-0002')
            DurableWriter(store).step()
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM wb_flight').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT latitude FROM media_index WHERE id=?',(ids['one.jpg'],)).fetchone()[0],25)

    def test_invalid_batch_is_atomic_and_screenshots_are_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));before=digest(root/'one.jpg')
            with self.assertRaises(ValueError):submit(store,[ids['one.jpg'],-123])
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM wb_desired').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM wb_request').fetchone()[0],0)
                db.execute("UPDATE media_index SET screenshot_state='yes' WHERE id=?",(ids['one.jpg'],))
            with self.assertRaises(ValueError):submit(store,[ids['one.jpg']])
            self.assertEqual(digest(root/'one.jpg'),before)
            candidates=load_candidates(store)
            self.assertNotIn(ids['one.jpg'],[row['id'] for row in candidates])
            self.assertTrue(all('raw_metadata_json' not in row for row in candidates))

    def test_revision_changed_during_write_is_not_lost(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));submit(store,[ids['one.jpg']])
            def checkpoint(phase):
                if phase=='ready':submit(store,[ids['one.jpg']],lat=25,request='request-0002')
            DurableWriter(store,checkpoint=checkpoint).step()
            self.assertEqual(store.summary()['saving']['remaining'],1)
            DurableWriter(store).step()
            with store.connect() as db:self.assertEqual(db.execute('SELECT latitude FROM media_index WHERE id=?',(ids['one.jpg'],)).fetchone()[0],25)

    def test_external_change_stops_queue_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));submit(store,[ids['one.jpg'],ids['two.jpg']])
            name=min(('one.jpg','two.jpg'),key=lambda name:ids[name])
            path=root/name;path.write_bytes(path.read_bytes()+b'external change');expected=digest(path)
            DurableWriter(store).step();self.assertTrue(store.summary()['saving']['error'])
            self.assertFalse(DurableWriter(store).step());self.assertEqual(digest(path),expected)

    def test_truncated_jpeg_can_be_skipped_after_original_and_backup_match(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));path=root/'one.jpg'
            old=digest(path)
            submit(store,[ids['one.jpg'],ids['two.jpg']])
            with store.connect() as db:
                desired=dict(db.execute('SELECT * FROM wb_desired WHERE media_id=?',(ids['one.jpg'],)).fetchone())
                media=dict(db.execute('SELECT * FROM media_index WHERE id=?',(ids['one.jpg'],)).fetchone())
            with ExifToolSession(resolve_exiftool()) as tool:
                image_hash=DurableWriter.record(tool,path)['ImageDataHash']
            flight=store.claim(desired,media,old,image_hash,root.resolve())
            Path(flight['backup']).write_bytes(path.read_bytes())
            message='ExifTool 寫入暫存檔失敗；原檔未動：JPEG EOI marker not found'
            with store.connect() as db:
                db.execute("UPDATE wb_flight SET state='failed',error=? WHERE id=?",(message,flight['id']))
                db.execute("UPDATE wb_desired SET state='failed',error=? WHERE media_id=?",(message,ids['one.jpg']))
            writer=DurableWriter(store)
            self.assertFalse(writer.step())
            saving=store.summary()['saving']
            self.assertTrue(saving['can_skip'])
            self.assertEqual(saving['remaining'],1)
            flight=saving['failed_flight_id']
            self.assertEqual(digest(path),old)
            self.assertTrue(store.skip_unchanged_failed_photo(flight)['skipped'])
            self.assertEqual(store.summary()['saving']['skipped'],1)
            self.assertTrue(writer.step())
            self.assertEqual(store.summary()['saving']['complete'],1)
            self.assertEqual(digest(path),old)
            self.assertFalse(writer.step())

    def test_repaired_skipped_photo_uses_fresh_indexed_file_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));path=root/'one.jpg'
            submit(store,[ids['one.jpg']])
            with store.connect() as db:
                db.execute("UPDATE wb_desired SET state='skipped' WHERE media_id=?",(ids['one.jpg'],))
            # A separately verified repair changes the bytes; indexing captures its new stat.
            path.write_bytes(path.read_bytes()+b'repaired metadata')
            stat=path.stat()
            with store.connect() as db:
                db.execute('UPDATE media_index SET size=?,mtime_ns=? WHERE id=?',
                           (stat.st_size,stat.st_mtime_ns,ids['one.jpg']))
            submit(store,[ids['one.jpg']],request='repair-request-0002')
            self.assertTrue(DurableWriter(store).step())
            self.assertEqual(store.summary()['saving']['complete'],1)
            self.assertEqual(store.summary()['saving']['skipped'],0)
            self.assertIsNone(store.summary()['saving']['error'])

    def test_skip_refuses_changed_backup_and_non_write_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));path=root/'one.jpg'
            submit(store,[ids['one.jpg']])
            with store.connect() as db:
                desired=dict(db.execute('SELECT * FROM wb_desired WHERE media_id=?',(ids['one.jpg'],)).fetchone())
                media=dict(db.execute('SELECT * FROM media_index WHERE id=?',(ids['one.jpg'],)).fetchone())
            with ExifToolSession(resolve_exiftool()) as tool:
                image_hash=DurableWriter.record(tool,path)['ImageDataHash']
            claimed=store.claim(desired,media,digest(path),image_hash,root.resolve())
            Path(claimed['backup']).write_bytes(path.read_bytes())
            flight=claimed['id']
            with store.connect() as db:
                message='ExifTool 寫入暫存檔失敗；原檔未動：JPEG EOI marker not found'
                db.execute("UPDATE wb_flight SET state='failed',error=? WHERE id=?",(message,flight))
                db.execute("UPDATE wb_desired SET state='failed',error=? WHERE media_id=?",(message,ids['one.jpg']))
                backup=Path(db.execute('SELECT backup FROM wb_flight WHERE id=?',(flight,)).fetchone()[0])
            backup.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'已變動'):
                store.skip_unchanged_failed_photo(flight)
            with store.connect() as db:
                db.execute("UPDATE wb_flight SET error='其他錯誤' WHERE id=?",(flight,))
            with self.assertRaisesRegex(ValueError,'不可安全略過'):
                store.skip_unchanged_failed_photo(flight)

    def test_force_exit_at_every_checkpoint_resumes_without_rewriting_completed_files(self):
        driver='''import os,sys
from cphotos_gps.workbench.store import Store
from cphotos_gps.workbench.writer import DurableWriter
store=Store(sys.argv[1])
DurableWriter(store,checkpoint=lambda p: os._exit(91) if p==sys.argv[2] else None).step()
'''
        for phase in ('intent','backup','output','ready','replace','verified','cleanup','complete'):
            with self.subTest(phase=phase),tempfile.TemporaryDirectory() as directory:
                store,root,ids=fixture(Path(directory));submit(store,[ids['one.jpg']])
                completed=subprocess.run([sys.executable,'-c',driver,str(store.directory),phase],timeout=30,capture_output=True)
                self.assertEqual(completed.returncode,91,completed.stderr.decode())
                reopened=Store(store.directory);DurableWriter(reopened).step()
                self.assertIsNone(reopened.summary()['saving']['error'])
                self.assertEqual(reopened.summary()['saving']['complete'],1)
                saved=digest(root/'one.jpg');self.assertFalse(DurableWriter(reopened).step())
                self.assertEqual(digest(root/'one.jpg'),saved)
                self.assertEqual(list(root.glob('.cphotos-save-*')),[])

    @unittest.skipIf(os.name == 'nt', 'POSIX folder permissions; Windows read-only photos are tested in test_windows_support')
    def test_read_only_folder_waits_then_resumes_without_failing(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));path=root/'one.jpg';before=digest(path)
            submit(store,[ids['one.jpg'],ids['two.jpg']])
            self.assertEqual({(f['folder'],f['pending_count']) for f in store.folders()},{('.',2)})
            root.chmod(0o555)
            try:
                writer=DurableWriter(store);self.assertFalse(writer.step())
                self.assertIn('沒有寫入權限',writer.waiting)
                saving=store.summary()['saving']
                self.assertIsNone(saving['error']);self.assertEqual(saving['remaining'],2)
                self.assertEqual(digest(path),before)
                # The same photo is not hammered while the share stays read-only.
                self.assertFalse(writer.step());self.assertIn('沒有寫入權限',writer.waiting)
            finally:
                root.chmod(0o755)
            writer.retry_at=0
            self.assertTrue(writer.step());self.assertTrue(writer.step())
            self.assertEqual(store.summary()['saving']['complete'],2)
            self.assertEqual(list(root.glob('.cphotos-save-*')),[])
            self.assertEqual({(f['folder'],f['pending_count'],f['gps_count']) for f in store.folders()},{('.',0,3)})

    def test_failed_write_retries_only_while_original_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));path=root/'one.jpg'
            submit(store,[ids['one.jpg'],ids['two.jpg']])
            with store.connect() as db:
                desired=dict(db.execute('SELECT * FROM wb_desired WHERE media_id=?',(ids['one.jpg'],)).fetchone())
                media=dict(db.execute('SELECT * FROM media_index WHERE id=?',(ids['one.jpg'],)).fetchone())
            with ExifToolSession(resolve_exiftool()) as tool:
                image_hash=DurableWriter.record(tool,path)['ImageDataHash']
            flight=store.claim(desired,media,digest(path),image_hash,root.resolve())['id']
            message="[Errno 13] Permission denied: '/Volumes/photos/.cphotos-save-x.backup.jpg'"
            with store.connect() as db:
                db.execute("UPDATE wb_flight SET state='failed',error=? WHERE id=?",(message,flight))
                db.execute("UPDATE wb_desired SET state='failed',error=? WHERE media_id=?",(message,ids['one.jpg']))
            writer=DurableWriter(store);self.assertFalse(writer.step())
            saving=store.summary()['saving']
            self.assertTrue(saving['can_retry']);self.assertTrue(saving['permission'])
            self.assertFalse(saving['can_skip']);self.assertEqual(saving['failed_folder'],'.')
            original=path.read_bytes();path.write_bytes(original+b'changed')
            with self.assertRaisesRegex(ValueError,'原檔已變動'):
                store.retry_failed_write(flight)
            path.write_bytes(original)
            self.assertTrue(store.retry_failed_write(flight)['retrying'])
            with self.assertRaisesRegex(ValueError,'找不到'):
                store.retry_failed_write(flight)
            self.assertIsNone(store.summary()['saving']['error'])
            self.assertTrue(writer.step());self.assertTrue(writer.step())
            self.assertEqual(store.summary()['saving']['complete'],2)
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM wb_flight WHERE media_id=?',(ids['one.jpg'],)).fetchone()[0],1)
            self.assertEqual(list(root.glob('.cphotos-save-*')),[])

    def test_failed_write_with_offline_source_reports_offline_and_refuses_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));path=root/'one.jpg'
            submit(store,[ids['one.jpg'],ids['two.jpg']])
            with store.connect() as db:
                desired=dict(db.execute('SELECT * FROM wb_desired WHERE media_id=?',(ids['one.jpg'],)).fetchone())
                media=dict(db.execute('SELECT * FROM media_index WHERE id=?',(ids['one.jpg'],)).fetchone())
            with ExifToolSession(resolve_exiftool()) as tool:
                image_hash=DurableWriter.record(tool,path)['ImageDataHash']
            flight=store.claim(desired,media,digest(path),image_hash,root.resolve())['id']
            message="[Errno 13] Permission denied: '/Volumes/photos/.cphotos-save-x.backup.jpg'"
            with store.connect() as db:
                db.execute("UPDATE wb_flight SET state='failed',error=? WHERE id=?",(message,flight))
                db.execute("UPDATE wb_desired SET state='failed',error=? WHERE media_id=?",(message,ids['one.jpg']))
            app=Workbench(store.directory,start_worker=False)
            try:
                saving=app.status()['saving']
                self.assertEqual(saving['failed_root_id'],media['root_id'])
                self.assertFalse(saving['source_offline'])
                self.assertTrue(saving['permission'])
                renamed=root.with_name('disconnected');root.rename(renamed)
                try:
                    saving=app.status()['saving']
                    self.assertTrue(saving['source_offline'])
                    self.assertTrue(saving['can_retry']);self.assertTrue(saving['permission'])
                    with self.assertRaisesRegex(ValueError,'來源未連接，請先連接再重試'):
                        app.retry_failed(flight)
                    with store.connect() as db:
                        self.assertEqual(db.execute('SELECT state FROM wb_flight WHERE id=?',(flight,)).fetchone()[0],'failed')
                finally:
                    renamed.rename(root)
                self.assertFalse(app.status()['saving']['source_offline'])
            finally:
                app.close() if hasattr(app,'close') else None

    def test_offline_and_overlapping_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));submit(store,[ids['one.jpg']])
            renamed=root.with_name('disconnected');root.rename(renamed)
            writer=DurableWriter(store);self.assertFalse(writer.step());self.assertTrue(writer.waiting)
            renamed.rename(root);self.assertTrue(writer.step())
            sub=root/'child';sub.mkdir()
            with self.assertRaises(ValueError):store.add_root(sub)

    def test_remount_pauses_pending_write_until_explicit_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory))
            submit(store,[ids['one.jpg']])
            before=digest(root/'one.jpg')
            with store.connect() as db:
                db.execute('UPDATE wb_root SET device=device+1')
            writer=DurableWriter(store)
            self.assertFalse(writer.step())
            self.assertIn('更新索引',writer.waiting)
            self.assertEqual(store.summary()['saving']['remaining'],1)
            self.assertIsNone(store.summary()['saving']['error'])
            self.assertEqual(digest(root/'one.jpg'),before)

    def test_whole_library_matching_has_no_phone_role_requirement(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory))
            total,pairs,anchors=nearest_pairs(load_candidates(store),True)
            self.assertEqual((total,anchors),(2,1));self.assertEqual(pairs[0]['id'],ids['one.jpg'])
            self.assertEqual(pairs[0]['delta'],15*60)

    def test_time_boundaries_ties_conflicts_and_zero_coordinates(self):
        def row(i,time,gps=False,lat=0):return dict(id=i,capture_time_normalized=time,has_gps=gps,latitude=lat,longitude=0,writable=True,pending=False,relative_path=str(i))
        rows=[row(1,'2024-01-01T23:55:00',True),row(2,'2024-01-02T00:05:00')]
        self.assertEqual(nearest_pairs(rows,True)[1],[])
        self.assertEqual(nearest_pairs(rows,False)[1][0]['delta'],600)
        rows=[row(1,'2024-01-01T11:00:00',True),row(2,'2024-01-01T13:00:00',True),row(3,'2024-01-01T12:00:00')]
        self.assertEqual(nearest_pairs(rows)[1][0]['anchor'],1)
        rows.append(row(4,'2024-01-01T11:00:00',True,50))
        self.assertEqual(nearest_pairs(rows)[1],[])

    def test_single_instance_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            with InstanceLock(Path(directory)/'lock'):
                with self.assertRaises(RuntimeError):
                    with InstanceLock(Path(directory)/'lock'):pass

    def test_api_security_and_real_submit(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));app=Workbench(store.directory,start_worker=False)
            server=Server(('127.0.0.1',0),app);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            origin=f'http://127.0.0.1:{server.server_port}'
            payload={'request_id':'request-http-1','ids':[ids['one.jpg']],'latitude':0,'longitude':0,'label':'零座標'}
            try:
                bad=Request(origin+'/api/change',data=json.dumps(payload).encode(),method='POST')
                with self.assertRaises(HTTPError) as caught:urlopen(bad)
                self.assertEqual(caught.exception.code,403)
                caught.exception.close()
                request=Request(origin+'/api/change',data=json.dumps(payload).encode(),headers={'Origin':origin,'X-CPhotos-Token':app.token,'Content-Type':'application/json'})
                with urlopen(request) as response:self.assertEqual(json.load(response)['accepted'],1)
                app.writer.step();self.assertEqual(app.store.summary()['saving']['complete'],1)
                with urlopen(origin+'/api/folders') as response:self.assertTrue(json.load(response))
            finally:server.shutdown();server.server_close();app.close()

    def test_video_endpoint_streams_ranges_and_refuses_images(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory))
            clip=root/'clip.mp4';payload=bytes(range(256))*12;clip.write_bytes(payload)
            with store.connect() as db:
                db.execute("UPDATE media_index SET media_kind='video',relative_path='clip.mp4',size=? WHERE relative_path='two.jpg'",(len(payload),))
            app=Workbench(store.directory,start_worker=False)
            server=Server(('127.0.0.1',0),app);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            origin=f'http://127.0.0.1:{server.server_port}'
            try:
                with urlopen(origin+f'/api/video/{ids["two.jpg"]}') as response:
                    self.assertEqual(response.status,200)
                    self.assertEqual(response.headers['Content-Type'],'video/mp4')
                    self.assertEqual(response.headers['Accept-Ranges'],'bytes')
                    self.assertEqual(response.read(),payload)
                with urlopen(Request(origin+f'/api/video/{ids["two.jpg"]}',headers={'Range':'bytes=100-199'})) as response:
                    self.assertEqual(response.status,206)
                    self.assertEqual(response.headers['Content-Range'],f'bytes 100-199/{len(payload)}')
                    self.assertEqual(response.read(),payload[100:200])
                with urlopen(Request(origin+f'/api/video/{ids["two.jpg"]}',headers={'Range':'bytes=3000-'})) as response:
                    self.assertEqual(response.status,206)
                    self.assertEqual(response.read(),payload[3000:])
                with self.assertRaises(HTTPError) as caught:urlopen(Request(origin+f'/api/video/{ids["two.jpg"]}',headers={'Range':f'bytes={len(payload)}-'}))
                self.assertEqual(caught.exception.code,416);caught.exception.close()
                with self.assertRaises(HTTPError) as caught:urlopen(origin+f'/api/video/{ids["one.jpg"]}')
                self.assertEqual(caught.exception.code,400);caught.exception.close()
            finally:server.shutdown();server.server_close();app.close()

    def test_google_key_api_requires_token_and_never_returns_key(self):
        class Credentials:
            value = None
            def get_password(self, *_):return self.value
            def set_password(self, *args):self.value = args[-1]
            def delete_password(self, *_):self.value = None
        with tempfile.TemporaryDirectory() as directory:
            app=Workbench(Path(directory)/'data',start_worker=False)
            app.geocoder=GoogleGeocoder(Credentials(), usage=app.geocode_usage)
            server=Server(('127.0.0.1',0),app)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            origin=f'http://127.0.0.1:{server.server_port}'
            key='AIza'+'x'*35
            try:
                payload=json.dumps({'key':key}).encode()
                bad=Request(origin+'/api/geocode/key',data=payload,headers={'Origin':origin})
                with self.assertRaises(HTTPError) as caught:urlopen(bad)
                self.assertEqual(caught.exception.code,403);caught.exception.close()
                good=Request(origin+'/api/geocode/key',data=payload,
                             headers={'Origin':origin,'X-CPhotos-Token':app.token,'Content-Type':'application/json'})
                with urlopen(good) as response:
                    result=response.read().decode()
                self.assertNotIn(key,result)
                with urlopen(origin+'/api/geocode/settings') as response:
                    settings=response.read().decode()
                self.assertIn('"configured": true',settings)
                self.assertNotIn(key,settings)
                def post(path, payload, authorized=True):
                    headers={'Origin':origin, 'Content-Type':'application/json'}
                    if authorized:headers['X-CPhotos-Token']=app.token
                    return urlopen(Request(origin+path,data=json.dumps(payload).encode(),headers=headers))
                with self.assertRaises(HTTPError) as denied:post('/api/geocode/limit', {'limit':1}, False)
                self.assertEqual(denied.exception.code,403);denied.exception.close()
                with post('/api/geocode/limit', {'limit':1}) as response:
                    self.assertEqual(json.load(response)['limit'],1)
                from tests.test_google_geocoding import Response
                app.geocoder.opener=lambda *a,**kw:Response(b'{"results":[]}')
                with post('/api/geocode/search', {'query':'台北101'}) as response:
                    self.assertEqual(json.load(response)['results'],[])
                with self.assertRaises(HTTPError) as blocked:post('/api/geocode/search', {'query':'台北101'})
                self.assertEqual(blocked.exception.code,400);blocked.exception.close()
                with urlopen(origin+'/api/geocode/usage') as response:
                    usage=json.load(response)
                self.assertEqual(usage['used'],1)
                self.assertTrue(usage['blocked'])

            finally:server.shutdown();server.server_close();app.close()


if __name__=='__main__':unittest.main()
