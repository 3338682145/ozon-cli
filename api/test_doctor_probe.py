"""Synthetic evidence only; no real service or credentials are used."""
import json
import unittest
from unittest.mock import patch

from api import handle


class SellerDoctorProbeTests(unittest.TestCase):
    def setUp(self):
        self.options = {'api': 'seller', 'store': 'S', 'live': 'seller'}
        self.data = {'seller_probe': {'available': True, 'scope': 'seller_info_only'}}

    def test_success_bypasses_index_and_does_not_send(self):
        with patch('api._load', side_effect=AssertionError('index accessed')), \
                patch('api._mcp_call', side_effect=AssertionError('transport called')):
            result = handle('api doctor', self.options, {}, self.data)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['network_requests'], 1)
        self.assertEqual(result['scope'], 'seller_info_only')
        self.assertEqual(result['checks'], [{
            'check': 'seller_info_readonly', 'status': 'ok',
            'http_method': 'POST', 'path': '/v1/seller/info', 'live_probe': True}])
        self.assertIn('store_alias_not_verified', result['limitations'])
        self.assertIn('subscription_not_verified', result['limitations'])
        self.assertIn('other_permissions_not_probed', result['limitations'])

    def test_missing_malformed_or_wrong_scope_evidence_blocks(self):
        for probe in (None, True, [], {}, {'available': True},
                      {'available': False, 'scope': 'seller_info_only'},
                      {'available': 1, 'scope': 'seller_info_only'},
                      {'available': 'true', 'scope': 'seller_info_only'},
                      {'available': True, 'scope': 'all'}):
            with self.subTest(probe=probe), patch('api._load', side_effect=AssertionError):
                result = handle('api doctor', self.options, {}, {'seller_probe': probe})
            self.assertEqual(result['status'], 'blocked')
            self.assertEqual(result['checks'], [])
            self.assertEqual(result['network_requests'], 0)

    def test_scope_must_be_exact(self):
        for change in ({'api': 'performance'}, {'api': None},
                       {'live': 'performance'}, {'store': ''}, {'store': ['S']},
                       {'method': 'OtherMethod'}, {'path': '/other'},
                       {'fixture': 'synthetic.json'}, {'as_of': '2026-01-01T00:00:00Z'}):
            with self.subTest(change=change), patch('api._load', side_effect=AssertionError):
                result = handle('api doctor', {**self.options, **change}, {}, self.data)
            self.assertEqual(result['status'], 'blocked')

    def test_evidence_is_not_echoed(self):
        data = {'seller_probe': {**self.data['seller_probe'],
                                 'token': 'DO_NOT_ECHO', 'subscription': 'DO_NOT_ECHO',
                                 'response': {'company': 'DO_NOT_ECHO'}}}
        result = handle('api doctor', self.options, {}, data)
        self.assertEqual(result['status'], 'ok')
        self.assertNotIn('DO_NOT_ECHO', json.dumps(result))
        self.assertEqual(result, handle('api doctor', self.options, {}, self.data))

    def test_offline_doctor_does_not_consume_probe(self):
        with patch('api._load', return_value=('seller', {'paths': {}}, 'synthetic')):
            result = handle('api doctor', {'api': 'seller', 'store': 'S'}, {}, self.data)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['missing_reason'], 'not_probed')
        self.assertEqual(result['network_requests'], 0)

    def test_call_still_uses_existing_path(self):
        with patch('api._load', return_value=('seller', None, None)) as load:
            result = handle('api call', self.options, {}, self.data)
        load.assert_called_once()
        self.assertEqual(result['missing_reason'], 'swagger_source_unavailable')

    def test_apply_still_rejected(self):
        with self.assertRaises(ValueError):
            handle('api doctor', {**self.options, 'apply': True}, {}, self.data)


if __name__ == '__main__':
    unittest.main()
