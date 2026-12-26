"""Synthetic offline acceptance cases; no network or production calls."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from media import COMMANDS, handle


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.a = 'https://example.invalid/a.png'
        self.b = 'https://example.invalid/b.png'
        self.c = 'https://example.invalid/c.png'
        self.row = {'store': 'demo', 'sku': '001'}
        self.product = dict(self.row, offer_id='demo-a', product_id='010', version='v1',
                            observed_at='2026-12-20T10:00:00Z',
                            media={'images': [self.a, self.b], 'videos': [],
                                   'rich': {'content': {}, 'references': []}}, attrs={'keep': 'yes'})
        self.data = {'products': [self.product]}

    def doc(self, name, content):
        path = self.root / name
        path.write_text(json.dumps(content), encoding='utf-8')
        return str(path)

    def bound(self, **fields):
        return dict(self.row, **fields)

    def call(self, verb, **options):
        return handle('media ' + verb, {}, dict(self.row, **options), self.data)

    def mapping(self, urls):
        return self.doc('mapping.json', self.bound(items=[{'position': n, 'url': u} for n, u in enumerate(urls, 1)]))

    def preview(self, verb, **args):
        original = copy.deepcopy(self.data)
        result = self.call(verb, **args)
        self.assertEqual(result['status'], 'preview', result)
        for key in ('before', 'after', 'impact', 'request'):
            self.assertIn(key, result)
        self.assertEqual(self.data, original)
        self.assertEqual(result, self.call(verb, **args))
        return result

    def test_registry(self):
        self.assertEqual(len(COMMANDS), 12)
        for name, spec in COMMANDS.items():
            self.assertEqual(len(name.split()), 2)
            self.assertIn(spec['mode'], ('R', 'P', 'W'))
            self.assertTrue(spec['help'])

    def test_list_manifest_and_pagination(self):
        for verb in ('list', 'manifest'):
            result = self.call(verb, kind='image')
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['items'][0]['role'], 'main')
        self.assertEqual(self.call('list', kind='image', limit='1')['next_cursor'], '1')
        self.assertEqual(self.call('list', kind='video')['items'], [])
        self.assertEqual(self.call('manifest', kind='rich')['status'], 'ok')
        for args in ({'kind': 'audio'}, {'kind': 'image', 'limit': '0'}):
            with self.assertRaises(ValueError):
                self.call('list', **args)

    def test_inventory_local_mapping(self):
        mapping = self.doc('map.json', self.bound(items=[{'position': 1, 'file': 'missing.png'}]))
        result = self.call('manifest', kind='image', mapping=mapping, asset_dir=str(self.root))
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(result['mapping'][0]['exists'])
        escape = self.doc('escape.json', self.bound(items=[{'position': 1, 'file': '../outside'}]))
        with self.assertRaises(ValueError):
            self.call('manifest', kind='image', mapping=escape, asset_dir=str(self.root))

    def test_main(self):
        self.assertEqual(self.preview('main', url=self.c)['after'], [self.c, self.b])
        self.assertEqual(self.call('main', url=self.a)['status'], 'skipped')
        self.preview('main', mapping=self.mapping([self.c]))
        with self.assertRaises(ValueError):
            self.call('main', url='file:///tmp/a')
        with self.assertRaises(ValueError):
            self.call('main', url=self.c, mapping=self.mapping([self.c]))

    def test_reorder_replace(self):
        self.preview('reorder', mapping=self.mapping([self.b, self.a]))
        self.preview('replace', mapping=self.mapping([self.c]))
        with self.assertRaises(ValueError):
            self.call('reorder', mapping=self.mapping([self.c]))
        with self.assertRaises(ValueError):
            self.call('replace', mapping=self.mapping([self.a, self.a]))
        bad = self.doc('bad.json', {'store': 'other', 'sku': '001', 'items': []})
        with self.assertRaises(ValueError):
            self.call('replace', mapping=bad)

    def test_restore_requires_current_version(self):
        snapshot = self.doc('snapshot.json', self.bound(current_version='v1', images=[self.c]))
        self.preview('restore', snapshot=snapshot)
        self.product['version'] = 'v2'
        with self.assertRaises(ValueError):
            self.call('restore', snapshot=snapshot)

    def test_video_set_and_restore(self):
        doc = self.doc('video.json', self.bound(videos=[self.c]))
        self.assertEqual(self.preview('video', manifest=doc, operation='set')['request']['field'], 'videos')
        doc = self.doc('video_restore.json', self.bound(current_version='v1', videos=[self.b]))
        self.preview('video', manifest=doc, operation='restore')
        with self.assertRaises(ValueError):
            self.call('video', manifest=doc, operation='delete')
        clear = self.doc('clear.json', self.bound(videos=[]))
        with self.assertRaises(ValueError):
            self.call('video', manifest=clear, operation='set')

    def test_rich_set_restore_and_reference_validation(self):
        rich = {'references': [self.c], 'content': {'image': self.c}}
        doc = self.doc('rich.json', self.bound(rich=rich, current_version='v1'))
        for op in ('set', 'restore'):
            self.preview('rich', manifest=doc, operation=op)
        rich['references'] = []
        bad = self.doc('richbad.json', self.bound(rich=rich))
        with self.assertRaises(ValueError):
            self.call('rich', manifest=bad, operation='set')

    def test_upload_local_dedup(self):
        a, b = self.root / 'one.png', self.root / 'two.png'
        a.write_bytes(b'synthetic file, not a real image')
        b.write_bytes(a.read_bytes())
        files = [str(a), str(b)]
        mapping = self.doc('upload.json', self.bound(items=[{'position': n, 'file': v} for n, v in enumerate(files, 1)]))
        result = self.preview('upload', provider='purehub', files=files, mapping=mapping)
        self.assertEqual(len(result['after']), 1)
        self.assertEqual(result['files'][1]['reason'], 'duplicate_content')
        self.data['uploads'] = [{'provider': 'purehub', 'store': 'demo', 'sha256': result['after'][0]['sha256'], 'url': self.a}]
        self.assertEqual(self.call('upload', provider='purehub', files=files, mapping=mapping)['status'], 'skipped')
        with self.assertRaises(ValueError):
            self.call('upload', provider='other', files=files, mapping=mapping)
        with self.assertRaises(ValueError):
            self.call('upload', provider='purehub', files=[str(self.root / 'absent')], mapping=mapping)

    def test_audit_url_and_local_fix_list(self):
        expected = self.doc('expected.json', self.bound(images=[self.a, self.b]))
        self.assertEqual(self.call('audit', expected=expected)['differences'], 0)
        expected = self.doc('expected.json', self.bound(images=[self.c]))
        fix = self.root / 'fix.json'
        result = self.call('audit', expected=expected, fix_list=str(fix))
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['checks'][0]['status'], 'pending')
        self.assertTrue(json.loads(fix.read_text())['requires_human_review'])
        with self.assertRaises(ValueError):
            self.call('audit', expected=expected, fix_list=str(fix))
        with self.assertRaises(ValueError):
            self.call('audit', expected=expected, threshold='NaN')

    def test_visual_missing_dependency_or_files_is_partial(self):
        expected = self.doc('expected.json', self.bound(images=[self.a, self.b]))
        result = self.call('audit', expected=expected, compare='visual')
        self.assertEqual(result['status'], 'partial')
        self.assertTrue(result['missing_reasons'])

    def test_brief_and_check(self):
        mapping = self.doc('assets.json', {'source': 'synthetic', 'batch': 'demo', 'items': [
            {'sku': '001', 'source': 'synthetic', 'originals': [self.a], 'authorized': True, 'keywords': ['toy']}]})
        facts = self.doc('facts.json', [{'sku': '001', 'source': 'synthetic_spec', 'field': 'size', 'value': '10', 'unit': 'cm'}])
        for verb in ('brief', 'check'):
            args = {'source': 'synthetic', 'batch': 'demo', 'mapping': mapping, 'facts': facts}
            self.assertEqual(handle('asset ' + verb, {}, args, {})['status'], 'ok')
            del args['facts']
            self.assertEqual(handle('asset ' + verb, {}, args, {})['status'], 'partial')
        with self.assertRaises(ValueError):
            handle('asset brief', {}, {'source': 'wrong', 'batch': 'demo', 'mapping': mapping}, {})

    def test_resolution_and_missing_evidence(self):
        self.assertEqual(handle('media list', {}, dict(self.row, product_id='wrong', kind='image'), self.data)['status'], 'partial')
        with self.assertRaises(ValueError):
            handle('media list', {}, {'store': 'demo', 'sku': 1, 'kind': 'image'}, self.data)
        self.product.pop('version')
        self.assertEqual(self.call('main', url=self.c)['status'], 'blocked')
        self.assertEqual(self.call('list', kind='image', as_of='2026-12-21T00:00:00Z')['missing_reasons'], ['history_unavailable'])

    def test_history_does_not_use_future_observation(self):
        past = copy.deepcopy(self.product)
        past.update(observed_at='2026-12-19T00:00:00Z')
        future = copy.deepcopy(past)
        future.update(observed_at='2026-12-23T00:00:00Z', media={'images': [self.c]})
        self.data['history'] = [past, future]
        result = self.call('list', kind='image', as_of='2026-12-21T00:00:00Z')
        self.assertEqual(result['items'][0]['url'], self.a)


if __name__ == '__main__':
    unittest.main()
