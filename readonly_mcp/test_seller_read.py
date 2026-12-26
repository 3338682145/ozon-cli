"""Synthetic-only communication seam regressions; no MCP process is started."""
import copy
import datetime as dt
import unittest
from unittest.mock import patch

import readonly_mcp as m


class Transport:
    calls = []
    overrides = {}
    response = {'ok': True, 'response': {'result': []}}
    failure = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def tool(self, name, arguments):
        self.calls.append((name, copy.deepcopy(arguments)))
        if self.failure:
            raise self.failure
        op = arguments['operation_id']
        if name == 'ozon_describe_method':
            path = m.OPERATIONS[op] if op in m.OPERATIONS else m._SELLER_READS[op][0]
            return {'operation_id': op, 'api': 'seller', 'method': 'POST',
                    'path': path, 'safety': 'read', **self.overrides}
        return copy.deepcopy(self.response)


class SellerReadTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict('os.environ', {'OZON_CLI_STORE': 'demo',
                         'OZON_CLIENT_ID': 'synthetic', 'OZON_API_KEY': 'synthetic'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        transport = patch.object(m, '_TRANSPORT_FACTORY', Transport)
        transport.start()
        self.addCleanup(transport.stop)
        Transport.calls = []
        Transport.overrides = {}
        Transport.failure = None
        Transport.response = {'ok': True, 'response': {'result': []}}

    def test_all_added_operations_exact_request_and_raw_response(self):
        examples = {
            'DescriptionCategoryAPI_GetTree': {},
            'DescriptionCategoryAPI_GetAttributes': {'description_category_id': 1, 'type_id': 2},
            'DescriptionCategoryAPI_GetAttributeValues': {'attribute_id': 3, 'description_category_id': 1,
                'limit': 50, 'type_id': 2, 'last_value_id': 0, 'language': 'EN'},
            'DescriptionCategoryAPI_SearchAttributeValues': {'attribute_id': 3, 'description_category_id': 1,
                'limit': 50, 'type_id': 2, 'value': 'synthetic'},
            'ProductAPI_GetImportProductsInfo': {'task_id': 4},
            'ProductAPI_GetProductList': {'filter': {'offer_id': ['001'], 'visibility': 'ALL'}, 'limit': 100, 'last_id': ''},
            'ProductAPI_GetProductRatingBySku': {'skus': ['001', 2]},
        }
        for op, params in examples.items():
            with self.subTest(op=op):
                Transport.calls = []
                before = copy.deepcopy(params)
                self.assertEqual(m.seller_read('demo', op, params), {'result': []})
                self.assertEqual(params, before)
                self.assertEqual(Transport.calls, [
                    ('ozon_describe_method', {'operation_id': op}),
                    ('ozon_call_method', {'operation_id': op, 'params': params})])

    def test_original_four_delegate_without_widening_call(self):
        for op in m.OPERATIONS:
            params = {'sku': ['001']} if op == m.BASE else {'filter': {'product_id': ['12']}, 'limit': 1}
            with patch.object(m, 'call', return_value={'items': []}) as call:
                self.assertEqual(m.seller_read('demo', op, params), {'items': []})
                call.assert_called_once_with('demo', op, params)
        for op in m._SELLER_READS:
            with self.assertRaises(ValueError):
                m.call('demo', op, {})
        self.assertEqual(Transport.calls, [])

    def test_invalid_params_zero_transport(self):
        cases = [
            ('Write', {}), ([], {}),
            ('ProductAPI_GetImportProductsInfo', {}),
            ('ProductAPI_GetImportProductsInfo', {'task_id': True}),
            ('ProductAPI_GetImportProductsInfo', {'task_id': '1'}),
            ('ProductAPI_GetImportProductsInfo', {'task_id': 1, 'confirm': True}),
            ('DescriptionCategoryAPI_GetAttributes', {'description_category_id': 1}),
            ('DescriptionCategoryAPI_GetTree', {'language': {'confirm': True}}),
            ('DescriptionCategoryAPI_GetAttributeValues', {'attribute_id': 1, 'description_category_id': 2, 'type_id': 3, 'limit': 0}),
            ('DescriptionCategoryAPI_SearchAttributeValues', {'attribute_id': 1, 'description_category_id': 2, 'type_id': 3, 'limit': 5, 'value': ''}),
            ('ProductAPI_GetProductRatingBySku', {'skus': []}),
            ('ProductAPI_GetProductRatingBySku', {'skus': [True]}),
            ('ProductAPI_GetProductRatingBySku', {'skus': [{'confirm': True}]}),
            ('ProductAPI_GetProductList', {'filter': {'confirm': True}}),
            ('ProductAPI_GetProductList', {'filter': {'product_id': ['1'], 'visibility': 'WRITE'}}),
            ('ProductAPI_GetProductList', {'filter': {'product_id': [{'confirm': True}]}}),
            ('ProductAPI_GetProductList', {'limit': 1001}),
            (m.BASE, {'sku': ['001'], 'confirm': True}),
        ]
        for op, params in cases:
            with self.subTest(op=op, params=params), self.assertRaises(m.AdapterError):
                m.seller_read('demo', op, params)
        self.assertEqual(Transport.calls, [])

    def test_metadata_fail_closed_including_get(self):
        for key, value in [('api', 'performance'), ('operation_id', 'Write'),
                           ('method', 'GET'), ('path', '/write'), ('safety', 'write'), ('safety', None)]:
            Transport.calls = []
            Transport.overrides = {key: value}
            with self.subTest(key=key, value=value), self.assertRaises(m.AdapterError):
                m.seller_read('demo', 'DescriptionCategoryAPI_GetTree', {})
            self.assertEqual(len(Transport.calls), 1)

    def test_store_and_credentials_fail_before_transport(self):
        with self.assertRaises(m.AdapterError):
            m.seller_read('other', 'DescriptionCategoryAPI_GetTree', {})
        with patch.dict('os.environ', {'OZON_API_KEY': ''}):
            with self.assertRaises(m.AdapterError):
                m.seller_read('demo', 'DescriptionCategoryAPI_GetTree', {})
        self.assertEqual(Transport.calls, [])

    def test_failures_no_retry_or_sensitive_exception_text(self):
        Transport.failure = RuntimeError('synthetic-secret-or-buyer-text')
        with self.assertRaises(m.AdapterError) as caught:
            m.seller_read('demo', 'DescriptionCategoryAPI_GetTree', {})
        self.assertEqual(str(caught.exception), 'mcp_transport_failed')
        self.assertEqual(len(Transport.calls), 1)
        Transport.failure = None
        for response in ({'ok': False}, {'ok': True, 'response': []}, {}):
            Transport.calls = []
            Transport.response = response
            with self.assertRaises(m.AdapterError):
                m.seller_read('demo', 'DescriptionCategoryAPI_GetTree', {})
            self.assertEqual(len(Transport.calls), 2)

    def test_collect_live_tuple_and_no_data_blocked(self):
        Transport.response = {'ok': True, 'response': {'items': [{'id': 12, 'sku': '001'}]}}
        data, meta = m.collect('product resolve', {'live': 'seller'}, {'store': 'demo', 'sku': '001'})
        self.assertEqual(data['products'][0]['sku'], '001')
        self.assertEqual(meta['status'], 'ok')
        self.assertIsInstance(meta['source'], str)
        self.assertEqual(meta['missing_reasons'], [])
        self.assertEqual(dt.datetime.fromisoformat(meta['observed_at']).utcoffset(), dt.timedelta(0))
        self.assertEqual(m.COMMAND_SET, {'product show', 'product resolve'})
        Transport.response = {'ok': True, 'response': {'items': []}}
        data, meta = m.collect('product resolve', {'live': 'seller'}, {'store': 'demo', 'sku': '001'})
        self.assertEqual(data['products'], [])
        self.assertEqual(meta['status'], 'blocked')
        self.assertIn('product_not_found', meta['missing_reasons'])

    def test_live_rejects_mixed_sources_before_transport(self):
        for options in ({'live': 'seller', 'fixture': 'x'}, {'live': 'seller', 'source': 'mcp'},
                        {'live': 'other'}, {'live': 'seller', 'apply': True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                m.collect('product resolve', options, {'store': 'demo', 'sku': '001'})
        self.assertEqual(Transport.calls, [])


if __name__ == '__main__':
    unittest.main()
