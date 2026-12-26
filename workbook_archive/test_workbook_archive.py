"""Synthetic only. Run from project root: python3.12 -m unittest workbook_archive.test_workbook_archive."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from workbook_archive import adapt


def sample():
    return {
        'schema': 'cockpit.v3', 'timezone': 'Europe/Moscow',
        'store': {'code': 'demo', 'name': 'private name'},
        'exportedAt': '2026-12-22T10:00:00+03:00',
        'coverage': {'dateFrom': '2026-12-20', 'dateTo': '2026-12-21',
                     'closedDays': 2, 'skuCount': 1,
                     'latestClosedBusinessDate': '2026-12-21'},
        'netOrders': {'days': [dict(date=d, platformOrderedUnits=4,
            platformSessions=20, platformCart=8, platformAmountRub='123.4500',
            fakeAmountRub='23.4500', realAmountRub='100.0000',
            amountStatus='complete', sessionToCart='0.4', postingUnits=4,
            fakeUnits=1, realUnits=3, sessionToRealOrder='0.15',
            status='ok', reason=None) for d in ('2026-12-20', '2026-12-21')]},
        'skus': [{'sku': '001', 'offer': 'offer-001', 'name': 'private title',
                  'productId': '0009', 'url': 'https://invalid.example/do-not-follow'}],
        'workbook': {'skuDays': {'001': [dict(date=d, cart=2, impressions=30,
            orders=2, realOrders=1, realRevenue='33.3330', revenue='66.6660',
            sessions=10) for d in ('2026-12-20', '2026-12-21')]}},
    }


class WorkbookArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'snapshot.json'
        self.obj = sample()
        self.options = {'archive_kind': 'workbook', 'snapshot': str(self.path),
                        'store': 'demo', 'from': '2026-12-20', 'to': '2026-12-21',
                        'tz': 'Europe/Moscow'}

    def run_adapt(self, obj=None, command='ops daily', **options):
        self.path.write_text(json.dumps(self.obj if obj is None else obj), encoding='utf-8')
        return adapt(command, dict(self.options, **options))

    def env(self, data):
        return data['growth']['ops_metrics']

    def test_daily_weekly_keep_original_shop_fields(self):
        for command in ('ops daily', 'ops weekly'):
            with self.subTest(command=command):
                env = self.env(self.run_adapt(command=command))
                self.assertTrue(env['complete'])
                self.assertEqual(len(env['records']), 2)
                rec = env['records'][0]
                self.assertEqual(rec['platformSessions'], 20)
                self.assertEqual(rec['realAmountRub'], '100.0000')
                self.assertEqual(rec['realUnits'], 3)
                self.assertEqual(rec['scope'], 'shop')
                self.assertNotIn('sku', rec)
                self.assertNotIn('orders', rec)
                self.assertEqual(env['provenance']['original_denominators'], self.obj['coverage'])
                self.assertEqual(env['provenance']['sha256'], hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_selected_sku_never_uses_shop_totals(self):
        data = self.run_adapt(sku='001', offer_id='offer-001', product_id='0009')
        env = self.env(data)
        self.assertTrue(env['complete'])
        self.assertEqual(env['records'][0]['orders'], 2)
        self.assertEqual(env['records'][0]['realOrders'], 1)
        self.assertEqual(env['records'][0]['sku'], '001')
        self.assertNotIn('platformOrderedUnits', env['records'][0])
        self.assertEqual(data['products'], [{'store': 'demo', 'sku': '001',
                                            'offer_id': 'offer-001', 'product_id': '0009'}])

    def test_missing_sku_rows_not_fallback(self):
        self.obj['workbook']['skuDays'].pop('001')
        env = self.env(self.run_adapt(sku='001'))
        self.assertFalse(env['complete'])
        self.assertEqual(env['records'], [])
        self.assertIn('selected_source_unavailable', env['provenance']['missing_reasons'])

    def test_mismatched_scopes_rejected(self):
        for change in ({'store': 'other'}, {'archive_store': 'other'},
                       {'sku': '999'}, {'sku': '001', 'offer_id': 'wrong'},
                       {'offer_id': 'offer-001'}, {'store': ['demo']},
                       {'archive_kind': 'cockpit'}, {'sku': ['001']},
                       {'fixture': 'ignored.json'}, {'collect': False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_adapt(**change)
        with self.assertRaises(ValueError):
            self.run_adapt(command='ops compare')

    def test_missing_day_and_metric_are_not_zero(self):
        self.obj['netOrders']['days'].pop()
        self.obj['netOrders']['days'][0].pop('platformSessions')
        self.obj['netOrders']['days'][0]['realUnits'] = None
        env = self.env(self.run_adapt())
        self.assertFalse(env['complete'])
        self.assertEqual(len(env['records']), 1)
        self.assertNotIn('platformSessions', env['records'][0])
        self.assertIsNone(env['records'][0]['realUnits'])
        self.assertIn('missing_days', env['provenance']['missing_reasons'])

    def test_no_matching_window_is_partial(self):
        env = self.env(self.run_adapt(**{'from': '2026-11-01', 'to': '2026-11-02'}))
        self.assertFalse(env['complete'])
        self.assertEqual(env['records'], [])
        self.assertIn('archive_no_matching_records', env['error'])

    def test_observation_is_export_time_not_user_override(self):
        env = self.env(self.run_adapt(observed_at='2026-12-22T07:00:00Z'))
        self.assertEqual(env['observed_at'], self.obj['exportedAt'])
        with self.assertRaises(ValueError):
            self.run_adapt(observed_at='2026-12-20T00:00:00Z')
        self.obj['exportedAt'] = '2026-12-22T07:00:00'
        with self.assertRaises(ValueError):
            self.run_adapt()

    def test_history_excludes_later_observation_and_unclosed_day(self):
        env = self.env(self.run_adapt(as_of='2026-12-21T23:59:59Z'))
        self.assertEqual(env['records'], [])
        self.assertIn('history_unavailable', env['error'])
        self.obj['exportedAt'] = '2026-12-21T10:00:00+03:00'
        env = self.env(self.run_adapt(as_of='2026-12-21T12:00:00Z'))
        self.assertEqual([r['date'] for r in env['records']], ['2026-12-20'])
        self.assertFalse(env['complete'])

    def test_dates_and_timezone_not_assumed(self):
        for change in ({'tz': 'UTC'}, {'tz': None},
                       {'from': '2026-12-22', 'to': '2026-12-21'},
                       {'from': '20261220'}, {'to': None}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_adapt(**change)
        del self.obj['coverage']['latestClosedBusinessDate']
        self.assertFalse(self.env(self.run_adapt())['complete'])
        self.obj['netOrders']['days'][0].pop('date')
        with self.assertRaises(ValueError):
            self.run_adapt()

    def test_duplicate_days_and_inventory_rejected(self):
        obj = copy.deepcopy(self.obj)
        obj['netOrders']['days'].append(copy.deepcopy(obj['netOrders']['days'][0]))
        with self.assertRaises(ValueError):
            self.run_adapt(obj)
        obj = copy.deepcopy(self.obj)
        obj['skus'].append(copy.deepcopy(obj['skus'][0]))
        with self.assertRaises(ValueError):
            self.run_adapt(obj)

    def test_decimal_tokens_exact_and_bad_metrics_rejected(self):
        self.path.write_text(json.dumps(self.obj).replace('"123.4500"', '123.4500'), encoding='utf-8')
        env = self.env(adapt('ops daily', self.options))
        self.assertEqual(env['records'][0]['platformAmountRub'], '123.4500')
        for value in (True, 'NaN', 'https://invalid.example', {}, '1,000'):
            obj = copy.deepcopy(self.obj)
            obj['netOrders']['days'][0]['realUnits'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_adapt(obj)

    def test_unknown_and_private_fields_not_copied(self):
        self.obj['token'] = 'SECRET'
        self.obj['coverage']['private'] = 'SECRET'
        self.obj['netOrders']['days'][0]['buyer'] = 'SECRET'
        self.obj['netOrders']['days'][0]['reason'] = '/private/SECRET'
        text = json.dumps(self.run_adapt())
        for forbidden in ('SECRET', 'private title', 'private name', 'https://', str(self.path)):
            self.assertNotIn(forbidden, text)
        self.assertIn('unsafe_text_omitted:reason', text)

    def test_coverage_and_source_status_reduce_completeness(self):
        self.obj['coverage']['closedDays'] = 3
        env = self.env(self.run_adapt())
        self.assertFalse(env['complete'])
        self.assertIn('closed_days_count_mismatch', env['error'])
        self.obj['coverage']['closedDays'] = ['2026-12-20', '2026-12-21']
        self.assertTrue(self.env(self.run_adapt())['complete'])
        self.obj['netOrders']['days'][0]['status'] = 'partial'
        self.assertIn('source_status_not_complete:status', self.env(self.run_adapt())['error'])
        self.obj['coverage']['closedDays'] = ['2026-12-20', '2026-12-20']
        with self.assertRaises(ValueError):
            self.run_adapt()

    def test_options_are_not_mutated(self):
        self.path.write_text(json.dumps(self.obj), encoding='utf-8')
        before = copy.deepcopy(self.options)
        adapt('ops weekly', self.options)
        self.assertEqual(self.options, before)

    def test_file_boundary(self):
        self.path.write_text(json.dumps(self.obj), encoding='utf-8')
        alias = Path(self.tmp.name) / 'alias.json'
        alias.symlink_to(self.path)
        with self.assertRaises(ValueError):
            adapt('ops daily', dict(self.options, snapshot=str(alias)))
        directory = Path(self.tmp.name) / 'aliasdir'
        directory.symlink_to(self.tmp.name, target_is_directory=True)
        with self.assertRaises(ValueError):
            adapt('ops daily', dict(self.options, snapshot=str(directory / self.path.name)))
        with self.assertRaises(ValueError):
            adapt('ops daily', dict(self.options, snapshot=self.tmp.name))
        with self.assertRaises(ValueError):
            adapt('ops daily', dict(self.options, snapshot=str(Path(self.tmp.name) / 'missing')))
        self.path.write_bytes(b' ' * 20_000_001)
        with self.assertRaises(ValueError):
            adapt('ops daily', self.options)

    def test_json_boundary(self):
        for raw in ('[]', '{', '{"schema":1,"schema":2}', '{"x":NaN}'):
            self.path.write_text(raw, encoding='utf-8')
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                adapt('ops daily', self.options)

    def test_growth_contract_if_available(self):
        from growth import implementation as impl
        for sku in (None, '001'):
            opts = dict(self.options)
            if sku:
                opts['sku'] = sku
            data = self.run_adapt(**({'sku': sku} if sku else {}))
            opts.pop('snapshot')
            opts.pop('archive_kind')
            result = impl.handle('ops weekly', {}, opts, data)
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(len(result['sources'][0]['records']), 2)
            self.assertIn('sha256', result['sources'][0]['provenance'])


if __name__ == '__main__':
    unittest.main()
