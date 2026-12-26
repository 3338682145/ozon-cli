"""Optional OPS accrual typebook regressions; synthetic transport only."""
import json
import sys
import types
import unittest
from unittest.mock import Mock, call, patch

from finance_reads import collect


class AccrualTypesTests(unittest.TestCase):
    def setUp(self):
        self.error = type('AdapterError', (Exception,), {})
        self.read = Mock()
        module = types.ModuleType('readonly_mcp')
        module.seller_read, module.AdapterError = self.read, self.error
        patcher = patch.dict(sys.modules, {'readonly_mcp': module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.opts = {'live': 'seller', 'store': 'demo', 'from': '2026-12-01',
                     'to': '2026-12-01', 'tz': 'Europe/Moscow'}
        self.daily = {'accruals': [{'accrual_id': '001', 'date': '2026-12-01',
                      'accrued_category': 'commission',
                      'total_amount': {'amount': '-10.2300', 'currency': 'RUB'}}],
                      'last_id': ''}
        self.book = {'accrual_types': [{'id': '001', 'name': 'Commission',
                     'description': 'Synthetic commission', 'buyer': 'PRIVATE'}],
                     'api_key': 'SECRET'}

    def run_read(self, **updates):
        return collect('finance accruals', {**self.opts, **updates}, {})

    def test_opt_in_exact_call_and_allowlist(self):
        self.read.side_effect = [self.daily, self.book]
        data, meta = self.run_read(include='types')
        self.assertEqual(self.read.call_args_list, [
            call('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01'}),
            call('demo', 'GetFinanceAccrualTypes', {})])
        self.assertEqual(meta['status'], 'ok')
        book = meta['accrual_types']
        self.assertEqual(book['source'], 'seller_read')
        self.assertEqual(book['operation_id'], 'GetFinanceAccrualTypes')
        self.assertEqual(book['rows'], [{'id': '001', 'name': 'Commission',
                                        'description': 'Synthetic commission'}])
        self.assertEqual(data['finance']['accruals']['rows'][0]['amount'], '-10.2300')
        self.assertNotIn('PRIVATE', json.dumps((data, meta)))
        self.assertNotIn('SECRET', json.dumps((data, meta)))

    def test_unselected_does_not_read_typebook(self):
        self.read.return_value = self.daily
        _, meta = self.run_read()
        self.assertEqual(self.read.call_count, 1)
        self.assertNotIn('accrual_types', meta)

    def test_unknown_or_invalid_include_rejected_before_transport(self):
        for value in ('unknown', 'types,unknown', '', True, None, ['types', 'other']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_read(include=value)
        self.read.assert_not_called()

    def test_multiple_days_and_repeated_selection_read_types_once(self):
        self.read.side_effect = [self.daily, {'accruals': [], 'last_id': ''}, self.book]
        _, meta = self.run_read(to='2026-12-02', include=['types', 'types'])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(meta['pages'], 2)
        self.assertEqual(self.read.call_count, 3)
        self.assertEqual(self.read.call_args, call('demo', 'GetFinanceAccrualTypes', {}))

    def test_typebook_failure_keeps_accruals_partial_no_retry(self):
        failures = [self.error('SECRET'), RuntimeError('PRIVATE'), {},
                    {'result': self.book}, {'accrual_types': [None]},
                    {'accrual_types': [{'id': True, 'name': 'x', 'description': 'y'}]},
                    {'accrual_types': [{'id': 1, 'name': 'x'}]}]
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                self.read.reset_mock()
                self.read.side_effect = [self.daily, failure]
                data, meta = self.run_read(include='types')
                self.assertEqual(meta['status'], 'partial')
                self.assertEqual(len(data['finance']['accruals']['rows']), 1)
                self.assertEqual(self.read.call_count, 2)
                self.assertEqual(meta['accrual_types']['status'], 'partial')
                self.assertTrue(meta['accrual_types']['missing_reasons'])
                self.assertNotIn('SECRET', json.dumps((data, meta)))
                self.assertNotIn('PRIVATE', json.dumps((data, meta)))

    def test_invalid_or_incomplete_daily_data_never_reads_types(self):
        responses = [self.error('seller_http_404'), {},
                     {'accruals': [{'accrual_id': 'bad'}], 'last_id': ''},
                     {**self.daily, 'last_id': 'more'}]
        for response in responses:
            with self.subTest(response=type(response).__name__):
                self.read.reset_mock()
                self.read.side_effect = [response]
                _, meta = self.run_read(include='types', max_pages='1')
                self.assertNotEqual(meta['status'], 'ok')
                self.assertEqual(self.read.call_count, 1)
                self.assertNotIn('accrual_types', meta)

    def test_preflight_failure_no_requests_even_with_types(self):
        for updates in ({'as_of': '2026-12-02T00:00:00Z'}, {'sku': '001'},
                        {'tz': 'UTC'}, {'from': None}):
            _, meta = self.run_read(include='types', **updates)
            self.assertEqual(meta['status'], 'blocked')
        self.read.assert_not_called()

    def test_empty_valid_daily_and_empty_typebook(self):
        self.read.side_effect = [{'accruals': [], 'last_id': ''}, {'accrual_types': []}]
        _, meta = self.run_read(include='types')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(meta['accrual_types']['rows'], [])
        self.read.side_effect = [{'accruals': [], 'last_id': ''}, self.error('SECRET')]
        _, meta = self.run_read(include='types')
        self.assertEqual(meta['status'], 'partial')


if __name__ == '__main__':
    unittest.main()
