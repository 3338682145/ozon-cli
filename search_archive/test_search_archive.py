"""Synthetic-only adapter regression tests; no service calls."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from search_archive import adapt, MAX_BYTES


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        # /tmp may itself be a symlink on macOS; use the resolved temp root.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / 'rows.json'
        self.rows = [{'query': 'точный запрос', 'add_to_cart': 0,
                      'avg_price': '001.2500', 'client_count': None,
                      'conversion_to_cart': '12,50 %', 'items_views': 30,
                      'sellers_count': 2, 'token': 'do-not-export',
                      'url': 'https://invalid.example/no-fetch'}]
        self.path.write_text(json.dumps(self.rows, ensure_ascii=False), encoding='utf-8')
        self.options = dict(snapshot=str(self.path), archive_kind='ozon-market',
                            source='ozon-market', store='demo', query='точный запрос')

    def env(self, **options):
        return adapt('market search', {**self.options, **options})['growth']['market_search']

    def test_original_values_and_whitelist(self):
        env = self.env()
        rec = env['records'][0]
        self.assertEqual(rec['conversion_to_cart'], '12,50 %')
        self.assertEqual(rec['avg_price'], '001.2500')
        self.assertEqual(rec['add_to_cart'], 0)
        self.assertIsNone(rec['client_count'])
        self.assertEqual(set(rec), set(self.rows[0]) - {'token', 'url'} | {'source', 'store'})
        encoded = json.dumps(env)
        for secret in ('do-not-export', 'invalid.example', str(self.path)):
            self.assertNotIn(secret, encoded)
        self.assertFalse(env['complete'])
        self.assertEqual(env['provenance']['sha256'], hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_exact_word_and_empty_not_success(self):
        for query in ('точный', 'точный запрос ', 'ТОЧНЫЙ ЗАПРОС'):
            env = self.env(query=query)
            self.assertEqual(env['records'], [])
            self.assertIn('archive_no_matching_records', env['error'])
            self.assertFalse(env['complete'])

    def test_missing_is_not_zero(self):
        self.path.write_text('[{"query":"q"}]')
        env = self.env(query='q')
        self.assertNotIn('add_to_cart', env['records'][0])
        self.assertIn('add_to_cart', env['provenance']['missing_fields'])

    def test_observation_does_not_invent_window(self):
        env = self.env(observed_at='2026-12-21T10:00:00Z')
        self.assertEqual(env['observed_at'], '2026-12-21T10:00:00Z')
        self.assertIsNone(env['provenance']['window'])
        self.assertFalse(env['complete'])
        for value in ('today', '2026-12-21T10:00:00', True):
            with self.assertRaises(ValueError):
                self.env(observed_at=value)

    def test_invalid_options(self):
        for changes in ({'source': 'other'}, {'archive_kind': 'wts'},
                        {'store': ['demo']}, {'archive_store': 'other'},
                        {'collect': False}, {'fixture': 'x'}, {'apply': True},
                        {'snapshot': 'https://example.invalid/file'}):
            with self.assertRaises(ValueError):
                self.env(**changes)
        with self.assertRaises(ValueError):
            adapt('market product', self.options)

    def test_bad_json_shapes_and_nonfinite(self):
        for raw in ('{}', '[null]', '[{"query":1}]',
                    '[{"query":"q","client_count":true}]',
                    '[{"query":"q","client_count":{}}]',
                    '[{"query":"q","client_count":NaN}]',
                    '[{"query":"q","avg_price":1e999}]',
                    '[{"query":"q","query":"z"}]',
                    '[{"query":"q"},{"query":"q"}]'):
            self.path.write_text(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.env()

    def test_symlink_file_and_ancestor_and_special(self):
        link = self.root / 'link.json'
        link.symlink_to(self.path)
        with self.assertRaises(ValueError):
            self.env(snapshot=str(link))
        folder = self.root / 'alias'
        folder.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.env(snapshot=str(folder / 'rows.json'))
        with self.assertRaises(ValueError):
            self.env(snapshot=str(self.root))
        fifo = self.root / 'fifo'
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            self.env(snapshot=str(fifo))

    def test_size_limit(self):
        with self.path.open('wb') as file:
            file.truncate(MAX_BYTES + 1)
        with self.assertRaises(ValueError):
            self.env()

    def test_no_mutation(self):
        before = dict(self.options)
        self.env()
        self.assertEqual(before, self.options)


if __name__ == '__main__':
    unittest.main()
