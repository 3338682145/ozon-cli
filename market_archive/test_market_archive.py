"""Synthetic-only regression tests; no network or business calls."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from market_archive import adapt
from market_archive.adapter import MAX_BYTES


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # macOS /var may itself be a symlink; use the canonical temp root.
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / 'archive.json'

    def run_archive(self, kind, records, **extra):
        self.path.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
        opts = dict(archive_kind=kind, source=kind, store='demo', snapshot=str(self.path))
        opts.update({'target_sku': '001'} if kind == 'wts' else {'query': 'toy'})
        opts.update(extra)
        command = 'market product' if kind == 'wts' else 'market search'
        return adapt(command, opts)['growth'][command.replace(' ', '_')]

    @staticmethod
    def word():
        return {'seed': 'toy', 'mode': 'phrase', 'region': 'RU', 'region_id': '225',
                'collected_date': '2026-12-20', 'period': 'month', 'header_total': 12,
                'no_impression_data_notice': False,
                'rows': [{'query': 'toy', 'count': 2}, {'query': 'toy car', 'count': 10}]}

    @staticmethod
    def seer():
        return {'query': 'toy', 'period_start': None, 'period_end': None,
                'evidence': [{'source_file': '/DO/NOT/READ/secret', 'row_index': n,
                              'queried_at_utc': '2026-12-20T10:00:00Z',
                              'raw_fields': {'query': 'toy', 'searchVolume': str(n),
                                             'competingProducts': '7', 'count30GrowthRate': '0.10',
                                             'absoluteRelevancy': '1', 'platform': 'ozon',
                                             'token': 'PRIVATE'}} for n in (1, 2)]}

    def test_word_seed_retains_rows_and_denominator(self):
        env = self.run_archive('wordstat', [self.word()], observed_at='2026-12-21T01:00:00Z')
        rec = env['records'][0]
        self.assertEqual(len(rec['rows']), 2)
        self.assertEqual(rec['denominator']['header_total'], 12)
        self.assertEqual(rec['match_basis'], 'seed_exact')
        self.assertFalse(env['complete'])
        self.assertNotIn('date', rec)
        self.assertNotIn('window_end', rec)
        self.assertFalse(rec['own_store'])

    def test_word_exact_row_not_substring(self):
        env = self.run_archive('wordstat', [self.word()], query='toy car')
        self.assertEqual(env['records'][0]['seed'], 'toy')
        self.assertEqual(env['records'][0]['rows'], [{'row_index': 1, 'query': 'toy car', 'count': 10}])
        empty = self.run_archive('wordstat', [self.word()], query='to')
        self.assertEqual(empty['records'], [])
        self.assertIn('no_matching_archive_records', empty['missing_reasons'])

    def test_word_region_mismatch(self):
        env = self.run_archive('wordstat', [self.word()], region='US')
        self.assertEqual(env['records'], [])

    def test_word_notice_and_null_not_zero(self):
        word = self.word()
        word.update(header_total=None, no_impression_data_notice=True)
        word['rows'][0]['count'] = None
        env = self.run_archive('wordstat', [word])
        self.assertIsNone(env['records'][0]['rows'][0]['count'])
        self.assertIn('provider_no_impression_data_notice', env['missing_reasons'])
        self.assertIn('observed_at_missing', env['missing_reasons'])

    def test_seer_preserves_multiple_evidence_not_paths(self):
        with patch('market_archive.adapter.os.open', wraps=os.open) as opener:
            env = self.run_archive('seerfar', [self.seer()])
        rec = env['records'][0]
        self.assertEqual(len(rec['evidence']), 2)
        self.assertEqual(rec['observed_at'], '2026-12-20T10:00:00Z')
        serialized = json.dumps(env)
        for secret in ('PRIVATE', 'source_file', '/DO/NOT', str(self.root)):
            self.assertNotIn(secret, serialized)
        self.assertFalse(any('/DO/NOT' in str(c) for c in opener.call_args_list))

    def test_seer_evidence_query_mismatch_not_used(self):
        item = self.seer()
        item['evidence'][0]['raw_fields']['query'] = 'other'
        env = self.run_archive('seerfar', [item])
        self.assertEqual(len(env['records'][0]['evidence']), 1)
        self.assertIn('evidence_query_mismatch', env['missing_reasons'])

    def test_seer_empty_evidence_not_success(self):
        item = self.seer()
        item['evidence'] = []
        env = self.run_archive('seerfar', [item])
        self.assertEqual(env['records'], [])
        self.assertIn('matching_evidence_unavailable', env['missing_reasons'])

    def test_wts_strings_and_missing_values(self):
        env = self.run_archive('wts', [{'sku': '001', 'sessionCount': '0010',
                                      'soldCount': '0', 'stock': None, 'avgPrice': '12.300'}])
        rec = env['records'][0]
        self.assertEqual(rec['target_sku'], '001')
        self.assertEqual(rec['sessionCount'], '0010')
        self.assertEqual(rec['avgPrice'], '12.300')
        self.assertIsNone(rec['stock'])
        self.assertNotIn('sku', rec)

    def test_wts_exact_sku(self):
        env = self.run_archive('wts', [{'sku': '1'}])
        self.assertEqual(env['records'], [])
        with self.assertRaises(ValueError):
            self.run_archive('wts', [{'sku': 1}])

    def test_unknown_region_filter_no_fabrication(self):
        for kind, items in [('seerfar', [self.seer()]), ('wts', [{'sku': '001'}])]:
            env = self.run_archive(kind, items, region='RU')
            self.assertEqual(env['records'], [])
            self.assertIn('sampling_region_unavailable_for_filter', env['missing_reasons'])

    def test_replay_fails_closed_even_with_observation(self):
        env = self.run_archive('seerfar', [self.seer()], as_of='2026-12-21T00:00:00Z')
        self.assertEqual(env['records'], [])
        self.assertIn('history_unavailable', env['missing_reasons'])

    def test_window_not_inferred_from_collection_day(self):
        env = self.run_archive('wordstat', [self.word()], **{'from': '2026-12-20', 'to': '2026-12-20'})
        self.assertEqual(env['records'], [])
        self.assertIn('requested_window_unavailable', env['missing_reasons'])

    def test_digest_and_raw_coverage(self):
        env = self.run_archive('wts', [{'sku': '001'}, {'sku': '002'}])
        self.assertEqual(env['provenance']['sha256'], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(env['provenance']['coverage'],
                         dict(raw_records=2, selected_records=1, returned_records=1, complete=False))

    def test_dispatch_scope_and_option_rejection(self):
        self.path.write_text('[]')
        base = dict(archive_kind='wts', source='wts', snapshot=str(self.path), store='demo', target_sku='001')
        for change in ({'source': 'wordstat'}, {'archive_kind': 'other'}, {'archive_store': 'else'},
                       {'sku': '001'}, {'observed_at': '2026-12-20'}, {'store': ['a', 'b']}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                adapt('market product', dict(base, **change))
        for command in ('market rank', 'market reviews', 'analytics search', 'market search'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                adapt(command, base)

    def test_malformed_json_shapes_and_duplicate_keys(self):
        base = dict(archive_kind='wts', source='wts', snapshot=str(self.path), store='demo', target_sku='001')
        for content in ('{}', '[1]', '[', '[{"sku":"001","sku":"002"}]', '[{"sku":"001","stock":NaN}]'):
            self.path.write_text(content)
            with self.subTest(content=content), self.assertRaises(ValueError):
                adapt('market product', base)

    def test_symlink_file_and_parent_rejected(self):
        self.path.write_text('[]')
        link = self.root / 'link.json'
        link.symlink_to(self.path)
        parent = self.root / 'linked'
        parent.symlink_to(self.root, target_is_directory=True)
        for filename in (link, parent / 'archive.json', self.root):
            with self.subTest(filename=str(filename)), self.assertRaises(ValueError):
                adapt('market product', dict(archive_kind='wts', source='wts', store='demo',
                                            target_sku='001', snapshot=str(filename)))

    def test_fifo_and_oversize_rejected(self):
        fifo = self.root / 'fifo'
        os.mkfifo(fifo)
        with self.path.open('wb') as stream:
            stream.truncate(MAX_BYTES + 1)
        for filename in (fifo, self.path):
            with self.assertRaises(ValueError):
                adapt('market product', dict(archive_kind='wts', source='wts', store='demo',
                                            target_sku='001', snapshot=str(filename)))

    def test_invalid_metric_and_business_url_rejected(self):
        for value in (True, 'NaN', 'Infinity', {}, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_archive('wts', [{'sku': '001', 'stock': value}])
        with self.assertRaises(ValueError):
            self.run_archive('wts', [{'sku': '001', 'category1': 'https://private.invalid'}])

    def test_optional_growth_integration(self):
        # Exercise the documented consumer without assuming service wiring exists.
        from growth import implementation
        env = self.run_archive('wordstat', [self.word()])
        result = implementation.handle('market search', {},
                                       dict(store='demo', source='wordstat', query='toy'),
                                       {'growth': {'market_search': env}})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(len(result['records']), 1)
        self.assertFalse(result['sources'][0]['platform_verified'])


if __name__ == '__main__':
    unittest.main()
