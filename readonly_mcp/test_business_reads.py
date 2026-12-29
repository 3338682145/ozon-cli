"""Synthetic regressions for dedicated Seller read endpoints; no process/network."""
import copy
import unittest
from unittest.mock import patch

import readonly_mcp as m


# Independent expected metadata, not generated from the implementation registry.
CASES = {
    'Promos': ('GET', '/v1/actions', {}),
    'ActionsCandidates': ('POST', '/v2/actions/candidates', {'action_id': 1, 'last_id': '', 'limit': 100}),
    'ActionsProducts': ('POST', '/v2/actions/products', {'action_id': 1, 'limit': 100}),
    'WarehouseListV2': ('POST', '/v2/warehouse/list', {'limit': 100, 'cursor': '', 'warehouse_ids': [1]}),
    'SupplyOrderList': ('POST', '/v3/supply-order/list', {'filter': {}, 'limit': 100, 'sort_by': 'CREATED_AT', 'sort_dir': 'ASC'}),
    'SupplyOrderGet': ('POST', '/v3/supply-order/get', {'order_ids': [1]}),
    'SupplyOrderBundle': ('POST', '/v1/supply-order/bundle', {'bundle_ids': ['synthetic-bundle'], 'limit': 100}),
    'PostingAPI_GetFboPostingList': ('POST', '/v2/posting/fbo/list', {'filter': {'since': '2026-12-01T00:00:00Z', 'to': '2026-12-02T00:00:00Z'}, 'limit': 100, 'offset': 0, 'translit': False, 'with': {'financial_data': True}}),
    'PostingAPI_GetFboPosting': ('POST', '/v2/posting/fbo/get', {'posting_number': '001-01', 'translit': True}),
    'PostingAPI_GetFbsPostingUnfulfilledList': ('POST', '/v3/posting/fbs/unfulfilled/list', {'filter': {}, 'limit': 100, 'offset': 0}),
    'PostingAPI_GetFbsPostingListV3': ('POST', '/v3/posting/fbs/list', {'filter': {}, 'limit': 100, 'offset': 0}),
    'PostingAPI_GetFbsPostingV3': ('POST', '/v3/posting/fbs/get', {'posting_number': '001-01', 'with': {}}),
    'returnsList': ('POST', '/v1/returns/list', {'limit': 100, 'last_id': 0}),
    'FinanceAPI_FinanceCashFlowStatementList': ('POST', '/v1/finance/cash-flow-statement/list', {'page': 1, 'page_size': 1000, 'date': {'from': '2026-12-01', 'to': '2026-12-02'}, 'with_details': True}),
    'FinanceAPI_FinanceTransactionListV3': ('POST', '/v3/finance/transaction/list', {'page': 1, 'page_size': 1000, 'filter': {'date': {'from': '2026-12-01T00:00:00Z', 'to': '2026-12-02T00:00:00Z'}, 'posting_number': '001-01'}}),
}


class BusinessReadTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.overrides = {}
        self.response = {'ok': True, 'response': {'result': {'synthetic': []}}}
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
                    op = arguments['operation_id']
                    method, path, _ = CASES[op]
                    return {'operation_id': op, 'api': 'seller', 'method': method,
                            'path': path, 'safety': 'read', **owner.overrides}
                return copy.deepcopy(owner.response)

        env = patch.dict('os.environ', {'OZON_CLI_STORE': 'demo', 'OZON_CLIENT_ID': 'synthetic',
                                       'OZON_API_KEY': 'synthetic'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        transport = patch.object(m, '_TRANSPORT_FACTORY', Transport)
        transport.start()
        self.addCleanup(transport.stop)

    def test_all_endpoints_exact_metadata_and_one_request(self):
        self.assertEqual(len(CASES), 15)
        for op, (_, _, params) in CASES.items():
            with self.subTest(op=op):
                self.calls.clear()
                before = copy.deepcopy(params)
                self.assertEqual(m.seller_read('demo', op, params), self.response['response'])
                self.assertEqual(params, before)
                self.assertEqual(self.calls, [
                    ('ozon_describe_method', {'operation_id': op}),
                    ('ozon_call_method', {'operation_id': op, 'params': params})])

    def test_each_metadata_field_locked_for_every_endpoint(self):
        for op, (method, _, params) in CASES.items():
            for key, value in [('method', 'POST' if method == 'GET' else 'GET'),
                               ('operation_id', 'Write'), ('api', 'performance'),
                               ('path', '/write'), ('safety', 'write'), ('safety', None)]:
                with self.subTest(op=op, key=key, value=value):
                    self.calls.clear()
                    self.overrides = {key: value}
                    with self.assertRaises(m.AdapterError):
                        m.seller_read('demo', op, params)
                    self.assertEqual(len(self.calls), 1)

    def test_required_fields_and_unknown_fields_zero_transport(self):
        for op, (_, _, params) in CASES.items():
            bad = [{**params, 'confirm': True}, {**params, 'unknown': 1}]
            for required in m._BUSINESS_READS[op][1]:
                bad.append({k: v for k, v in params.items() if k != required})
            for body in bad:
                with self.subTest(op=op, body=body), self.assertRaises(m.AdapterError):
                    m.seller_read('demo', op, body)
        self.assertEqual(self.calls, [])

    def test_invalid_types_and_nested_confirmation_zero_transport(self):
        cases = [
            ('Promos', {'limit': 1}),
            ('ActionsCandidates', {'action_id': True}),
            ('ActionsProducts', {'action_id': 1, 'limit': 1001}),
            ('ActionsProducts', {'action_id': 1, 'limit': '100'}),
            ('WarehouseListV2', {'limit': 1, 'cursor': 1}),
            ('WarehouseListV2', {'limit': 1, 'warehouse_ids': [True]}),
            ('SupplyOrderGet', {'order_ids': []}),
            ('SupplyOrderGet', {'order_ids': ['1']}),
            ('SupplyOrderList', {'filter': [], 'limit': 1, 'sort_by': 'CREATED_AT'}),
            ('SupplyOrderList', {'filter': {}, 'limit': 1, 'sort_by': {}}),
            ('PostingAPI_GetFboPosting', {'posting_number': ''}),
            ('PostingAPI_GetFboPosting', {'posting_number': '001', 'translit': 1}),
            ('PostingAPI_GetFbsPostingV3', {'posting_number': '001', 'with': []}),
            ('PostingAPI_GetFbsPostingListV3', {'filter': {'deep': [{'confirm_stdin': True}]}, 'limit': 1, 'offset': 0}),
            ('PostingAPI_GetFbsPostingListV3', {'filter': {}, 'limit': 1, 'offset': -1}),
            ('returnsList', {'limit': 0}),
            ('returnsList', {'limit': 1, 'last_id': '0'}),
            ('FinanceAPI_FinanceTransactionListV3', {'page': True, 'page_size': 1}),
            ('FinanceAPI_FinanceTransactionListV3', {'page': 1, 'page_size': 1, 'filter': {'date': {'apply': True}}}),
            ('FinanceAPI_FinanceCashFlowStatementList', {'page': 1, 'page_size': 1, 'date': None}),
            ('FinanceAPI_FinanceCashFlowStatementList', {'page': 1, 'page_size': 1, 'date': {}, 'with_details': 'true'}),
        ]
        for op, params in cases:
            with self.subTest(op=op, params=params), self.assertRaises(m.AdapterError):
                m.seller_read('demo', op, params)
        self.assertEqual(self.calls, [])

    def test_bundle_strict_schema_zero_transport(self):
        valid = {'bundle_ids': ['synthetic'], 'limit': 100}
        bad = [
            {**valid, 'limit': x} for x in (0, 101, 1000, True, '100')
        ] + [{**valid, 'bundle_ids': x} for x in ([], ['b1', 'b2'], [1], [''], ['x\n'])]
        bad += [{**valid, 'last_id': 1}, {**valid, 'query': 'sku'},
                {**valid, 'confirm_write': True}, {**valid, 'item_tags_calculation': {}}]
        for params in bad:
            with self.subTest(params=params), self.assertRaises(m.AdapterError):
                m.seller_read('demo', 'SupplyOrderBundle', params)
        with self.assertRaises(m.AdapterError):
            m.seller_read('demo', 'SupplyOrderGet', {'order_ids': list(range(1, 52))})
        self.assertEqual(self.calls, [])

    def test_bundle_unsafe_missing_unknown_metadata_and_describe_failure_fail_closed(self):
        params = {'bundle_ids': ['synthetic'], 'limit': 100}
        for safety in ('write', 'destructive', 'unknown', None, True):
            self.calls.clear()
            self.overrides = {'safety': safety}
            with self.subTest(safety=safety), self.assertRaises(m.AdapterError):
                m.seller_read('demo', 'SupplyOrderBundle', params)
            self.assertEqual(self.calls, [('ozon_describe_method', {'operation_id': 'SupplyOrderBundle'})])
        self.calls.clear()
        self.overrides = {}
        self.failure = RuntimeError('PRIVATE')
        with self.assertRaises(m.AdapterError) as caught:
            m.seller_read('demo', 'SupplyOrderBundle', params)
        self.assertNotIn('PRIVATE', str(caught.exception))
        self.assertEqual(len(self.calls), 1)

    def test_optional_candidates_empty_and_original_call_not_widened(self):
        m.seller_read('demo', 'ActionsCandidates', {})
        self.assertEqual(len(self.calls), 2)
        self.calls.clear()
        self.assertEqual(len(m.OPERATIONS), 4)
        for op in CASES:
            with self.subTest(op=op), self.assertRaises(ValueError):
                m.call('demo', op, {})
        self.assertEqual(self.calls, [])

    def test_store_credentials_and_transport_failures_no_retry(self):
        with self.assertRaises(m.AdapterError):
            m.seller_read('other', 'Promos', {})
        with patch.dict('os.environ', {'OZON_API_KEY': ''}):
            with self.assertRaises(m.AdapterError):
                m.seller_read('demo', 'Promos', {})
        self.assertEqual(self.calls, [])
        self.failure = RuntimeError('synthetic-secret')
        with self.assertRaises(m.AdapterError) as caught:
            m.seller_read('demo', 'Promos', {})
        self.assertEqual(str(caught.exception), 'mcp_transport_failed')
        self.assertEqual(len(self.calls), 1)
        self.failure = None
        for response in ({}, {'ok': False}, {'ok': True, 'response': []}):
            self.calls.clear()
            self.response = response
            with self.assertRaises(m.AdapterError):
                m.seller_read('demo', 'Promos', {})
            self.assertEqual(len(self.calls), 2)


if __name__ == '__main__':
    unittest.main()
