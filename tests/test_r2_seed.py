import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.r2_seed import collect, digest, seed, verify


class Stream(io.BytesIO):
    def iter_chunks(self, chunk_size):
        while chunk := self.read(chunk_size):
            yield chunk


class MockStore:
    def __init__(self):
        self.objects = {}
    def get_object(self, Bucket, Key):
        assert Bucket == 'alpha-wagerz-data'
        return {'Body': Stream(self.objects[Key])}
    def put(self, client, key, data):
        assert client is self
        self.objects[key] = data
        verify(self, key, len(data), digest(data))


class SeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        subprocess.run(['git','init','-q',str(self.root)],check=True)
        p = self.root/'public/data/nhl/slate.json'
        p.parent.mkdir(parents=True)
        p.write_text('{"games":[]}')
        self.path = p
        self.git('add','public/data')
        self.git('-c','user.name=Test','-c','user.email=test@example.com','commit','-qm','initial')
        self.sha = self.git('rev-parse','HEAD').strip()
    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.root),*args],text=True)
    def test_manifest_and_paths(self):
        store=MockStore()
        with patch('scripts.r2_seed.put_immutable',side_effect=store.put):
            manifest=seed(store,self.root,self.sha)
        self.assertEqual(len(manifest['files']),1)
        entry=manifest['files']['nhl/slate.json']
        self.assertEqual(entry['sha256'],digest(self.path.read_bytes()))
        self.assertEqual(list(store.objects)[-1],f'snapshots/{self.sha}/manifest.json')
    def test_reject_invalid_json(self):
        self.path.write_text('{"x":NaN}')
        with self.assertRaises(ValueError): collect(self.root)
    def test_reject_dirty_checkout(self):
        self.path.write_text('{}')
        with self.assertRaises(ValueError): seed(MockStore(),self.root,self.sha)
    def test_detect_corrupt_remote_bytes(self):
        store=MockStore(); store.objects['bad']=b'bad'
        with self.assertRaises(ValueError): verify(store,'bad',4,digest(b'good'))
    def test_manifest_not_written_on_failure(self):
        store=MockStore()
        with patch('scripts.r2_seed.put_immutable',side_effect=ValueError('failed')):
            with self.assertRaises(ValueError): seed(store,self.root,self.sha)
        self.assertNotIn(f'snapshots/{self.sha}/manifest.json',store.objects)

if __name__=='__main__': unittest.main()
