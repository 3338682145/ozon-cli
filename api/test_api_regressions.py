"""Second-round regressions: synthetic metadata and mocked adapter only."""
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from api import handle, build_request


class IntegrationRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.package = self.root / 'src' / 'ozon_mcp'
        (self.package / 'data').mkdir(parents=True)
        (self.package / 'knowledge').mkdir()
        self.operations = {
            'ProductAPI_GetProductInfoList': '/v3/product/info/list',
            'ProductAPI_GetProductAttributesV4': '/v4/product/info/attributes',
            'ProductAPI_GetProductInfoStocks': '/v4/product/info/stocks',
            'ProductAPI_GetProductInfoPrices': '/v5/product/info/prices',
        }
        self.spec = {'paths': {path: {'post': {'operationId': op}} for op, path in self.operations.items()}}
        self.spec['paths']['/v1/seller/info'] = {'post': {'operationId': 'SellerInfo'}}
        self.save()
        (self.package / 'knowledge' / 'workflows.yaml').write_text(
            '- name: sync_orders_fbs\n  description: includes sync_orders_fbo\n  steps:\n    - call: read\n'
            '- name: sync_orders_fbo\n  description: other\n', encoding='utf-8')
        self.options = {'mcp_root': str(self.root), 'store': 'demo', 'api': 'seller'}
        self.adapter = types.ModuleType('readonly_mcp')
        self.adapter.AdapterError = type('AdapterError', (Exception,), {})
        self.adapter.call = Mock(return_value={'items': []})
        self.modules = patch.dict('sys.modules', {'readonly_mcp': self.adapter})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def save(self):
        (self.package / 'data' / 'seller_swagger.json').write_text(json.dumps(self.spec), encoding='utf-8')

    def call(self, row=None, options=None, data=None):
        return handle('api call', options if options is not None else {**self.options, 'source': 'mcp'},
                      row if row is not None else {'method': 'ProductAPI_GetProductInfoList', 'params': {'sku': ['001']}},
                      {} if data is None else data)

    def test_repository_and_package_roots(self):
        for root in (self.root, self.package):
            options = {**self.options, 'mcp_root': str(root)}
            result = handle('api describe', options, {'method': 'SellerInfo'}, {})
            self.assertEqual(result['items'][0]['http_method'], 'POST')
            self.assertTrue(result['items'][0]['safe_readonly'])
            self.assertEqual(Path(result['source']), self.package / 'data' / 'seller_swagger.json')
            workflow = handle('api workflow', options, {'workflow': 'sync_orders_fbs'}, {})
            self.assertEqual(workflow['status'], 'ok')
            self.assertNotIn('- name: sync_orders_fbo', workflow['content'])
            self.assertIn('    - call: read', workflow['content'])
        self.assertEqual(handle('api workflow', self.options, {'workflow': 'sync_orders'}, {})['status'], 'partial')
        build_request(self.spec, 'seller', 'SellerInfo', store='demo')
        wrong = {'paths': {'/v1/seller/info': {'get': {'operationId': 'SellerInfo', 'x-cli-mode': 'R'}}}}
        with self.assertRaises(ValueError):
            build_request(wrong, 'seller', 'SellerInfo', store='demo')

    def test_installed_and_default_source_detection(self):
        options = {'store': 'demo'}
        installed = types.SimpleNamespace(submodule_search_locations=[str(self.package)])
        with patch('api.Path.home', return_value=self.root / 'empty'), patch('api.importlib.util.find_spec', return_value=installed):
            self.assertEqual(handle('api search', options, {}, {})['status'], 'ok')
            self.assertEqual(handle('api workflow', options, {'workflow': 'sync_orders_fbo'}, {})['status'], 'ok')
        home_package = self.root / 'work' / 'ozon-mcp' / 'src' / 'ozon_mcp' / 'data'
        home_package.mkdir(parents=True)
        (home_package / 'seller_swagger.json').write_text(json.dumps(self.spec), encoding='utf-8')
        with patch('api.Path.home', return_value=self.root), patch('api.importlib.util.find_spec', return_value=None):
            self.assertEqual(handle('api search', options, {}, {})['status'], 'ok')

    def test_external_mode_cannot_grant_trust(self):
        self.spec['paths']['/unreviewed/write'] = {'post': {'operationId': 'PretendRead', 'x-cli-mode': 'R'}}
        self.save()
        result = handle('api describe', self.options, {'method': 'PretendRead'}, {})
        self.assertFalse(result['items'][0]['safe_readonly'])
        with self.assertRaises(ValueError):
            self.call({'method': 'PretendRead'})
        self.adapter.call.assert_not_called()

    def test_four_exact_operations_and_no_implicit_pagination(self):
        for op in self.operations:
            params = {'sku': ['001']} if op == 'ProductAPI_GetProductInfoList' else {'filter': {'product_id': ['001']}, 'limit': 10}
            result = self.call({'method': op, 'params': params})
            self.assertEqual(result['source'], 'mcp')
            self.assertEqual(result['status'], 'ok')
            self.adapter.call.assert_called_with('demo', op, params)
        self.assertEqual(self.adapter.call.call_count, 4)
        self.adapter.call.reset_mock()
        result = self.call(options=self.options)
        self.assertEqual(result['missing_reason'], 'transport_unavailable')
        self.adapter.call.assert_not_called()

    def test_optin_fixture_history_and_execution_rejections(self):
        base = {'method': 'ProductAPI_GetProductInfoList', 'params': {'sku': ['001']}}
        with self.assertRaises(ValueError):
            self.call({**base, 'source': 'mcp'}, options=self.options)
        for extra in ({'fixture': 'empty.json'}, {'as_of': '2026-01-01T00:00:00Z'},
                      {'from': '2026-01-01'}, {'to': '2026-01-02'}, {'simulate': True},
                      {'confirm_stdin': True}, {'max_pages': 2}, {'cursor': 'x'}, {'apply': True}):
            with self.assertRaises(ValueError):
                self.call({**base, **extra})
        with self.assertRaises(ValueError):
            self.call(base, data={'products': []})
        for key in ('fixture', 'as_of', 'from', 'to'):
            with self.assertRaises(ValueError):
                self.call({**base, key: None}, options={**self.options, 'source': 'mcp', key: 'present'})
        self.adapter.call.assert_not_called()

    def test_pairing_checked_before_adapter_and_failures_sanitized(self):
        with self.assertRaises(ValueError):
            self.call({'method': 'SellerInfo'})
        # Approved operation ID at a different, otherwise approved path.
        self.spec['paths']['/v3/product/info/list']['post']['operationId'] = 'ProductAPI_GetProductInfoPrices'
        self.spec['paths']['/v5/product/info/prices']['post']['operationId'] = 'Other'
        self.save()
        with self.assertRaises(ValueError):
            self.call({'method': 'ProductAPI_GetProductInfoPrices'})
        self.adapter.call.assert_not_called()
        self.spec['paths']['/v3/product/info/list']['post']['operationId'] = 'ProductAPI_GetProductInfoList'
        self.save()
        self.adapter.call.side_effect = self.adapter.AdapterError('store_mismatch')
        self.assertEqual(self.call()['missing_reason'], 'store_mismatch')
        self.adapter.call.side_effect = RuntimeError('SECRET_NOT_FOR_OUTPUT')
        result = self.call()
        self.assertEqual(result['status'], 'partial')
        self.assertNotIn('SECRET_NOT_FOR_OUTPUT', json.dumps(result))
        self.adapter.call.side_effect = ValueError('invalid identifier arrays')
        with self.assertRaises(ValueError):
            self.call()


if __name__ == '__main__':
    unittest.main()
