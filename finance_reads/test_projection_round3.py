"""Synthetic compatibility-view regressions. No network or credential access."""
import copy
import json
import os
import sys
import types
import unittest
from unittest.mock import Mock, patch

from finance_reads import collect


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.error = type('AdapterError', (Exception,), {})
        self.read = Mock()
        module = types.ModuleType('readonly_mcp')
        module.seller_read, module.AdapterError = self.read, self.error
        self.patcher = patch.dict(sys.modules, {'readonly_mcp': module})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.opts = {'live': 'seller', 'store': 'demo',
                     'from': '2026-12-01', 'to': '2026-12-01'}

    def item(self, identity='0001', day='2026-12-01', amount='-12.3400', currency='RUB'):
        return {'accrual_id': identity, 'date': day, 'accrued_category': 'commission',
                'total_amount': {'amount': amount, 'currency': currency},
                'posting': {'posting_number': '0007', 'products': [
                    {'sku': '001', 'quantity': 2}, {'sku': '002', 'quantity': 1}]}}

    def test_export_and_transactions_share_daily_source_not_retired_endpoint(self):
        for command in ('finance transactions', 'finance export'):
            with self.subTest(command=command):
                self.read.reset_mock()
                self.read.return_value = {'accruals': [self.item(), self.item('0002', amount='+1.00')],
                                          'last_id': ''}
                data, meta = collect(command, self.opts, {})
                env = data['finance']['transactions']
                self.assertEqual(meta['status'], 'ok')
                self.assertEqual(len(env['rows']), 2)  # not three SKU rows per accrual
                self.assertEqual([r['amount'] for r in env['rows']], ['-12.3400', '+1.00'])
                self.assertEqual([r['accrual_id'] for r in env['rows']], ['0001', '0002'])
                self.assertTrue(all('transaction_id' not in r for r in env['rows']))
                self.assertTrue(all(r['source_basis'] == 'seller_accrual_projection'
                                    and r['category'] == 'commission'
                                    and r['date'] == '2026-12-01' and r['currency'] == 'RUB'
                                    and r['posting'] == '0007' and r['source']
                                    for r in env['rows']))
                self.assertEqual(meta['source_basis'], env['source_basis'])
                self.assertFalse(meta['native_transaction_equivalence'])
                self.assertTrue(meta['timezone_defaulted'])
                self.assertTrue(meta['window']['timezone_defaulted'])
                self.assertEqual(meta['window']['tz'], 'Europe/Moscow')
                self.assertEqual(self.read.call_count, 1)
                self.assertEqual(self.read.call_args.args,
                                 ('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01'}))
                self.assertNotIn('FinanceTransactionListV3', json.dumps((data, meta)))

    def test_calendar_explicit_default_and_other_zone_zero_requests(self):
        self.read.return_value = {'accruals': [], 'last_id': ''}
        _, meta = collect('finance export', {**self.opts, 'tz': 'Europe/Moscow'}, {})
        self.assertFalse(meta['timezone_defaulted'])
        self.read.reset_mock()
        _, meta = collect('finance transactions', {**self.opts, 'tz': 'UTC'}, {})
        self.assertEqual(meta['status'], 'blocked')
        self.assertIn('accrual_business_timezone_not_supported', meta['missing_reasons'])
        self.read.assert_not_called()

    def test_pagination_dedup_days_and_partial_preserved(self):
        self.read.side_effect = [
            {'accruals': [self.item()], 'last_id': 'p2'},
            {'accruals': [self.item(), self.item('0002')], 'last_id': ''},
            self.error('seller_http_429')]
        data, meta = collect('finance export', {**self.opts, 'to': '2026-12-02'}, {})
        env = data['finance']['transactions']
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['duplicates_removed'], 1)
        self.assertEqual(len(env['rows']), 2)
        self.assertFalse(env['complete'])
        self.assertEqual(meta['days_completed'], 1)
        self.assertEqual(meta['pages'], 2)
        self.assertEqual(meta['missing_reasons'], ['seller_http_429'])
        self.assertEqual(self.read.call_count, 3)
        self.assertEqual([c.args[2] for c in self.read.call_args_list], [
            {'date': '2026-12-01'}, {'date': '2026-12-01', 'last_id': 'p2'},
            {'date': '2026-12-02'}])

    def test_currency_filter_is_exact_and_does_not_conceal_partial(self):
        self.read.side_effect = [
            {'accruals': [self.item(), self.item('0002', currency='CNY')], 'last_id': 'p2'},
            self.error('seller_http_500')]
        data, meta = collect('finance transactions', {**self.opts, 'currency': 'CNY'}, {})
        env = data['finance']['transactions']
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual([r['accrual_id'] for r in env['rows']], ['0002'])
        self.assertEqual(meta['coverage']['source_returned'], 2)
        self.assertEqual(meta['coverage']['returned'], 1)
        self.assertFalse(env['complete'])

    def test_unsupported_filters_do_not_silently_pass(self):
        for key in ('posting', 'type', 'scheme', 'campaign_id', 'action_id',
                    'warehouse_id', 'status', 'reason', 'date_field'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                collect('finance export', {**self.opts, key: 'unknown'}, {})
        self.read.assert_not_called()

    def test_schema_rejection_has_explicit_next_step_without_retry(self):
        self.read.side_effect = self.error('seller_schema_rejected')
        data, meta = collect('finance transactions', self.opts, {})
        self.assertEqual(meta['status'], 'blocked')
        self.assertEqual(meta['missing_reasons'], ['seller_schema_rejected'])
        self.assertEqual(data['finance']['transactions']['rows'], [])
        self.assertIn('OZON_CLI_ACCRUAL_TRANSPORT=direct', meta['next_step'])
        self.assertEqual(self.read.call_count, 1)
        self.assertEqual(self.read.call_args.args[1], 'GetFinanceAccrualByDay')

    def test_projection_delegates_transport_selection_without_changing_environment(self):
        # Exercise the boundary, not a direct HTTP client. Existing accrual tests
        # own validation of the actual explicit direct transport implementation.
        # patch.dict(sys.modules) restores module entries but not package
        # attributes. Patch the module resolved by collect's relative import,
        # not a potentially stale finance_reads.projection attribute.
        import importlib
        projection = importlib.import_module('finance_reads.projection')
        calls = []

        def daily(opts, store, limit, max_pages):
            calls.append((copy.deepcopy(opts), store, limit, max_pages,
                          os.environ.get('OZON_CLI_ACCRUAL_TRANSPORT')))
            return {'finance': {'accruals': {'rows': [], 'complete': True}}}, {
                'source': 'seller_read', 'status': 'ok', 'missing_reasons': [],
                'coverage': {}, 'pages': 1}

        with patch.dict(os.environ, {'OZON_CLI_ACCRUAL_TRANSPORT': 'direct'}), \
                patch.object(projection, 'collect_accruals', side_effect=daily):
            collect('finance export', self.opts, {})
            self.assertEqual(os.environ['OZON_CLI_ACCRUAL_TRANSPORT'], 'direct')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1:], ('demo', 1000, 10, 'direct'))
        self.assertEqual(calls[0][0]['tz'], 'Europe/Moscow')
        self.read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
