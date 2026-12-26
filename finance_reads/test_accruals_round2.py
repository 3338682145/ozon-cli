"""Synthetic daily-accrual and section-schema regression tests; no network."""
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from finance_reads import collect


class AccrualReadTests(unittest.TestCase):
    def setUp(self):
        self.error = type('AdapterError', (Exception,), {})
        self.read = Mock()
        module = types.ModuleType('readonly_mcp')
        module.seller_read, module.AdapterError = self.read, self.error
        self.patch = patch.dict(sys.modules, {'readonly_mcp': module})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.opts = {'live': 'seller', 'store': 'demo', 'from': '2026-12-01',
                     'to': '2026-12-01', 'tz': 'Europe/Moscow'}

    def item(self, identity='001', **extra):
        return {'accrual_id': identity, 'date': '2026-12-01',
                'accrued_category': 'commission',
                'total_amount': {'amount': '-10.2300', 'currency': 'RUB'},
                'posting': {'posting_number': '0007', 'buyer': 'PRIVATE', 'products': [
                    {'sku': '001', 'quantity': 2, 'secret': 'PRIVATE'},
                    {'sku': '002', 'quantity': 1}]}, 'api_key': 'SECRET', **extra}

    def run_read(self, **opts):
        return collect('finance accruals', {**self.opts, **opts}, {})

    def test_daily_pagination_and_next_day_exact_schema(self):
        self.read.side_effect = [
            {'accruals': [self.item()], 'last_id': 'next-01'},
            {'accruals': [self.item('002')], 'last_id': ''},
            {'accruals': [], 'last_id': ''}]
        data, meta = self.run_read(to='2026-12-02')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(meta['days_completed'], 2)
        calls = [call.args for call in self.read.call_args_list]
        self.assertEqual(calls, [
            ('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01'}),
            ('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01', 'last_id': 'next-01'}),
            ('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-02'})])
        row = data['finance']['accruals']['rows'][0]
        self.assertEqual(row['accrual_id'], '001')
        self.assertEqual(row['amount'], '-10.2300')
        self.assertEqual(row['posting'], '0007')
        self.assertEqual(row['products'], [{'sku': '001', 'quantity': 2}, {'sku': '002', 'quantity': 1}])
        self.assertNotIn('sku', row)
        self.assertNotIn('occurred_at', row)
        self.assertNotIn('transactions', data['finance'])
        self.assertNotIn('SECRET', json.dumps((data, meta)))
        self.assertNotIn('PRIVATE', json.dumps((data, meta)))
        from finance import handle
        result = handle('finance accruals', {**self.opts, 'to': '2026-12-02'}, {}, data)
        self.assertEqual(result['known_row_totals'], {'RUB': '-20.4600'})

    def test_duplicate_id_dedup_and_conflicting_id_excluded(self):
        for second, conflict in ((self.item(), False),
                                 (self.item(total_amount={'amount': '+9', 'currency': 'RUB'}), True)):
            self.read.side_effect = [
                {'accruals': [self.item()], 'last_id': 'p2'},
                {'accruals': [second], 'last_id': ''}]
            data, meta = self.run_read()
            self.assertEqual(len(data['finance']['accruals']['rows']), 0 if conflict else 1)
            self.assertEqual('conflicting_accrual_id' in meta['missing_reasons'], conflict)
            if not conflict:
                self.assertEqual(meta['duplicates_removed'], 1)

    def test_bounds_and_repeated_cursor(self):
        self.read.return_value = {'accruals': [self.item()], 'last_id': 'same'}
        _, meta = self.run_read(max_pages='1')
        self.assertIn('max_pages_reached', meta['missing_reasons'])
        self.read.reset_mock()
        _, meta = self.run_read()
        self.assertIn('repeated_last_id', meta['missing_reasons'])
        self.assertEqual(self.read.call_count, 2)
        self.read.reset_mock()
        _, meta = self.run_read(limit='1')
        self.assertIn('limit_reached', meta['missing_reasons'])
        self.assertEqual(self.read.call_count, 1)

    def test_limit_within_source_page(self):
        self.read.return_value = {'accruals': [self.item(), self.item('002')], 'last_id': ''}
        data, meta = self.run_read(limit='1')
        self.assertEqual(len(data['finance']['accruals']['rows']), 1)
        self.assertIn('limit_reached', meta['missing_reasons'])

    def test_missing_fields_and_shape_partial(self):
        for changed in ({'total_amount': {}}, {'accrued_category': None},
                        {'total_amount': {'amount': 1.2, 'currency': 'RUB'}},
                        {'date': None}, {'accrual_id': None}):
            self.read.return_value = {'accruals': [self.item(**changed)], 'last_id': ''}
            _, meta = self.run_read()
            self.assertNotEqual(meta['status'], 'ok')
        for response in ({'result': {'accruals': [], 'last_id': ''}},
                         {'accruals': [], 'last_id': 3}, {'accruals': []}):
            self.read.return_value = response
            _, meta = self.run_read()
            self.assertIn('response_shape_invalid', meta['missing_reasons'])

    def test_zero_requests_for_unsupported_history_and_ownership(self):
        for update in ({'sku': '001'}, {'as_of': '2026-12-03T00:00:00Z'},
                       {'tz': 'UTC'}, {'from': None}):
            _, meta = self.run_read(**update)
            self.assertEqual(meta['status'], 'blocked')
        for update in ({'apply': True}, {'type': 'x'}, {'posting': '007'},
                       {'max_pages': '0'}, {'from': '2026-12-03'}):
            with self.assertRaises(ValueError):
                self.run_read(**update)
        self.read.assert_not_called()

    def test_error_after_known_rows_no_retry_or_fallback(self):
        self.read.side_effect = [{'accruals': [self.item()], 'last_id': 'p2'},
                                 self.error('seller_http_404')]
        data, meta = self.run_read()
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['missing_reasons'], ['seller_http_404'])
        self.assertEqual(len(data['finance']['accruals']['rows']), 1)
        self.assertEqual(self.read.call_count, 2)
        self.assertTrue(all(c.args[1] == 'GetFinanceAccrualByDay' for c in self.read.call_args_list))

    def test_transaction_404_does_not_call_retired_endpoint_or_retry(self):
        self.read.side_effect = self.error('seller_http_404')
        for command in ('finance transactions', 'finance export'):
            self.read.reset_mock()
            _, meta = collect(command, self.opts, {})
            self.assertEqual(meta['missing_reasons'], ['seller_http_404'])
            self.assertEqual(self.read.call_count, 1)
            self.assertEqual(self.read.call_args.args[1], 'GetFinanceAccrualByDay')
            self.assertEqual(meta['source_basis'], 'seller_accrual_projection')

    def test_cashflow_components_retained_without_total_or_invented_time(self):
        components = {'commission_amount': '-2.00', 'item_delivery_and_return_amount': '-3',
                      'orders_amount': '+20.000', 'returns_amount': '-5', 'services_amount': '-1'}
        self.read.return_value = {'result': {'cash_flows': [
            {'currency_code': 'RUB', 'period': {'begin': '2026-12-01', 'end': '2026-12-01'},
             **components, 'buyer': 'PRIVATE'}], 'page_count': 1}}
        data, meta = collect('finance cashflow', {**self.opts, 'tz': 'UTC'}, {})
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['cashflow_sections'][0]['components'], components)
        row = data['finance']['cashflow']['rows'][0]
        self.assertIsNone(row['amount'])
        self.assertNotIn('occurred_at', row)
        self.assertNotIn('PRIVATE', json.dumps((data, meta)))


if __name__ == '__main__':
    unittest.main()
