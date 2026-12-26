"""Synthetic accrual and legacy error-contract regressions; no I/O transport."""
import copy
import unittest
from unittest.mock import patch

import readonly_mcp as m


class AccrualReadTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.metadata = {}
        self.result = {'ok': True, 'response': {'items': [], 'last_id': 'next'}}
        self.error = None
        owner = self

        class Transport:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def tool(self, name, arguments):
                owner.calls.append((name, copy.deepcopy(arguments)))
                op = arguments['operation_id']
                if name == 'ozon_describe_method':
                    path = m.OPERATIONS[op] if op in m.OPERATIONS else '/v1/finance/accrual/by-day'
                    return {'operation_id': op, 'api': 'seller', 'method': 'POST',
                            'path': path, 'safety': 'read', **owner.metadata}
                if owner.error:
                    raise m.AdapterError(owner.error)
                return copy.deepcopy(owner.result)

        for mocked in (
            patch.dict('os.environ', {'OZON_CLI_STORE': 'demo', 'OZON_CLIENT_ID': 'fake',
                                      'OZON_API_KEY': 'fake'}, clear=True),
            patch.object(m, '_TRANSPORT_FACTORY', Transport),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_accrual_exact_request_and_no_generic_expansion(self):
        op = 'GetFinanceAccrualByDay'
        for params in ({'date': '2024-02-29'}, {'date': '2026-12-01', 'last_id': ''},
                       {'date': '2026-12-01', 'last_id': '000next'}):
            self.calls.clear()
            before = copy.deepcopy(params)
            self.assertEqual(m.seller_read('demo', op, params), self.result['response'])
            self.assertEqual(params, before)
            self.assertEqual(self.calls, [
                ('ozon_describe_method', {'operation_id': op}),
                ('ozon_call_method', {'operation_id': op, 'params': params})])
        self.calls.clear()
        with self.assertRaises(ValueError):
            m.call('demo', op, {'date': '2026-12-01'})
        self.assertEqual(self.calls, [])
        self.assertEqual(len(m.OPERATIONS), 4)

    def test_invalid_accrual_zero_calls(self):
        bodies = [{}, {'date': '2026-12-01', 'confirm': True}]
        bodies += [{'date': value} for value in (
            None, True, 20261201, {}, [], '', '2026-1-01', '20261201',
            '2026-02-29', '0000-01-01', '2026-13-01', '2026-12-01T00:00:00Z',
            ' 2026-12-01', '2026-12-01\n', '２０２６-12-01')]
        bodies += [{'date': '2026-12-01', 'last_id': value}
                   for value in (None, 1, True, {}, [], 'bad\n', 'x' * 4097)]
        for body in bodies:
            with self.subTest(body=body), self.assertRaises(m.AdapterError) as caught:
                m.seller_read('demo', 'GetFinanceAccrualByDay', body)
            self.assertEqual(str(caught.exception), 'invalid_seller_params')
        self.assertEqual(self.calls, [])

    def test_accrual_metadata_must_match_before_call(self):
        for key, value in [('safety', 'write'), ('safety', None), ('method', 'GET'),
                           ('path', '/v1/finance/other'), ('api', 'performance'),
                           ('operation_id', 'other')]:
            self.calls.clear()
            self.metadata = {key: value}
            with self.assertRaises(m.AdapterError) as caught:
                m.seller_read('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01'})
            self.assertEqual(str(caught.exception), 'method_metadata_not_approved')
            self.assertEqual(len(self.calls), 1)

    def test_legacy_four_keep_error_contract_dedicated_read_keeps_categories(self):
        cases = [({'ok': False, 'error': 'PRIVATE'}, 'seller_schema_rejected'),
                 ({'ok': False, 'status_code': 429}, 'seller_http_429')]
        for result, category in cases:
            self.result = result
            for op in m.OPERATIONS:
                params = {'sku': ['001']} if op == m.BASE else {
                    'filter': {'product_id': ['12']}, 'limit': 1}
                for invoke in (m.call, m.seller_read):
                    for error in (None, category):
                        self.calls.clear()
                        self.error = error
                        with self.assertRaises(m.AdapterError) as caught:
                            invoke('demo', op, params)
                        self.assertEqual(str(caught.exception), 'seller_denied_or_incomplete')
                        self.assertEqual(len(self.calls), 2)
            self.error = None
            self.calls.clear()
            with self.assertRaises(m.AdapterError) as caught:
                m.seller_read('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01'})
            self.assertEqual(str(caught.exception), category)
            self.assertEqual(len(self.calls), 2)


if __name__ == '__main__':
    unittest.main()
