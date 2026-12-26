"""Offline seller/info privacy and allowlist regressions; no subprocess/network."""
import copy
import json
import unittest
from unittest.mock import patch

import readonly_mcp as m


OP = 'SellerAPI_SellerInfo'
META = {'operation_id': OP, 'api': 'seller', 'method': 'POST',
        'path': '/v1/seller/info', 'safety': 'read'}


class SellerInfoTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.desc = dict(META)
        self.result = {'ok': True, 'response': {'name': 'synthetic-company'}}
        self.failure = None
        owner = self

        class Transport:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def tool(self, name, arguments):
                owner.calls.append((name, copy.deepcopy(arguments)))
                if name == 'ozon_describe_method':
                    return copy.deepcopy(owner.desc)
                if owner.failure:
                    raise owner.failure
                return copy.deepcopy(owner.result)

        env = patch.dict('os.environ', {'OZON_CLI_STORE': 'demo',
                                        'OZON_CLIENT_ID': 'synthetic',
                                        'OZON_API_KEY': 'synthetic'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        transport = patch.object(m, '_TRANSPORT_FACTORY', Transport)
        transport.start()
        self.addCleanup(transport.stop)

    def read(self):
        return m.seller_read('demo', OP, {})

    def test_exact_request_and_only_availability_returned(self):
        self.result['response'].update({'inn': '0000123456', 'ratings': [{'value': 5}],
                                        'subscription': {'name': 'synthetic-plan'},
                                        'account': {'token': 'synthetic-private'}})
        self.assertEqual(self.read(), {'available': True})
        self.assertEqual(self.calls, [
            ('ozon_describe_method', {'operation_id': OP}),
            ('ozon_call_method', {'operation_id': OP, 'params': {}})])
        self.assertEqual(json.dumps(self.read()), '{"available": true}')

    def test_known_fields_and_nested_result(self):
        for field in ({'name': 'synthetic-company'}, {'inn': '0000123456'},
                      {'ratings': [{'value': 5}]}, {'ratings': {'value': 5}},
                      {'subscription': {'active': True}}, {'subscription': 'synthetic-plan'}):
            for body in (field, {'result': field}):
                with self.subTest(body=body):
                    self.result = {'ok': True, 'response': body}
                    self.assertEqual(self.read(), {'available': True})

    def test_missing_empty_or_wrong_types_are_not_evidence(self):
        for body in (None, [], 'synthetic-private', {}, {'result': []},
                     {'unknown': 'synthetic-private'},
                     {'name': '', 'inn': ' ', 'ratings': [], 'subscription': {}},
                     {'name': {}, 'inn': 123, 'ratings': True, 'subscription': 1},
                     {'name': False, 'inn': [], 'ratings': '5', 'subscription': ' '},
                     {'result': {'unknown': 'synthetic-private'}}):
            with self.subTest(body=body):
                self.result = {'ok': True, 'response': body}
                self.assertEqual(self.read(), {'available': False})
        self.result = {'ok': True}
        self.assertEqual(self.read(), {'available': False})

    def test_only_empty_object_before_transport(self):
        for params in (None, [], '', True, {'name': 'x'}, {'confirm': True},
                       {'params': {}}, {'filter': {'apply': True}}):
            with self.subTest(params=params), self.assertRaises(m.AdapterError):
                m.seller_read('demo', OP, params)
        self.assertEqual(self.calls, [])

    def test_each_describe_field_missing_or_changed_blocks_business_call(self):
        replacements = {'operation_id': 'Other', 'api': 'performance', 'method': 'GET',
                        'path': '/v1/seller/info/', 'safety': 'write'}
        for key, value in replacements.items():
            for missing in (False, True):
                with self.subTest(key=key, missing=missing):
                    self.calls.clear()
                    self.desc = dict(META)
                    if missing:
                        del self.desc[key]
                    else:
                        self.desc[key] = value
                    with self.assertRaisesRegex(m.AdapterError, '^method_metadata_not_approved$'):
                        self.read()
                    self.assertEqual(len(self.calls), 1)
        for malformed in (None, [], 'synthetic-private'):
            self.calls.clear()
            self.desc = malformed
            with self.assertRaisesRegex(m.AdapterError, '^method_metadata_not_approved$'):
                self.read()
            self.assertEqual(len(self.calls), 1)

    def test_original_call_whitelist_unchanged(self):
        self.assertEqual(set(m.OPERATIONS), {
            'ProductAPI_GetProductInfoList', 'ProductAPI_GetProductAttributesV4',
            'ProductAPI_GetProductInfoStocks', 'ProductAPI_GetProductInfoPrices'})
        with self.assertRaises(ValueError):
            m.call('demo', OP, {})
        self.assertEqual(self.calls, [])

    def test_identity_gate_before_transport(self):
        with self.assertRaisesRegex(m.AdapterError, '^store_mismatch$'):
            m.seller_read('other', OP, {})
        with patch.dict('os.environ', {'OZON_API_KEY': ''}):
            with self.assertRaisesRegex(m.AdapterError, '^credentials_missing$'):
                self.read()
        self.assertEqual(self.calls, [])

    def test_failures_sanitized_and_not_retried(self):
        for result, reason in (
            ({'ok': False, 'response': {'name': 'synthetic-private'}}, 'seller_denied_or_incomplete'),
            ({'ok': True, 'response': {'status_code': 403, 'name': 'synthetic-private'}}, 'seller_http_403'),
            ({'ok': True, 'response': {'error': 'synthetic-private'}}, 'seller_schema_rejected')):
            with self.subTest(reason=reason):
                self.calls.clear()
                self.result = result
                with self.assertRaises(m.AdapterError) as caught:
                    self.read()
                self.assertEqual(str(caught.exception), reason)
                self.assertEqual(len(self.calls), 2)
        self.calls.clear()
        self.failure = RuntimeError('synthetic-private')
        with self.assertRaisesRegex(m.AdapterError, '^mcp_transport_failed$'):
            self.read()
        self.assertEqual(len(self.calls), 2)


if __name__ == '__main__':
    unittest.main()
