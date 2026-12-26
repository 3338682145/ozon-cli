"""Synthetic only. Tests never open a real connection."""
import json
import os
import unittest
from unittest.mock import patch, MagicMock

from ad_reads import COMMAND_SET, collect
from ad_reads import implementation as impl


ENV = {'OZON_CLI_PERF_STORE': 'demo', 'OZON_PERFORMANCE_CLIENT_ID': 'synthetic-id', 'OZON_PERFORMANCE_CLIENT_SECRET': 'synthetic-secret'}
TOKEN = {'access_token': 'synthetic-token'}


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_read(self, command, responses, **opts):
        with patch.object(impl, '_exchange', side_effect=responses) as send:
            data, meta = collect(command, {}, {'store': 'demo', **opts})
        return data, meta, send.call_args_list

    def test_command_whitelist(self):
        self.assertEqual(len(COMMAND_SET), 4)
        with patch.object(impl, '_exchange') as send:
            for command in ('ads stats', 'ads create', 'report create', 'ads bid'):
                with self.assertRaises(ValueError):
                    collect(command, {}, {'store': 'demo'})
            send.assert_not_called()

    def test_list_pagination_raw_values_and_redaction(self):
        data, meta, calls = self.run_read('ads list', [TOKEN, {'list': [{'id': '001', 'state': 'RUNNING', 'advObjectType': 'SKU', 'budget': '12.340', 'client_secret': 'DO_NOT_RETURN', 'buyer': {'phone': 'private'}}], 'total': 2}, {'list': [{'id': '002', 'state': 'RUNNING', 'advObjectType': 'SKU'}], 'total': 2}], limit=1, max_pages=2, state='RUNNING', adv_object_type='SKU')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(meta['pages'], 2)
        self.assertEqual(meta['requests_sent'], 3)
        env = data['growth']['campaigns']
        self.assertTrue(env['complete'])
        self.assertEqual(env['records'][0]['campaign_id'], '001')
        self.assertEqual(env['records'][0]['budget'], '12.340')
        self.assertNotIn('DO_NOT_RETURN', json.dumps(data))
        self.assertNotIn('synthetic-token', json.dumps(meta))
        self.assertEqual(calls[1].args[2], {'page': 1, 'pageSize': 1, 'state': 'RUNNING', 'advObjectType': 'SKU'})
        self.assertEqual(calls[2].args[2]['page'], 2)

    def test_inspect_filter(self):
        data, meta, calls = self.run_read('ads inspect', [TOKEN, {'list': [{'id': 12}]}], campaign_id='12')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(calls[1].args[2]['campaignIds'], '12')
        self.assertEqual(data['growth']['campaigns']['records'][0]['campaign_id'], '12')

    def test_products_preserve_units_no_invented_capabilities(self):
        data, meta, calls = self.run_read('ads products', [TOKEN, {'products': [{'sku': '001', 'bid': '2500000', 'stock': 7, 'unit': 'microRUB', 'sellableStock': '3'}]}], campaign_id='012')
        self.assertEqual(meta['status'], 'partial')
        member = data['growth']['campaign_members']['records'][0]
        self.assertEqual(member['campaign_id'], '012')
        self.assertEqual(member['sku'], '001')
        self.assertEqual(member['bid'], '2500000')
        self.assertEqual(member['sellable_stock'], '3')
        self.assertNotIn('control_granularity', member)
        self.assertEqual(calls[1].args[1], '/api/client/campaign/012/v2/products')

    def test_limits_filter_explicit_scope(self):
        data, meta, calls = self.run_read('ads limits', [TOKEN, {'limits': [{'campaignId': 12, 'minBid': '4', 'unit': 'RUB/click'}, {'campaignId': 13, 'minBid': '8'}]}], campaign_id='12')
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(calls[1].args[2], {})
        records = data['growth']['ads_limits']['records']
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['min_bid'], '4')

    def test_global_limits_not_misassigned(self):
        data, meta, _ = self.run_read('ads limits', [TOKEN, {'limits': [{'minBid': '4'}]}], campaign_id='12')
        self.assertEqual(data, {'growth': {}})
        self.assertEqual(meta['status'], 'blocked')
        self.assertIn('limits_campaign_scope_unverified', meta['missing_reasons'])

    def test_zero_send_preflight(self):
        for opts in ({'sku': '001'}, {'strategy': 'manual'}, {'cursor': '2'}):
            with self.subTest(opts=opts), patch.object(impl, '_exchange') as send:
                _, meta = collect('ads list', {}, {'store': 'demo', **opts})
                self.assertEqual(meta['status'], 'blocked')
                send.assert_not_called()
        with patch.dict(os.environ, {'OZON_CLI_PERF_STORE': 'other'}), patch.object(impl, '_exchange') as send:
            _, meta = collect('ads list', {}, {'store': 'demo'})
            self.assertEqual(meta['status'], 'blocked')
            send.assert_not_called()
        with patch.dict(os.environ, {'OZON_PERFORMANCE_CLIENT_SECRET': ''}), patch.object(impl, '_exchange') as send:
            _, meta = collect('ads list', {}, {'store': 'demo'})
            self.assertIn('performance_credentials_missing', meta['missing_reasons'])
            send.assert_not_called()

    def test_invalid_options(self):
        cases = [{'store': ['demo', 'other']}, {'limit': True}, {'limit': 0}, {'max_pages': '1.5'}, {'timeout': 121}, {'fixture': 'x.json'}, {'source': 'anything'}, {'apply': True}, {'snapshot': 'x'}, {'campaign_id': '../1'}, {'campaign_id': 'https://evil'}, {'from': '2026-01-01'}]
        for opts in cases:
            with self.subTest(opts=opts), patch.object(impl, '_exchange') as send:
                with self.assertRaises(ValueError):
                    collect('ads list', {}, {'store': 'demo', **opts})
                send.assert_not_called()
        with self.assertRaises(ValueError):
            collect('ads products', {}, {'store': 'demo'})

    def test_ascii_string_totals(self):
        first = [{'id': str(i)} for i in range(10)]
        data, meta, calls = self.run_read('ads list', [TOKEN, {'list': first, 'total': '10'}], limit=10)
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(meta['coverage']['total'], 10)
        self.assertEqual(len(calls), 2)
        self.assertTrue(data['growth']['campaigns']['complete'])
        for totals in (('02', '2'), ('2', 2), (2, '02')):
            with self.subTest(totals=totals):
                data, meta, calls = self.run_read('ads list', [TOKEN, {'list': [{'id': 1}], 'total': totals[0]}, {'list': [{'id': 2}], 'total': totals[1]}], limit=1, max_pages=2)
                self.assertEqual(meta['status'], 'ok')
                self.assertEqual(meta['coverage']['total'], 2)
                self.assertEqual(len(calls), 3)
        data, meta, _ = self.run_read('ads list', [TOKEN, {'list': [], 'total': '0'}])
        self.assertEqual(meta['status'], 'ok')
        self.assertTrue(data['growth']['campaigns']['complete'])

    def test_invalid_total_types_and_strings(self):
        for total in (True, False, -1, 1.0, '', '-1', '+1', ' 1', '1 ', '1.0', '1e0', '１', '١', '1\n', [], {}):
            with self.subTest(total=repr(total)[:30]):
                data, meta, calls = self.run_read('ads list', [TOKEN, {'list': [{'id': 1}], 'total': total}])
                self.assertEqual(meta['status'], 'partial')
                self.assertIn('inconsistent_total', meta['missing_reasons'])
                self.assertFalse(data['growth']['campaigns']['complete'])
                self.assertEqual(len(calls), 2)

    def test_string_total_pagination_guards(self):
        for tail, reason in (({'list': [{'id': 2}], 'total': '3'}, 'inconsistent_total'),
                             ({'list': [], 'total': '2'}, 'short_page_before_total'),
                             ({'list': [{'id': 1}], 'total': '2'}, 'repeated_page'),
                             ({'list': [{'id': 2}], 'total': '1'}, 'inconsistent_total'),
                             ({'list': [{'id': 2}], 'total': '2', 'hasNext': True}, 'unrecognized_continuation_contract')):
            with self.subTest(reason=reason):
                data, meta, calls = self.run_read('ads list', [TOKEN, {'list': [{'id': 1}], 'total': '2'}, tail], limit=1, max_pages=2)
                self.assertEqual(meta['status'], 'partial')
                self.assertIn(reason, meta['missing_reasons'])
                self.assertFalse(data['growth']['campaigns']['complete'])
                self.assertEqual(len(calls), 3)
        data, meta, _ = self.run_read('ads list', [TOKEN, {'list': [{'id': 1}], 'total': '2'}], limit=1, max_pages=1)
        self.assertIn('max_pages_reached', meta['missing_reasons'])
        self.assertFalse(data['growth']['campaigns']['complete'])

    def test_filter_scope_and_unhandled_filters(self):
        for command in ('ads products', 'ads limits'):
            for key in ('state', 'adv_object_type', 'strategy', 'sku', 'offer_id', 'product_id'):
                with self.subTest(command=command, key=key), patch.object(impl, '_exchange') as send:
                    _, meta = collect(command, {}, {'store': 'demo', 'campaign_id': '12', key: '1'})
                    self.assertEqual(meta['status'], 'blocked')
                    send.assert_not_called()
        for key, field in (('state', 'state'), ('adv_object_type', 'advObjectType')):
            for item in ({'id': 1}, {'id': 1, field: 'OTHER'}):
                with self.subTest(key=key, item=item):
                    data, meta, _ = self.run_read('ads list', [TOKEN, {'list': [item]}], **{key: 'EXPECTED'})
                    self.assertEqual(meta['status'], 'blocked')
                    self.assertIn('campaign_filter_not_honored', meta['missing_reasons'])
                    self.assertEqual(data, {'growth': {}})
        _, meta, _ = self.run_read('ads limits', [TOKEN, {'limits': [{'campaignId': 12}]}], campaign_id='12')
        self.assertIsNone(meta['request_scope']['campaign_id'])
        self.assertEqual(meta['result_scope']['campaign_id'], '12')
        self.assertEqual(meta['filter_application'], 'local_campaign_filter')

    def test_empty_list_is_known_empty(self):
        data, meta, _ = self.run_read('ads list', [TOKEN, {'list': []}])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['growth']['campaigns']['records'], [])
        self.assertTrue(data['growth']['campaigns']['complete'])

    def test_truncation_and_failure_preserve_earlier_page(self):
        for tail, reason in (({'list': [{'id': 1}]}, 'repeated_page'), (impl.ReadError('rate_limited'), 'rate_limited'), ({'list': [], 'total': 3}, 'short_page_before_total')):
            with self.subTest(reason=reason):
                data, meta, calls = self.run_read('ads list', [TOKEN, {'list': [{'id': 1}]} , tail], limit=1, max_pages=2)
                self.assertEqual(meta['status'], 'partial')
                self.assertIn(reason, meta['missing_reasons'])
                self.assertEqual(len(data['growth']['campaigns']['records']), 1)
                self.assertEqual(len(calls), 3)
        data, meta, _ = self.run_read('ads list', [TOKEN, {'list': [{'id': 1}]}], limit=1, max_pages=1)
        self.assertIn('max_pages_reached', meta['missing_reasons'])
        self.assertFalse(data['growth']['campaigns']['complete'])

    def test_unknown_schema_auth_and_scope(self):
        for replies, reason in (([{}], 'oauth_token_missing_or_invalid'), ([TOKEN, {'result': []}], 'response_schema_unknown'), ([TOKEN, {'list': [{'id': 13}]}], 'campaign_filter_not_honored'), ([impl.ReadError('authentication_denied')], 'authentication_denied')):
            with self.subTest(reason=reason):
                data, meta, _ = self.run_read('ads inspect', replies, campaign_id='12')
                self.assertEqual(meta['status'], 'blocked')
                self.assertIn(reason, meta['missing_reasons'])
                self.assertEqual(data, {'growth': {}})

    def test_growth_consumable(self):
        from growth import handle
        data, meta, _ = self.run_read('ads inspect', [TOKEN, {'list': [{'id': 12, 'state': 'RUNNING'}]}], campaign_id='12')
        result = handle('ads inspect', {}, {'store': 'demo', 'campaign_id': '12'}, data)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['records'][0]['campaign_id'], '12')


class TransportTests(unittest.TestCase):
    def connection(self, status=200, raw=b'{"list": []}'):
        conn = MagicMock()
        conn.getresponse.return_value.status = status
        conn.getresponse.return_value.read.return_value = raw
        return conn

    def test_direct_host_encoding_and_single_send(self):
        conn = self.connection()
        with patch.object(impl.http.client, 'HTTPSConnection', return_value=conn) as factory, patch.dict(os.environ, {'HTTPS_PROXY': 'http://evil:9'}):
            impl._exchange('GET', '/api/client/campaign', {'state': 'A B', 'campaignIds': '001'}, None, 'token', 5)
        self.assertEqual(factory.call_args.args[0], 'api-performance.ozon.ru')
        self.assertEqual(conn.request.call_count, 1)
        self.assertIn('state=A+B', conn.request.call_args.args[1])
        conn.close.assert_called_once()

    def test_redirect_errors_never_retry_or_expose_body(self):
        for status in (301, 307, 401, 403, 429, 500):
            conn = self.connection(status, b'synthetic-secret buyer-private')
            with self.subTest(status=status), patch.object(impl.http.client, 'HTTPSConnection', return_value=conn):
                with self.assertRaises(impl.ReadError) as ctx:
                    impl._exchange('GET', '/api/client/limits/list', {}, None, 'token', 5)
                self.assertNotIn('secret', str(ctx.exception))
                conn.request.assert_called_once()
                conn.getresponse.return_value.read.assert_not_called()
                conn.close.assert_called_once()

    def test_transport_allowlist(self):
        cases = [('POST', '/api/client/campaign', {}, {}), ('DELETE', '/api/client/campaign', {}, None), ('GET', 'https://evil/', {}, None), ('GET', '/api/client/campaign/../v2/products', {}, None), ('GET', '/api/client/limits/list', {'url': 'evil'}, None)]
        with patch.object(impl.http.client, 'HTTPSConnection') as factory:
            for method, path, query, body in cases:
                with self.subTest(path=path), self.assertRaises(impl.ReadError):
                    impl._exchange(method, path, query, body, None, 5)
            factory.assert_not_called()

    def test_oauth_only_post_and_numeric_precision(self):
        conn = self.connection(raw=b'{"access_token":"fake", "amount":12.340}')
        with patch.object(impl.http.client, 'HTTPSConnection', return_value=conn):
            obj = impl._exchange('POST', '/api/client/token', {}, {'client_id': 'id', 'client_secret': 'secret', 'grant_type': 'client_credentials'}, None, 5)
        self.assertEqual(obj['amount'], '12.340')
        payload = json.loads(conn.request.call_args.kwargs['body'])
        self.assertEqual(set(payload), {'client_id', 'client_secret', 'grant_type'})
        self.assertNotIn('Authorization', conn.request.call_args.kwargs['headers'])

    def test_timeout_and_malformed_json_single_send(self):
        for raw in (b'not json', b'[]'):
            conn = self.connection(raw=raw)
            with patch.object(impl.http.client, 'HTTPSConnection', return_value=conn), self.assertRaises(impl.ReadError):
                impl._exchange('GET', '/api/client/campaign', {}, None, 'token', 5)
            conn.request.assert_called_once()
        conn = self.connection()
        conn.getresponse.side_effect = TimeoutError('private details')
        with patch.object(impl.http.client, 'HTTPSConnection', return_value=conn), self.assertRaisesRegex(impl.ReadError, 'transport_or_json_failure'):
            impl._exchange('GET', '/api/client/campaign', {}, None, 'token', 5)
        conn.request.assert_called_once()


if __name__ == '__main__':
    unittest.main()
