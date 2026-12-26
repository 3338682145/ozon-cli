"""Managed Seller headers: synthetic Swagger and mocked transport only."""
import copy
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from api import build_request, handle


OPERATIONS = {
    'ProductAPI_GetProductInfoList': '/v3/product/info/list',
    'ProductAPI_GetProductAttributesV4': '/v4/product/info/attributes',
    'ProductAPI_GetProductInfoStocks': '/v4/product/info/stocks',
    'ProductAPI_GetProductInfoPrices': '/v5/product/info/prices',
}


def header_spec():
    refs = [{'$ref': '#/components/parameters/' + name}
            for name in ('Client-Id', 'Api-Key')]
    return {
        'openapi': '3.0.0',
        'components': {'parameters': {
            name: {'in': 'header', 'name': name, 'required': True,
                   'schema': {'type': 'string'}}
            for name in ('Client-Id', 'Api-Key')
        }},
        'paths': {path: {'post': {'operationId': op, 'parameters': copy.deepcopy(refs)}}
                  for op, path in OPERATIONS.items()},
    }


class ManagedHeaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'data').mkdir()
        self.spec = header_spec()
        self.options = {'source': 'mcp', 'api': 'seller', 'store': 'demo',
                        'mcp_root': str(self.root)}
        self.adapter = types.ModuleType('readonly_mcp')
        self.adapter.AdapterError = type('AdapterError', (Exception,), {})
        self.adapter.call = Mock(return_value={'items': []})
        modules = patch.dict('sys.modules', {'readonly_mcp': self.adapter})
        modules.start()
        self.addCleanup(modules.stop)

    def save(self):
        (self.root / 'data' / 'seller_swagger.json').write_text(
            json.dumps(self.spec), encoding='utf-8')

    def call(self, **extra):
        self.save()
        return handle('api call', self.options,
                      {'method': 'ProductAPI_GetProductInfoList',
                       'params': {'sku': ['001']}, **extra}, {})

    def test_real_shape_refs_delegate_four_pairs_without_identity_values(self):
        self.save()
        for op, path in OPERATIONS.items():
            params = ({'sku': ['001']} if op == 'ProductAPI_GetProductInfoList'
                      else {'filter': {'product_id': ['001']}, 'limit': 10})
            request = build_request(self.spec, 'seller', op, store='demo', params=params)
            self.assertEqual(request['path'], path)
            self.assertEqual(request['body'], params)
            self.assertNotIn('headers', request)
            self.assertNotIn('Client-Id', json.dumps(request))
            self.assertNotIn('Api-Key', json.dumps(request))
            result = handle('api call', self.options, {'method': op, 'params': params}, {})
            self.assertEqual(result['status'], 'ok')
            self.adapter.call.assert_called_with('demo', op, params)
        self.assertEqual(self.adapter.call.call_count, 4)

    def test_inherited_and_inline_headers_case_insensitive(self):
        path = self.spec['paths']['/v3/product/info/list']
        path['parameters'] = path['post'].pop('parameters')
        path['post']['parameters'] = [
            {'in': 'header', 'name': 'cLiEnT-iD', 'required': True},
            {'in': 'header', 'name': 'API-KEY', 'required': True},
        ]
        self.assertEqual(self.call()['status'], 'ok')
        self.adapter.call.assert_called_once_with(
            'demo', 'ProductAPI_GetProductInfoList', {'sku': ['001']})

    def test_unknown_required_header_still_blocks_before_adapter(self):
        for inherited in (False, True):
            for name in ('X-Required', 'Authorization', 'Client_Id', 'Api_Key'):
                with self.subTest(inherited=inherited, name=name):
                    self.spec = header_spec()
                    path = self.spec['paths']['/v3/product/info/list']
                    owner = path if inherited else path['post']
                    owner.setdefault('parameters', []).append(
                        {'in': 'header', 'name': name, 'required': True})
                    with self.assertRaises(ValueError):
                        self.call()
        self.adapter.call.assert_not_called()

    def test_credentials_rejected_in_all_parameter_objects_and_nested_values(self):
        for field in ('params', 'query_params', 'path_params'):
            for name in ('Client-Id', 'client_id', 'CLIENT ID', 'Api-Key', 'api_key'):
                for nested in (False, True):
                    with self.subTest(field=field, name=name, nested=nested):
                        value = {name: 'SYNTHETIC_CREDENTIAL_DO_NOT_ECHO'}
                        if nested:
                            value = {'nested': [value]}
                        if field == 'params':
                            value = {'sku': ['001'], **value}
                        with self.assertRaises(ValueError) as caught:
                            self.call(**{field: value})
                        self.assertNotIn('SYNTHETIC_CREDENTIAL_DO_NOT_ECHO', str(caught.exception))
        self.adapter.call.assert_not_called()

    def test_not_a_general_required_parameter_bypass(self):
        operation = self.spec['paths']['/v3/product/info/list']['post']
        operation['requestBody'] = {'required': True, 'content': {
            'application/json': {'schema': {'required': ['sku']}}}}
        for where in ('query', 'path'):
            with self.subTest(where=where):
                operation['parameters'].append(
                    {'in': where, 'name': 'Client-Id', 'required': True})
                with self.assertRaises(ValueError):
                    self.call()
                operation['parameters'].pop()
        with self.assertRaises(ValueError):
            self.call(params={})
        self.adapter.call.assert_not_called()

    def test_performance_identity_headers_are_not_seller_managed_headers(self):
        document = {'paths': {'/api/client/campaign': {'get': {
            'operationId': 'Campaigns', 'parameters': [
                {'in': 'header', 'name': 'Client-Id', 'required': True}]}}}}
        with self.assertRaises(ValueError):
            build_request(document, 'performance', 'Campaigns', store='demo')

    def test_header_exception_does_not_expand_operation_or_write_permissions(self):
        self.spec['paths']['/v1/product/import'] = {'post': {
            'operationId': 'WriteProduct', 'parameters': [
                {'$ref': '#/components/parameters/Client-Id'}]}}
        for method in ('WriteProduct',):
            with self.assertRaises(ValueError):
                self.call(method=method)
        self.spec['paths']['/v1/seller/info'] = {'post': {
            'operationId': 'SellerInfo', 'parameters': [
                {'$ref': '#/components/parameters/Api-Key'}]}}
        with self.assertRaises(ValueError):
            self.call(method='SellerInfo')
        self.spec['paths']['/v3/product/info/list']['post']['x-cli-mode'] = 'W'
        with self.assertRaises(ValueError):
            self.call()
        self.adapter.call.assert_not_called()


if __name__ == '__main__':
    unittest.main()
