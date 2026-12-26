"""Synthetic-only regression tests. Never reads external worktrees or services."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from daily_archive import adapt


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Canonicalize the test root: macOS temporary directories may themselves
        # sit below /var, a symlink that production reading correctly rejects.
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / 'archive.json'
        self.obj = {
            'dateFrom': '2026-12-20', 'dateTo': '2026-12-20',
            'queriedAt': '2026-12-21T09:00:00Z',
            'rows': {'001': {'impressions': 5, 'sessions': None, 'cart': 1,
                             'orders': 1, 'revenue': '12.50'},
                     '002': {'impressions': 0, 'sessions': 0, 'cart': None,
                             'orders': 0, 'revenue': None}},
            'coverage': 'configured SKU list', 'sourceBasis': 'synthetic',
            'metrics': {'orders': 1}, 'sku_sum': {'orders': 1}}
        self.options = {'archive_kind': 'cockpit', 'snapshot': str(self.path),
                        'store': 'demo', 'archive_store': 'demo',
                        'from': '2026-12-20', 'to': '2026-12-21', 'tz': 'UTC'}
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.obj), encoding='utf-8')

    def run_adapter(self, **options):
        self.save()
        return adapt('ops daily', dict(self.options, **options))

    def env(self, **options):
        return self.run_adapter(**options)['growth']['ops_metrics']

    def test_all_skus_nulls_and_hash(self):
        env = self.env()
        self.assertEqual([r['sku'] for r in env['records']], ['001', '002'])
        self.assertIsNone(env['records'][0]['sessions'])
        self.assertEqual(env['records'][1]['orders'], 0)
        self.assertEqual(env['records'][0]['revenue'], '12.50')
        self.assertEqual(env['records'][0]['date'], '2026-12-20')
        self.assertFalse(env['complete'])
        self.assertEqual(env['provenance']['sha256'], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(env['provenance']['original_denominators']['sku_rows'], 2)
        self.assertIn('missing_days', env['missing_reasons'])
        self.assertEqual(env['provenance']['coverage']['expected_days'], 2)
        json.dumps(env, allow_nan=False)

    def test_weekly_same_original_day(self):
        env = adapt('ops weekly', self.options)['growth']['ops_metrics']
        self.assertEqual(len(env['records']), 2)
        self.assertEqual(env['records'][0]['date'], '2026-12-20')

    def test_multi_day_never_split_or_clipped(self):
        self.obj['dateFrom'] = '2026-12-19'
        env = self.env(**{'from': '2026-12-19'})
        self.assertEqual(len(env['records']), 2)
        self.assertNotIn('date', env['records'][0])
        self.assertIn('daily_breakdown_unavailable', env['missing_reasons'])
        self.assertEqual(env['provenance']['coverage']['visible_daily_dates'], [])
        self.assertEqual(self.env()['records'], [])

    def test_store_is_explicit_declaration(self):
        for value in (None, 'other', ['demo', 'other']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.env(archive_store=value)
        product = self.run_adapter()['products'][0]
        self.assertFalse(product['platform_verified'])

    def test_single_sku_has_product_mapping_without_dropping_rows(self):
        result = self.run_adapter(sku='001')
        self.assertEqual(len(result['products']), 2)
        self.assertEqual(len(result['growth']['ops_metrics']['records']), 2)
        self.assertEqual(result['products'][0]['sku'], '001')
        self.assertEqual(result['growth']['ops_metrics']['provenance']['original_denominators']['aggregates'], {})

    def test_unmatched_and_unavailable_dimensions(self):
        for options in ({'sku': 'missing'}, {'offer_id': 'x'}, {'product_id': '01'},
                        {'group': 'new'}, {'batch': 'batch-1'}, {'entity': 'thing'},
                        {'keyword': 'thing'}, {'campaign_id': 'c1'}):
            with self.subTest(options=options):
                self.assertEqual(self.env(**options)['records'], [])

    def test_missing_and_naive_observation(self):
        for value in (None, '2026-12-21T09:00:00', 'invalid'):
            self.obj['queriedAt'] = value
            env = self.env()
            self.assertIsNone(env['observed_at'])
            self.assertIn('observed_at_missing', env['missing_reasons'])
            self.assertFalse(env['complete'])
            self.assertEqual(self.env(as_of='2026-12-22T00:00:00Z')['records'], [])

    def test_explicit_observation_no_backdating(self):
        with self.assertRaises(ValueError):
            self.env(observed_at='2026-12-21T08:59:59Z')
        env = self.env(observed_at='2026-12-21T10:00:00+00:00')
        self.assertEqual(env['provenance']['observation_time_source'], 'cli_user_declared_observed_at')
        self.assertIn('observation_time_user_declared', env['missing_reasons'])
        self.obj.pop('queriedAt')
        env = self.env(observed_at='2026-12-22T00:00:00Z')
        self.assertFalse(env['complete'])

    def test_as_of_inclusive_observation_and_excludes_future(self):
        self.assertEqual(len(self.env(as_of='2026-12-21T09:00:00Z')['records']), 2)
        env = self.env(as_of='2026-12-21T08:59:59Z')
        self.assertEqual(env['records'], [])
        self.assertEqual(env['provenance']['original_denominators']['aggregates'], {})
        self.assertIn('history_unavailable', env['missing_reasons'])
        self.obj['queriedAt'] = '2026-12-20T12:00:00Z'
        env = self.env(as_of='2026-12-20T13:00:00Z')
        self.assertEqual(env['records'], [])
        self.assertIn('observation_before_window_end', env['missing_reasons'])

    def test_timezone_boundary_and_offset(self):
        env = self.env(tz='Europe/Moscow')
        self.assertEqual(env['records'][0]['window_end'], '2026-12-21T00:00:00+03:00')
        with self.assertRaises(ValueError):
            self.env(tz='not/a/timezone')

    def test_unknown_fields_and_labels_not_leaked(self):
        secret = 'https://private.invalid/account/token-secret'
        self.obj['sourceBasis'] = secret
        self.obj['coverage'] = secret
        self.obj['path'] = secret
        self.obj['rows']['001']['buyer'] = secret
        result = self.run_adapter()
        self.assertNotIn(secret, json.dumps(result))
        self.assertNotIn(str(self.path), json.dumps(result))
        self.assertIn('sourceBasis_sha256', result['growth']['ops_metrics']['provenance']['labels'])

    def test_float_lexeme_precision(self):
        raw = json.dumps(self.obj).replace('"12.50"', '12.50000000000000000001')
        self.path.write_text(raw, encoding='utf-8')
        result = adapt('ops daily', self.options)
        self.assertEqual(result['growth']['ops_metrics']['records'][0]['revenue'], '12.50000000000000000001')

    def test_missing_metric_remains_null(self):
        self.obj['rows']['001'] = {}
        self.assertTrue(all(self.env()['records'][0][k] is None for k in
                            ('impressions', 'sessions', 'cart', 'orders', 'revenue')))

    def test_invalid_metrics(self):
        original = deepcopy(self.obj)
        for key, value in (('orders', -1), ('orders', True), ('orders', '1.5'),
                           ('revenue', 'NaN'), ('revenue', 'Infinity'), ('orders', {})):
            self.obj = deepcopy(original)
            self.obj['rows']['001'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.env()

    def test_dates_required_and_validated(self):
        original = deepcopy(self.obj)
        for key, value in (('dateFrom', None), ('dateTo', '2026-12-19'),
                           ('dateTo', '2026-02-30'), ('dateFrom', '20261220')):
            self.obj = deepcopy(original)
            self.obj[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.env()
        self.obj = original
        with self.assertRaises(ValueError):
            self.env(**{'from': '2026-12-22', 'to': '2026-12-20'})

    def test_no_matching_period_and_empty_source(self):
        self.assertEqual(self.env(**{'from': '2026-12-21'})['records'], [])
        self.obj['rows'] = {}
        env = self.env()
        self.assertIn('no_archive_sku_rows', env['missing_reasons'])
        self.assertFalse(env['complete'])

    def test_invalid_archive_shapes(self):
        for value in ([], None, 'bad'):
            self.obj['rows'] = value
            with self.assertRaises(ValueError):
                self.env()
        self.obj['rows'] = {'https://invalid': {}}
        with self.assertRaises(ValueError):
            self.env()

    def test_only_explicit_adapter_commands(self):
        for command in ('ops batch', 'ops compare', 'ads stats'):
            with self.assertRaises(ValueError):
                adapt(command, self.options)
        with self.assertRaises(ValueError):
            self.env(archive_kind='arbitrary.module')

    def test_duplicate_keys_nonfinite_and_nonobject(self):
        for raw in ('{"rows":{},"rows":{}}', '{"x":NaN}', '[]', '{'):
            self.path.write_text(raw, encoding='utf-8')
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                adapt('ops daily', self.options)

    def test_file_symlink_directory_fifo_and_missing(self):
        link = self.root / 'linked.json'
        link.symlink_to(self.path)
        for path in (link, self.root, self.root / 'missing'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                adapt('ops daily', dict(self.options, snapshot=str(path)))
        fifo = self.root / 'fifo'
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            adapt('ops daily', dict(self.options, snapshot=str(fifo)))

    def test_parent_symlink_and_size_bound(self):
        directory = self.root / 'real'
        directory.mkdir()
        (directory / 'a.json').write_text('{}', encoding='utf-8')
        link = self.root / 'parentlink'
        link.symlink_to(directory, target_is_directory=True)
        with self.assertRaises(ValueError):
            adapt('ops daily', dict(self.options, snapshot=str(link / 'a.json')))
        with patch('daily_archive.adapter.MAX_BYTES', 10), self.assertRaises(ValueError):
            adapt('ops daily', self.options)

    def test_native_growth_contract_if_available(self):
        from growth.implementation import handle
        data = self.run_adapter(sku='001')
        row = {k: v for k, v in self.options.items()
               if k not in ('snapshot', 'archive_kind', 'archive_store')}
        row['sku'] = '001'
        result = handle('ops daily', {}, row, data)
        self.assertEqual(result['status'], 'partial')
        records = result['sources'][0]['records']
        self.assertEqual([r['sku'] for r in records], ['001'])
        self.assertEqual(result['groups']['ops_metrics']['card_totals'], [])
        self.assertEqual(result['groups']['ops_metrics']['new'], [])
        self.assertEqual(result['groups']['ops_metrics']['existing'], [])
        self.assertIsNone(records[0]['sessions'])


if __name__ == '__main__':
    unittest.main()
