"""Accrual type read policy regressions; synthetic transport only."""
import copy
import types
import unittest
from unittest.mock import Mock, patch

import readonly_mcp as m


OP = 'GetFinanceAccrualTypes'
PATH = '/v1/finance/accrual/types'


class AccrualTypesTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.overrides = {}
        self.response = {'ok': True, 'response': {'result': [{'id': '001', 'name': 'synthetic'}]}}
        self.failure = None
        owner = self

        class Transport:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def tool(self, name, arguments):
                owner.calls.append((name, copy.deepcopy(arguments)))
                if owner.failure:
                    raise owner.failure
                if name == 'ozon_describe_method':
                    return {'operation_id': OP, 'api': 'seller', 'method': 'POST',
                            'path': PATH, 'safety': 'read', **owner.overrides}
                return copy.deepcopy(owner.response)

        env = patch.dict('os.environ', {'OZON_CLI_STORE': 'demo',
                                       'OZON_CLIENT_ID': 'synthetic',
                                       'OZON_API_KEY': 'synthetic'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        transport = patch.object(m, '_TRANSPORT_FACTORY', Transport)
        transport.start()
        self.addCleanup(transport.stop)

    def test_empty_object_exact_describe_then_single_standard_call(self):
        params = {}
        self.assertEqual(m.seller_read('demo', OP, params), self.response['response'])
        self.assertEqual(params, {})
        self.assertEqual(self.calls, [
            ('ozon_describe_method', {'operation_id': OP}),
            ('ozon_call_method', {'operation_id': OP, 'params': {}})])

    def test_only_empty_object_zero_transport_for_invalid_params(self):
        for params in (None, [], '', 0, False, {'limit': 1}, {'date': '2026-12-01'},
                       {'confirm': True}, {'filter': {'apply': True}},
                       {'params': {}}, {'unknown': None}):
            with self.subTest(params=params):
                with self.assertRaisesRegex(m.AdapterError, '^invalid_seller_params$'):
                    m.seller_read('demo', OP, params)
        self.assertEqual(self.calls, [])

    def test_exact_metadata_required_before_business_request(self):
        for key, value in [('operation_id', 'Other'), ('api', 'performance'),
                           ('method', 'GET'), ('path', PATH + '/'),
                           ('safety', 'write'), ('safety', None)]:
            with self.subTest(key=key, value=value):
                self.calls.clear()
                self.overrides = {key: value}
                with self.assertRaisesRegex(m.AdapterError, '^method_metadata_not_approved$'):
                    m.seller_read('demo', OP, {})
                self.assertEqual(self.calls, [('ozon_describe_method', {'operation_id': OP})])

    def test_direct_setting_never_selects_direct_for_types(self):
        direct = types.ModuleType('readonly_mcp._accrual_direct')
        direct.read_accrual = Mock(side_effect=AssertionError('direct is forbidden'))
        with patch.dict('sys.modules', {'readonly_mcp._accrual_direct': direct}):
            for mode in ('mcp', 'direct', 'unknown'):
                with self.subTest(mode=mode):
                    self.calls.clear()
                    with patch.dict('os.environ', {'OZON_CLI_ACCRUAL_TRANSPORT': mode}):
                        self.assertEqual(m.seller_read('demo', OP, {}), self.response['response'])
                    self.assertEqual([name for name, _ in self.calls],
                                     ['ozon_describe_method', 'ozon_call_method'])
        direct.read_accrual.assert_not_called()

    def test_generic_api_whitelist_not_expanded(self):
        self.assertNotIn(OP, m.OPERATIONS)
        with self.assertRaises(ValueError):
            m.call('demo', OP, {})
        self.assertEqual(self.calls, [])

    def test_identity_checks_before_transport(self):
        with self.assertRaisesRegex(m.AdapterError, '^store_mismatch$'):
            m.seller_read('other', OP, {})
        with patch.dict('os.environ', {'OZON_API_KEY': ''}):
            with self.assertRaisesRegex(m.AdapterError, '^credentials_missing$'):
                m.seller_read('demo', OP, {})
        self.assertEqual(self.calls, [])

    def test_failures_sanitized_and_no_retry(self):
        for response, reason in [
            ({}, 'seller_denied_or_incomplete'),
            ({'ok': True, 'response': []}, 'seller_denied_or_incomplete'),
            ({'ok': False, 'status_code': 429}, 'seller_http_429'),
            ({'ok': False, 'status_code': 503}, 'seller_http_503'),
            ({'error_type': 'OzonClientValidationError'}, 'seller_schema_rejected'),
        ]:
            with self.subTest(reason=reason):
                self.calls.clear()
                self.response = response
                with self.assertRaisesRegex(m.AdapterError, '^' + reason + '$'):
                    m.seller_read('demo', OP, {})
                self.assertEqual(len(self.calls), 2)
        self.calls.clear()
        self.failure = RuntimeError('synthetic-secret')
        with self.assertRaisesRegex(m.AdapterError, '^mcp_transport_failed$'):
            m.seller_read('demo', OP, {})
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()
