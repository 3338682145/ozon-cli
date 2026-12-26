"""Synthetic-only direct accrual tests. No subprocess or network access."""
import copy
import io
import json
import ssl
import unittest
from unittest.mock import Mock, patch

import readonly_mcp as m
from readonly_mcp import _accrual_direct as wire

OP = 'GetFinanceAccrualByDay'
PATH = '/v1/finance/accrual/by-day'


class AccrualDirectTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.metadata = {'operation_id': OP, 'api': 'seller', 'method': 'POST',
                         'path': PATH, 'safety': 'read'}
        self.mcp_failure = None
        owner = self

        class Transport:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def tool(self, name, arguments):
                owner.calls.append((name, copy.deepcopy(arguments)))
                if owner.mcp_failure:
                    raise owner.mcp_failure
                if name == 'ozon_describe_method':
                    return dict(owner.metadata)
                return {'ok': True, 'response': {'source': 'synthetic-mcp'}}

        self.env = patch.dict('os.environ', {'OZON_CLI_STORE': 'demo',
            'OZON_CLIENT_ID': 'synthetic-client', 'OZON_API_KEY': 'synthetic-key',
            'OZON_CLI_ACCRUAL_TRANSPORT': 'direct',
            'HTTPS_PROXY': 'https://invalid.example'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        p = patch.object(m, '_TRANSPORT_FACTORY', Transport)
        p.start()
        self.addCleanup(p.stop)
        self.conn = Mock()
        self.factory_patch = patch.object(wire.http.client, 'HTTPSConnection', return_value=self.conn)
        self.factory = self.factory_patch.start()
        self.addCleanup(self.factory_patch.stop)
        self.set_response(b'{"result":{"amount":12345678901234567890.1200,"last_id":"0002"}}')

    def set_response(self, body, status=200, headers=None):
        response = Mock()
        response.status = status
        values = headers if headers is not None else {'Content-Length': str(len(body))}
        response.getheader.side_effect = lambda name, default=None: values.get(name, default)
        response.read1.side_effect = io.BytesIO(body).read1
        self.conn.getresponse.return_value = response
        return response

    def read(self, params=None, store='demo'):
        return m.seller_read(store, OP, {'date': '2026-12-01'} if params is None else params)

    def test_single_fixed_tls_request_precision_and_optional_cursor(self):
        for params in ({'date': '2026-12-01'}, {'date': '2026-12-01', 'last_id': '0002'}):
            with self.subTest(params=params):
                self.calls.clear()
                self.conn.reset_mock()
                self.set_response(b'{"amount":12345678901234567890.1200,"count":9007199254740993}')
                result = self.read(params)
                self.assertEqual(result, {'amount': '12345678901234567890.1200', 'count': 9007199254740993})
                self.assertEqual(self.calls, [('ozon_describe_method', {'operation_id': OP})])
                self.assertEqual(self.conn.request.call_count, 1)
                args, kwargs = self.conn.request.call_args
                self.assertEqual(args, ('POST', PATH))
                self.assertEqual(json.loads(kwargs['body']), params)
                self.assertEqual(kwargs['headers']['Client-Id'], 'synthetic-client')
                self.assertEqual(kwargs['headers']['Api-Key'], 'synthetic-key')
                fargs, fkwargs = self.factory.call_args
                self.assertEqual(fargs, ('api-seller.ozon.ru',))
                self.assertEqual(fkwargs['port'], 443)
                self.assertEqual(fkwargs['timeout'], 15)
                self.assertEqual(fkwargs['context'].verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(fkwargs['context'].check_hostname)
                self.conn.set_tunnel.assert_not_called()
                self.conn.close.assert_called_once()

    def test_all_five_metadata_fields_gate_direct(self):
        original = dict(self.metadata)
        for key in original:
            with self.subTest(key=key):
                self.metadata = {**original, key: 'not-approved'}
                with self.assertRaisesRegex(m.AdapterError, '^method_metadata_not_approved$'):
                    self.read()
        self.factory.assert_not_called()

    def test_params_identity_and_unknown_modes_block_before_transport(self):
        for params in ({}, {'date': '2026-02-30'}, {'date': ' YYYY-MM-DD'},
                       {'date': '2026-1-01'}, {'date': 20261201},
                       {'date': '2026-12-01', 'last_id': 1},
                       {'date': '2026-12-01', 'last_id': '\n'},
                       {'date': '2026-12-01', 'confirm': True}):
            with self.subTest(params=params), self.assertRaises(m.AdapterError):
                self.read(params)
        with self.assertRaisesRegex(m.AdapterError, '^store_mismatch$'):
            self.read(store='other')
        for key in ('OZON_CLIENT_ID', 'OZON_API_KEY'):
            with patch.dict('os.environ', {key: ''}), self.assertRaisesRegex(m.AdapterError, '^credentials_missing$'):
                self.read()
        for mode in ('', 'auto', 'DIRECT', 'https://other'):
            with patch.dict('os.environ', {'OZON_CLI_ACCRUAL_TRANSPORT': mode}):
                with self.assertRaisesRegex(m.AdapterError, '^accrual_transport_not_approved$'):
                    self.read()
        self.assertEqual(self.calls, [])
        self.factory.assert_not_called()

    def test_default_and_explicit_mcp_never_fall_back(self):
        import os
        for mode in (None, 'mcp'):
            with patch.dict('os.environ'):
                if mode is None:
                    os.environ.pop('OZON_CLI_ACCRUAL_TRANSPORT', None)
                else:
                    os.environ['OZON_CLI_ACCRUAL_TRANSPORT'] = mode
                self.assertEqual(self.read(), {'source': 'synthetic-mcp'})
                self.mcp_failure = m.AdapterError('seller_schema_rejected')
                with self.assertRaisesRegex(m.AdapterError, '^seller_schema_rejected$'):
                    self.read()
                self.mcp_failure = None
        self.factory.assert_not_called()

    def test_direct_never_widens_original_api_or_other_reads(self):
        with self.assertRaises(ValueError):
            m.call('demo', OP, {'date': '2026-12-01'})
        self.metadata = {'operation_id': 'Promos', 'api': 'seller', 'method': 'GET',
                         'path': '/v1/actions', 'safety': 'read'}
        self.assertEqual(m.seller_read('demo', 'Promos', {}), {'source': 'synthetic-mcp'})
        self.factory.assert_not_called()

    def test_status_failures_no_retry_no_fallback_no_server_text(self):
        for status in (301, 302, 307, 308, 401, 403, 429, 500, 503):
            with self.subTest(status=status):
                self.conn.reset_mock()
                self.calls.clear()
                self.set_response(b'synthetic-secret', status=status)
                with self.assertRaisesRegex(m.AdapterError, '^accrual_http_failed$'):
                    self.read()
                self.assertEqual(self.conn.request.call_count, 1)
                self.assertEqual(len(self.calls), 1)
                self.conn.close.assert_called_once()

    def test_bounded_invalid_truncated_and_nonfinite_responses(self):
        cases = [(b'[]', None), (b'not JSON secret', None), (b'{"amount":NaN}', None),
                 (b'{"error":"synthetic-secret"}', None),
                 (b'{}', {'Content-Length': str(wire._MAX + 1)}),
                 (b'{}', {'Content-Length': '3'}),
                 (b'{}', {'Content-Encoding': 'gzip'}),
                 (b'x' * (wire._MAX + 1), {})]
        for body, headers in cases:
            with self.subTest(headers=headers):
                self.conn.reset_mock()
                self.set_response(body, headers=headers)
                with self.assertRaises(m.AdapterError) as caught:
                    self.read()
                self.assertNotIn('synthetic-secret', str(caught.exception))
                self.assertEqual(self.conn.request.call_count, 1)
                self.conn.close.assert_called_once()

    def test_transport_exception_and_deadline_are_sanitized(self):
        for stage in ('connect', 'request', 'getresponse'):
            with self.subTest(stage=stage):
                getattr(self.conn, stage).side_effect = OSError('synthetic-secret')
                with self.assertRaisesRegex(m.AdapterError, '^accrual_transport_failed$'):
                    self.read()
                getattr(self.conn, stage).side_effect = None
        self.conn.reset_mock()
        with patch.object(wire.time, 'monotonic', side_effect=[0, 16]):
            with self.assertRaisesRegex(m.AdapterError, '^accrual_timeout$'):
                self.read()
        self.conn.request.assert_not_called()
        self.conn.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
