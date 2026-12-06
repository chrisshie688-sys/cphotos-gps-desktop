import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from cphotos_gps.workbench.immich import ImmichSync, normalize_url, NoRedirect

class Vault:
    def __init__(self): self.data = {}
    def get_password(self, service, account): return self.data.get((service, account))
    def set_password(self, service, account, value): self.data[service, account] = value
    def delete_password(self, service, account): del self.data[service, account]

class Store:
    def __init__(self, directory):
        self.directory = Path(directory); self.path = self.directory/'source.sqlite3'
        with self.connect() as db:
            db.executescript('''CREATE TABLE root(id INTEGER,path TEXT,label TEXT);
              INSERT INTO root VALUES(1,'/local','Photos');
              CREATE TABLE media_index(id INTEGER,root_id INTEGER,relative_path TEXT,status TEXT,latitude REAL,longitude REAL);
              CREATE TABLE wb_desired(media_id INTEGER,revision INTEGER,latitude REAL,longitude REAL,state TEXT);
              CREATE TABLE wb_flight(media_id INTEGER,revision INTEGER,latitude REAL,longitude REAL,state TEXT);
              INSERT INTO media_index VALUES(1,1,'旅行/a.jpg','indexed',25,121);
              INSERT INTO wb_desired VALUES(1,1,25,121,'complete');
              INSERT INTO wb_flight VALUES(1,1,25,121,'complete');''')
    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path);db.row_factory=sqlite3.Row
        try: yield db;db.commit()
        finally: db.close()

class Client:
    def __init__(self):
        self.assets=[{'id':'a','ownerId':'user','originalPath':'/external/旅行/a.jpg','libraryId':'lib',
            'exifInfo':{'latitude':None,'longitude':None,'dateTimeOriginal':'2000-01-01','description':'retain','rating':5}}]
        self.calls=[]; self.bad=False;self.fail=False
    def identify(self): return {'id':'user','name':'Test','version':'3.2.0'}
    def search(self, field, values):
        if field != 'originalPath':raise ValueError('Immich 3.2 的 id 篩選不支援 in')
        self.calls.append(('search',field,values));return copy.deepcopy([a for a in self.assets if a[field] in values])
    def update(self, ids, latitude, longitude):
        self.calls.append(('update',ids,latitude,longitude))
        for a in self.assets:
            if a['id'] in ids:
                a['exifInfo'].update(latitude=latitude,longitude=longitude)
                if self.bad:a['exifInfo']['description']='changed'
        if self.fail:raise ValueError('連線中斷')

class ImmichTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(self.tmp.name);self.vault=Vault();self.client=Client()
        self.sync=ImmichSync(self.store,self.vault,lambda *_:self.client)
        self.sync.save({'url':'http://example.test:2283/api/','key':'secret-key','mappings':[{'root_id':1,'remote_path':'/external'}]})
        self.sync.test();self.config=self.sync.config()
    def preview(self):self.sync._run('preview',self.config)
    def execute(self):self.sync._run('sync',self.config)
    def test_gps_only_incremental_without_photo_io(self):
        with patch.object(Path,'open',side_effect=AssertionError('Photo IO forbidden')):self.preview();self.execute()
        self.assertEqual(self.sync.status()['synced'],1)
        self.assertEqual(self.client.assets[0]['exifInfo']['description'],'retain')
        self.assertEqual(self.sync.candidates(self.config),[])
        self.preview();self.execute()
        self.assertEqual(len([c for c in self.client.calls if c[0]=='update']),1)
        self.assertNotIn('secret-key',json.dumps(self.sync.status()))
    def test_ambiguous_and_missing_paths_are_skipped(self):
        self.client.assets.append(copy.deepcopy(self.client.assets[0]));self.client.assets[-1]['id']='b'
        self.preview();self.assertEqual(self.sync.status()['counts'],{'ambiguous':1})
        self.execute();self.assertFalse(any(c[0]=='update' for c in self.client.calls))
        self.client.assets=[];self.preview();self.assertEqual(self.sync.status()['counts'],{'missing':1})
    def test_remote_gps_changed_after_preview(self):
        self.preview();self.client.assets[0]['exifInfo']['latitude']=11
        self.execute();self.assertEqual(self.sync.status()['counts'],{'conflict':1})
    def test_local_revision_changed_after_preview(self):
        self.preview()
        with self.store.connect() as db:db.execute('UPDATE wb_desired SET revision=2')
        self.execute();self.assertEqual(self.sync.status()['counts'],{'conflict':1})
    def test_verification_failure_stops(self):
        self.preview();self.client.bad=True;self.execute()
        self.assertEqual(self.sync.status()['state'],'failed');self.assertEqual(self.sync.status()['synced'],0)
    def test_uncertain_write_reconciles_without_second_write(self):
        self.preview();self.client.fail=True;self.execute()
        self.assertEqual(self.sync.status()['state'],'failed')
        self.client.fail=False;self.execute();self.assertEqual(self.sync.status()['synced'],1)
        self.assertEqual(len([c for c in self.client.calls if c[0]=='update']),1)
    def test_unverified_journal_not_exported(self):
        with self.store.connect() as db:db.execute("UPDATE wb_flight SET state='intent'")
        self.assertEqual(self.sync.candidates(self.config),[])
    def test_path_change_does_not_reuse_ledger(self):
        self.preview();self.execute()
        self.sync.save({'url':self.config['url'],'mappings':[{'root_id':1,'remote_path':'/new'}]})
        self.sync.test();self.assertEqual(len(self.sync.candidates(self.sync.config())),1)
    def test_same_gps_is_remembered(self):
        self.client.assets[0]['exifInfo'].update(latitude=25,longitude=121)
        self.preview();self.assertEqual(self.sync.status()['counts'],{'same':1});self.assertEqual(self.sync.status()['synced'],1)
    def test_url_and_traversal_validation(self):
        for value in ['https://user:secret@example.test','file:///tmp','https://a.test?key=x']:
            with self.assertRaises(ValueError):normalize_url(value)
        with self.assertRaises(ValueError):self.sync.save({'url':self.config['url'],'mappings':[{'root_id':1,'remote_path':'/external/../bad'}]})
        with self.assertRaises(ValueError):NoRedirect().redirect_request(None,None,302,'',{},'https://evil.test')
    def test_new_revision_reappears(self):
        self.preview();self.execute()
        with self.store.connect() as db:
            db.execute('UPDATE wb_desired SET revision=2,latitude=26');db.execute('UPDATE wb_flight SET revision=2,latitude=26');db.execute('UPDATE media_index SET latitude=26')
        self.assertEqual(len(self.sync.candidates(self.config)),1)
    def test_other_owner_offline_trashed_and_uploads_skipped(self):
        for field,value in [('ownerId','other'),('isOffline',True),('isTrashed',True),('libraryId',None)]:
            original=copy.deepcopy(self.client.assets[0]);self.client.assets[0][field]=value
            self.preview();self.assertEqual(self.sync.status()['counts'],{'conflict':1});self.client.assets[0]=original
if __name__=='__main__':unittest.main()
