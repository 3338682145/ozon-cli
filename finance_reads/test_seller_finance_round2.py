"""Synthetic only: no actual readonly_mcp transport is imported by these tests."""
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from finance_reads import COMMAND_SET, collect


class FinanceSellerReadTests(unittest.TestCase):
    def setUp(self):
        self.error = type('AdapterError', (Exception,), {})
        self.read = Mock()
        module = types.ModuleType('readonly_mcp')
        module.seller_read = self.read
        module.AdapterError = self.error
        self.patch = patch.dict(sys.modules, {'readonly_mcp': module})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.opts = {'live': 'seller', 'store': 'demo', 'from': '2026-12-01',
                     'to': '2026-12-02', 'tz': 'Europe/Moscow'}

    def transaction(self, identity='001', **extra):
        return {'operation_id': identity, 'operation_date': '2026-12-01T12:00:00Z',
                'operation_type': 'sale', 'amount': '-10.2300', 'currency_code': 'RUB',
                'posting': {'posting_number': '0001', 'buyer': 'PRIVATE'},
                'api_key': 'SECRET', **extra}

    def accrual(self, identity='001', **extra):
        return {'accrual_id': identity, 'date': '2026-12-01',
                'accrued_category': 'sale',
                'total_amount': {'amount': '-10.2300', 'currency': 'RUB'},
                'posting': {'posting_number': '0001', 'buyer': 'PRIVATE'},
                'api_key': 'SECRET', **extra}

    def run_collect(self, command='finance transactions', **opts):
        defaults = {**self.opts, 'to': '2026-12-01'}
        if command == 'finance cashflow':
            defaults.update(tz='UTC', to='2026-12-02')
        return collect(command, {**defaults, **opts}, {})

    def test_contract_and_exact_signed_money(self):
        self.assertEqual(COMMAND_SET, {'finance transactions', 'finance cashflow',
                                       'finance accruals', 'finance export'})
        self.read.return_value = {'accruals': [self.accrual()], 'last_id': ''}
        data, meta = self.run_collect()
        row = data['finance']['transactions']['rows'][0]
        self.assertEqual(row['amount'], '-10.2300')
        self.assertEqual(row['accrual_id'], '001')
        self.assertNotIn('transaction_id', row)
        self.assertEqual(row['posting'], '0001')
        self.assertEqual(row['category'], 'sale')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(meta['source_basis'], 'seller_accrual_projection')
        self.assertEqual(data['finance']['transactions']['source_basis'], meta['source_basis'])
        self.assertNotIn('SECRET', json.dumps((data, meta)))
        self.assertNotIn('PRIVATE', json.dumps((data, meta)))
        self.assertEqual(self.read.call_args.args, (
            'demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01'}))

    def test_missing_dates_history_and_product_filter_zero_requests(self):
        for updates in ({'from': None}, {'as_of': '2026-12-03T00:00:00Z'}, {'sku': '001'}):
            with self.subTest(updates=updates):
                _, meta = self.run_collect(**updates)
                self.assertEqual(meta['status'], 'blocked')
        self.read.assert_not_called()

    def test_invalid_options_and_write_flags(self):
        for update in ({'apply': True}, {'source': 'mcp'}, {'fixture': 'x.json'},
                       {'store': ['a', 'b']}, {'max_pages': '0'}, {'cursor': ['a', 'b']},
                       {'from': '2026-12-04'}, {'tz': 'Not/AZone'}, {'live': 'performance'}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.run_collect(**update)
        self.read.assert_not_called()

    def test_row_overrides_are_flat(self):
        self.read.return_value = {'accruals': [], 'last_id': ''}
        _, meta = collect('finance transactions', {**self.opts, 'to': '2026-12-01'}, {'store': 'other'})
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(self.read.call_args.args[0], 'other')

    def test_pagination_and_partial_failure_no_retry_or_secret(self):
        self.read.side_effect = [
            {'accruals': [self.accrual()], 'last_id': 'page2'},
            self.error('SECRET credential')]
        data, meta = self.run_collect()
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(len(data['finance']['transactions']['rows']), 1)
        self.assertEqual(self.read.call_count, 2)
        self.assertNotIn('SECRET', json.dumps((data, meta)))

    def test_limits_and_duplicate_page(self):
        self.read.return_value = {'accruals': [self.accrual()], 'last_id': 'page2'}
        _, meta = self.run_collect(max_pages='1')
        self.assertIn('max_pages_reached', meta['missing_reasons'])
        self.read.reset_mock()
        _, meta = self.run_collect(limit='1')
        self.assertIn('limit_reached', meta['missing_reasons'])
        self.assertEqual(self.read.call_count, 1)
        self.read.reset_mock()
        _, meta = self.run_collect()
        self.assertIn('repeated_last_id', meta['missing_reasons'])
        self.assertEqual(self.read.call_count, 2)

    def test_empty_malformed_and_failed_responses(self):
        for response in ({'result': {}}, {'result': {'operations': 'bad'}}, None):
            self.read.return_value = response
            _, meta = self.run_collect()
            self.assertEqual(meta['status'], 'blocked')
        self.read.side_effect = self.error('SECRET')
        _, meta = self.run_collect()
        self.assertEqual(meta['missing_reasons'], ['seller_read_failed'])

    def test_no_currency_imputation_and_float_precision(self):
        self.read.return_value = {'accruals': [self.accrual(
            total_amount={'amount': -1.2, 'currency': None})], 'last_id': ''}
        data, meta = self.run_collect()
        self.assertIsNone(data['finance']['transactions']['rows'][0]['currency'])
        self.assertIn('currency_missing', meta['missing_reasons'])
        self.assertIn('source_float_precision_not_proven', meta['missing_reasons'])

    def test_cashflow_sections_never_inferred_as_accruals(self):
        self.read.return_value = {'result': {'cash_flows': [
            {'period': {'begin': '2026-12-01', 'end': '2026-12-02'},
             'details': {'accruals': '50', 'balance': '60'}}], 'page_count': 1}}
        data, meta = self.run_collect('finance cashflow')
        self.assertEqual(meta['status'], 'partial')
        self.assertIsNone(data['finance']['cashflow']['rows'][0]['amount'])
        self.assertNotIn('accruals', data['finance'])
        self.assertIn('cashflow_section_mapping_unavailable', meta['missing_reasons'])
        self.assertEqual(self.read.call_args.args[2]['date'], {
            'from': '2026-12-01T00:00:00Z', 'to': '2026-12-02T23:59:59Z'})

    def test_cashflow_explicit_amount(self):
        self.read.return_value = {'result': {'cash_flows': [
            {'period': {'begin': '2026-12-01', 'end': '2026-12-02'},
             'amount': '+10.20', 'currency_code': 'RUB'}], 'page_count': 1}}
        data, meta = self.run_collect('finance cashflow')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['finance']['cashflow']['rows'][0]['amount'], '+10.20')

    def test_posting_only_is_not_a_bounded_daily_read(self):
        with self.assertRaises(ValueError):
            self.run_collect(posting='0001', **{'from': None, 'to': None})
        self.read.assert_not_called()

    def test_unsupported_filter_combinations_send_nothing(self):
        for command, update in (
                ('finance transactions', {'posting': '0001'}),
                ('finance transactions', {'posting': '0001', 'from': None}),
                ('finance transactions', {'posting': '0001', 'to': None}),
                ('finance cashflow', {'posting': '0001'}),
                ('finance cashflow', {'type': 'all'}),
                ('finance transactions', {'type': ''}),
                ('finance transactions', {'posting': ''})):
            with self.subTest(command=command, update=update), self.assertRaises(ValueError):
                self.run_collect(command, **update)
        self.read.assert_not_called()

    def test_local_business_window_and_reject_legacy_enum(self):
        self.read.return_value = {'accruals': [], 'last_id': ''}
        with self.assertRaises(ValueError):
            self.run_collect(type='orders')
        self.read.assert_not_called()
        _, meta = self.run_collect()
        self.assertEqual(meta['window']['from_inclusive'], '2026-11-30T21:00:00+00:00')
        self.assertEqual(meta['window']['to_exclusive'], '2026-12-01T21:00:00+00:00')

    def test_adapter_error_allowlist_exact_match_for_both_methods(self):
        approved = ('method_metadata_not_approved', 'invalid_seller_params',
                    'seller_http_429', 'seller_http_500', 'seller_schema_rejected')
        rejected = ('SECRET credential', 'seller_http_429 SECRET',
                    'seller_http_42', 'seller_http_1234', 'seller_http_４２９',
                    'invalid_seller_params\n', 'seller_schema_rejected: SECRET')
        for command in COMMAND_SET:
            for code in approved + rejected:
                with self.subTest(command=command, code=code):
                    self.read.reset_mock()
                    self.read.side_effect = self.error(code)
                    data, meta = self.run_collect(
                        command, tz='UTC' if command == 'finance cashflow' else 'Europe/Moscow')
                    self.assertEqual(meta['status'], 'blocked')
                    self.assertEqual(meta['missing_reasons'], [
                        code if code in approved else 'seller_read_failed'])
                    self.assertEqual(self.read.call_count, 1)
                    self.assertNotIn('SECRET', json.dumps((data, meta)))

    def test_safe_adapter_failure_after_page_retains_known_rows(self):
        self.read.side_effect = [
            {'accruals': [self.accrual()], 'last_id': 'page2'},
            self.error('seller_http_429')]
        data, meta = self.run_collect()
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['missing_reasons'], ['seller_http_429'])
        self.assertEqual(len(data['finance']['transactions']['rows']), 1)
        self.assertEqual(self.read.call_count, 2)

    def test_existing_finance_handler_can_consume_snapshot(self):
        from finance import handle
        self.read.return_value = {'accruals': [self.accrual()], 'last_id': ''}
        data, _ = self.run_collect()
        result = handle('finance transactions', self.opts, {}, data)
        self.assertEqual(result['known_row_totals'], {'RUB': '-10.2300'})
        self.assertEqual(result['rows'][0]['accrual_id'], '001')
        self.assertNotIn('transaction_id', result['rows'][0])

    def test_historical_v3_snapshot_is_offline_only(self):
        from finance import handle
        item = self.transaction()
        snapshot = {'finance': {'transactions': {'complete': True, 'rows': [{
            'store': 'demo', 'transaction_id': str(item['operation_id']),
            'row_id': str(item['operation_id']), 'occurred_at': item['operation_date'],
            'amount': item['amount'], 'currency': item['currency_code'],
            'type': item['operation_type'], 'posting': item['posting']['posting_number']
        }]}}}
        result = handle('finance transactions', self.opts, {}, snapshot)
        self.assertEqual(result['known_row_totals'], {'RUB': '-10.2300'})
        self.assertEqual(result['rows'][0]['transaction_id'], '001')
        self.read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
