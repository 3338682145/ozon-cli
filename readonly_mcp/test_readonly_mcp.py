"""Synthetic tests: no subprocess, network, installed MCP or credentials used."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import readonly_mcp as m


class FakeTransport:
    calls = []
    responses = {}
    metadata = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def tool(self, name, arguments):
        self.calls.append((name, copy.deepcopy(arguments)))
        op = arguments['operation_id']
        if name == 'ozon_describe_method':
            return {'operation_id': op, 'api': 'seller', 'method': 'POST',
                    'path': m.OPERATIONS[op], 'safety': 'read', **self.metadata}
        return copy.deepcopy(self.responses.get(op, {'ok': True, 'response': {'items': []}}))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict('os.environ', {'OZON_CLI_STORE': 'demo', 'OZON_CLIENT_ID': 'synthetic',
                                            'OZON_API_KEY': 'not-a-key'}, clear=True)
        self.env.start()
        self.transport = patch.object(m, '_TRANSPORT_FACTORY', FakeTransport)
        self.transport.start()
        FakeTransport.calls = []
        FakeTransport.metadata = {}
        FakeTransport.responses = {m.BASE: {'ok': True, 'response': {'result': {'items': [
            {'id': 12, 'sku': '001', 'offer_id': 'x', 'name': 'Synthetic toy'}]}}}}
        self.addCleanup(self.env.stop)
        self.addCleanup(self.transport.stop)

    def test_resolve_retains_identity(self):
        result, meta = m.collect('product resolve', {'source': 'mcp'}, {'store': 'demo', 'sku': '001'})
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['products'][0]['sku'], '001')
        self.assertEqual(result['products'][0]['product_id'], '12')
        self.assertEqual(len(FakeTransport.calls), 2)

    def test_show_joins_unordered_and_preserves_values(self):
        FakeTransport.responses[m.BASE]['response'] = {'items': [
            {'id': 13, 'sku': '002', 'offer_id': 'y'}, {'id': 12, 'sku': '001', 'offer_id': 'x'}]}
        FakeTransport.responses[m.PRICES] = {'ok': True, 'response': {'items': [
            {'product_id': 12, 'price': '9.9900'}, {'product_id': 13, 'price': '2.00'}]}}
        result, meta = m.collect('product show', {'source': 'mcp', 'fields': 'base,prices'},
                                 {'store': 'demo', 'sku': ['001', '002']})
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['products'][1]['prices']['price'], '9.9900')
        sent = FakeTransport.calls[-1][1]
        self.assertEqual(sent['params'], {'filter': {'product_id': ['13', '12']}, 'limit': 100})
        self.assertEqual(set(sent), {'operation_id', 'params'})

    def test_partial_stocks_keeps_base_and_attributes(self):
        FakeTransport.responses[m.ATTRS] = {'ok': True, 'response': {'items': [
            {'id': 12, 'attributes': [{'id': 4191, 'values': [{'value': 'Toy description'}]}]}]}}
        FakeTransport.responses[m.STOCKS] = {'ok': False, 'error': 'synthetic permission denied'}
        result, meta = m.collect('product show', {'source': 'mcp', 'fields': 'base,attrs,stocks'},
                                 {'store': 'demo', 'sku': '001'})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(len(result['products']), 1)
        self.assertEqual(len(result['attributes']), 1)
        self.assertEqual(result['stocks'], [])
        self.assertIn('stocks:seller_denied_or_incomplete', result['missing_reasons'])

    def test_identifier_conflict(self):
        result, meta = m.collect('product resolve', {'source': 'mcp'},
                                 {'store': 'demo', 'sku': '001', 'offer_id': 'wrong'})
        self.assertEqual(result['products'], [])
        self.assertEqual(result['status'], 'blocked')

    def test_selection_and_flags_before_transport(self):
        for options in ({}, {'source': 'fixture'}, {'source': 'mcp', 'apply': True},
                        {'source': 'mcp', 'as_of': '2026-01-01T00:00:00Z'}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                m.collect('product show', options, {'store': 'demo', 'sku': '001'})
        self.assertEqual(FakeTransport.calls, [])

    def test_store_mismatch_before_transport(self):
        result, meta = m.collect('product resolve', {'source': 'mcp'}, {'store': 'other', 'sku': '001'})
        self.assertEqual(result['missing_reasons'], ['base:store_mismatch'])
        self.assertEqual(FakeTransport.calls, [])

    def test_exact_metadata_recheck_each_call(self):
        for key, value in [('api', 'performance'), ('method', 'GET'), ('safety', 'write'),
                           ('path', '/v3/product/import'), ('operation_id', 'different')]:
            FakeTransport.metadata = {key: value}
            FakeTransport.calls = []
            with self.subTest(key=key), self.assertRaises(m.AdapterError):
                m.call('demo', m.BASE, {'sku': ['001']})
            self.assertEqual(len(FakeTransport.calls), 1)

    def test_arbitrary_operations_and_confirmations_rejected(self):
        for op, params in [('Write', {}), (m.BASE, {'sku': ['001'], 'confirm': True}),
                           (m.BASE, {'sku': [{'confirm': True}]}),
                           (m.STOCKS, {'filter': {'product_id': ['12'], 'confirm': True}, 'limit': 1}),
                           (m.PRICES, {'filter': {'product_id': ['12']}, 'limit': True})]:
            with self.subTest(op=op, params=params), self.assertRaises(ValueError):
                m.call('demo', op, params)
        self.assertEqual(FakeTransport.calls, [])

    def test_missing_items_and_no_retry(self):
        FakeTransport.responses[m.BASE] = {'ok': True, 'response': {}}
        result, meta = m.collect('product resolve', {'source': 'mcp'}, {'store': 'demo', 'sku': '001'})
        self.assertEqual(result['missing_reasons'], ['base:response_items_missing'])
        self.assertEqual(len(FakeTransport.calls), 2)

    def test_binary_not_available(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict('os.environ', {'OZON_CLI_MCP_BIN': str(Path(directory) / 'not-mcp')}):
                with self.assertRaises(m.AdapterError):
                    with m._Transport():
                        self.fail('should not launch')

    def test_text_tool_content(self):
        transport = m._Transport()
        with patch.object(transport, 'rpc', return_value={'content': [
                {'type': 'text', 'text': json.dumps({'ok': True, 'response': {}})}]}):
            self.assertTrue(transport.tool('fake', {})['ok'])
        with patch.object(transport, 'rpc', return_value={'isError': True, 'content': []}):
            with self.assertRaises(m.AdapterError):
                transport.tool('fake', {})


if __name__ == '__main__':
    unittest.main()
