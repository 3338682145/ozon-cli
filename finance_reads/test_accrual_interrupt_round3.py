"""Synthetic interruption classifications; no HTTP or credential access."""
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from finance_reads import collect


class AccrualInterruptionTests(unittest.TestCase):
    def run_interruption(self, message, command='finance export', unexpected=False):
        error = type('AdapterError', (Exception,), {})
        responses = []
        for n in range(1, 8):
            day = '2026-12-%02d' % n
            responses.append({'accruals': [{
                'accrual_id': '00%d' % n, 'date': day,
                'accrued_category': 'commission',
                'total_amount': {'amount': '-1.2300', 'currency': 'RUB'},
            }], 'last_id': ''})
        responses.append((RuntimeError if unexpected else error)(message))
        read = Mock(side_effect=responses)
        module = types.ModuleType('readonly_mcp')
        module.seller_read, module.AdapterError = read, error
        with patch.dict(sys.modules, {'readonly_mcp': module}):
            data, meta = collect(command, {
                'live': 'seller', 'store': 'demo',
                'from': '2026-12-01', 'to': '2026-12-10',
                'tz': 'Europe/Moscow', 'max_pages': '20',
            }, {})
        key = 'accruals' if command == 'finance accruals' else 'transactions'
        env = data['finance'][key]
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['days_completed'], 7)
        self.assertEqual(meta['pages'], 7)
        self.assertEqual(len(env['rows']), 7)
        self.assertFalse(env['complete'])
        self.assertEqual(meta['interrupted_date'], '2026-12-08')
        self.assertEqual(meta['resume_from'], {'date': '2026-12-08', 'last_id': ''})
        self.assertIsInstance(env['next_cursor'], str)
        self.assertEqual(meta['next_cursor'], env['next_cursor'])
        self.assertEqual(read.call_count, 8)
        self.assertEqual([c.args for c in read.call_args_list], [
            ('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-%02d' % n})
            for n in range(1, 9)])
        return data, meta

    def test_direct_fixed_errors_survive_day_eight_without_retry(self):
        codes = (
            'credentials_missing', 'accrual_timeout', 'accrual_http_failed',
            'accrual_encoding_unsupported', 'accrual_response_invalid',
            'accrual_response_too_large', 'accrual_transport_failed',
            'method_metadata_not_approved', 'invalid_seller_params',
            'seller_schema_rejected', 'seller_http_429', 'accrual_http_503',
        )
        for command in ('finance accruals', 'finance transactions', 'finance export'):
            for code in codes:
                with self.subTest(command=command, code=code):
                    _, meta = self.run_interruption(code, command)
                    self.assertEqual(meta['missing_reasons'], [code])

    def test_unknown_or_decorated_error_text_is_not_exported(self):
        for message in ('SECRET buyer text', 'accrual_timeout SECRET',
                        'seller_http_429\nSECRET', 'seller_http_１２３',
                        'seller_http_4290', 'accrual_new_secret',
                        'accrual_http_503 SECRET'):
            with self.subTest(message=message):
                data, meta = self.run_interruption(message)
                self.assertEqual(meta['missing_reasons'], ['seller_read_failed'])
                self.assertNotIn(message, json.dumps((data, meta)))

    def test_unexpected_exception_remains_generic(self):
        data, meta = self.run_interruption('SECRET', unexpected=True)
        self.assertEqual(meta['missing_reasons'], ['seller_read_unexpected_failure'])
        self.assertNotIn('SECRET', json.dumps((data, meta)))

    def test_interrupted_page_cursor_is_preserved(self):
        error = type('AdapterError', (Exception,), {})
        read = Mock(side_effect=[{
            'accruals': [{'accrual_id': '001', 'date': '2026-12-08',
                         'accrued_category': 'commission',
                         'total_amount': {'amount': '-2', 'currency': 'RUB'}}],
            'last_id': 'page-two',
        }, error('accrual_timeout')])
        module = types.ModuleType('readonly_mcp')
        module.seller_read, module.AdapterError = read, error
        with patch.dict(sys.modules, {'readonly_mcp': module}):
            data, meta = collect('finance export', {
                'live': 'seller', 'store': 'demo',
                'from': '2026-12-08', 'to': '2026-12-09',
            }, {})
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['days_completed'], 0)
        self.assertEqual(meta['resume_from'], {'date': '2026-12-08', 'last_id': 'page-two'})
        self.assertIsInstance(data['finance']['transactions']['next_cursor'], str)
        self.assertEqual(data['finance']['transactions']['next_cursor'], meta['next_cursor'])
        self.assertEqual(read.call_count, 2)
        self.assertEqual(read.call_args.args[2], {'date': '2026-12-08', 'last_id': 'page-two'})


if __name__ == '__main__':
    unittest.main()
