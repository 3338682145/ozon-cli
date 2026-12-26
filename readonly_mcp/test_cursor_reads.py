"""Synthetic current Seller pagination/error regressions; no network or process."""
import copy
import unittest
from unittest.mock import patch

import readonly_mcp as m


CURRENT = {
    'PostingFbsList': '/v4/posting/fbs/list',
    'PostingFboList': '/v3/posting/fbo/list',
}
FINANCE = {
    'FinanceAPI_FinanceCashFlowStatementList': {
        'page': 1, 'page_size': 100, 'date': {'from': '2026-12-01', 'to': '2026-12-02'}},
    'FinanceAPI_FinanceTransactionListV3': {'page': 1, 'page_size': 100},
}


class CursorReadTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.metadata = {}
        self.result = {'ok': True, 'response': {'postings': [], 'has_next': False, 'cursor': ''}}
        owner = self

        class Transport:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def tool(self, name, arguments):
                owner.calls.append((name, copy.deepcopy(arguments)))
                if name == 'ozon_describe_method':
                    op = arguments['operation_id']
                    return {'operation_id': op, 'api': 'seller', 'method': 'POST',
                            'path': CURRENT.get(op, m._SELLER_READS[op][0]),
                            'safety': 'read', **owner.metadata}
                return copy.deepcopy(owner.result)

        for mocked in (
            patch.dict('os.environ', {'OZON_CLI_STORE': 'demo', 'OZON_CLIENT_ID': 'fake',
                                      'OZON_API_KEY': 'fake'}, clear=True),
            patch.object(m, '_TRANSPORT_FACTORY', Transport),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)

    def params(self):
        return {'cursor': '', 'filter': {'since': '2026-12-01T00:00:00Z',
                                        'to': '2026-12-02T00:00:00Z'}, 'limit': 100}

    def test_current_exact_request_first_and_next_page_and_privacy(self):
        self.result['response'] = {
            'postings': [{'posting_number': '001-01', 'status': 'awaiting_packaging',
                          'customer': {'phone': 'PRIVATE'}, 'address': 'PRIVATE',
                          'analytics_data': {'buyer': 'PRIVATE'},
                          'products': [{'sku': '001', 'quantity': 2, 'buyer': 'PRIVATE'}]}],
            'has_next': True, 'cursor': 'next-page', 'customer': 'PRIVATE'}
        for op in CURRENT:
            for cursor in ('', 'next-page'):
                with self.subTest(op=op, cursor=cursor):
                    self.calls.clear()
                    params = self.params()
                    params['cursor'] = cursor
                    params['filter']['status'] = ['awaiting_packaging']
                    before = copy.deepcopy(params)
                    result = m.seller_read('demo', op, params)
                    self.assertEqual(params, before)
                    self.assertEqual(self.calls, [
                        ('ozon_describe_method', {'operation_id': op}),
                        ('ozon_call_method', {'operation_id': op, 'params': params})])
                    self.assertEqual(result, {
                        'postings': [{'posting_number': '001-01', 'status': 'awaiting_packaging',
                                      'products': [{'sku': '001', 'quantity': 2}]}],
                        'has_next': True, 'cursor': 'next-page'})
                    self.assertNotIn('PRIVATE', repr(result))
            with self.assertRaises(ValueError):
                m.call('demo', op, self.params())
        self.assertEqual(len(m.OPERATIONS), 4)

    def test_invalid_current_params_zero_transport(self):
        bodies = []
        for key in ('cursor', 'filter', 'limit'):
            bodies.append({k: v for k, v in self.params().items() if k != key})
        for key, value in [('cursor', None), ('cursor', 'bad\n'), ('limit', True),
                           ('limit', 0), ('limit', 1001), ('offset', 0), ('with', {})]:
            bodies.append({**self.params(), key: value})
        for window in ({}, {'since': '2026-12-01', 'to': '2026-12-02'},
                       {'since': '2026-12-01T00:00:00+00:00', 'to': '2026-12-02T00:00:00Z'},
                       {'since': 'badZ', 'to': '2026-12-02T00:00:00Z'},
                       {'since': '2026-12-03T00:00:00Z', 'to': '2026-12-02T00:00:00Z'}):
            bodies.append({**self.params(), 'filter': window})
        for value in ('awaiting_packaging', [], [1], [''], ['bad\n'], {'confirm': True}):
            body = self.params()
            body['filter']['status'] = value
            bodies.append(body)
        body = self.params()
        body['filter']['confirm'] = True
        bodies.append(body)
        for op in CURRENT:
            for body in bodies:
                with self.subTest(op=op, body=body), self.assertRaises(m.AdapterError) as caught:
                    m.seller_read('demo', op, body)
                self.assertEqual(caught.exception.args, ('invalid_seller_params',))
        self.assertEqual(self.calls, [])

    def test_metadata_rejection_before_business_call(self):
        for op in CURRENT:
            for key, value in [('path', '/v3/posting/fbs/list'), ('method', 'GET'),
                               ('safety', 'write'), ('api', 'performance'), ('operation_id', 'other')]:
                self.calls.clear()
                self.metadata = {key: value}
                with self.assertRaises(m.AdapterError) as caught:
                    m.seller_read('demo', op, self.params())
                self.assertEqual(caught.exception.args, ('method_metadata_not_approved',))
                self.assertEqual(len(self.calls), 1)

    def test_finance_fixed_error_categories_no_retry_or_raw_text(self):
        cases = [
            ({'ok': False, 'error_type': 'OzonClientValidationError', 'message': 'PRIVATE'}, 'seller_schema_rejected'),
            ({'ok': False, 'error_type': 'error', 'message': 'PRIVATE'}, 'seller_schema_rejected'),
            ({'ok': False, 'error': 'PRIVATE'}, 'seller_schema_rejected'),
            ({'ok': False, 'response': {'error': 'PRIVATE'}}, 'seller_schema_rejected'),
        ]
        for code in (400, 401, 403, 404, 429, 500, 503):
            cases.append(({'ok': False, 'status_code': code, 'error': 'PRIVATE'}, 'seller_http_' + str(code)))
            cases.append(({'ok': False, 'response': {'http_status': str(code)}}, 'seller_http_' + str(code)))
        for op, params in FINANCE.items():
            for response, expected in cases:
                self.calls.clear()
                self.result = response
                with self.subTest(op=op, response=response), self.assertRaises(m.AdapterError) as caught:
                    m.seller_read('demo', op, params)
                self.assertEqual(caught.exception.args, (expected,))
                self.assertEqual(len(self.calls), 2)

    def test_mcp_error_envelopes_sanitized(self):
        for body, expected in [({'error_type': 'OzonClientValidationError', 'message': 'PRIVATE'}, 'seller_schema_rejected'),
                               ({'status_code': 400, 'error': 'PRIVATE'}, 'seller_http_400')]:
            import json
            for envelope in ({'isError': True, 'structuredContent': body},
                             {'isError': True, 'content': [{'type': 'text', 'text': json.dumps(body)}]}):
                transport = m._Transport()
                with patch.object(transport, 'rpc', return_value=envelope) as rpc:
                    with self.assertRaises(m.AdapterError) as caught:
                        transport.tool('ozon_call_method', {})
                    self.assertEqual(caught.exception.args, (expected,))
                    self.assertEqual(rpc.call_count, 1)

    def test_native_line_id_projection_is_narrow_and_lossless(self):
        for native in ('N1', '0001', 7, 0):
            for op in CURRENT:
                with self.subTest(native=native, op=op):
                    self.result['response'] = {
                        'postings': [{'posting_number': '001-01', 'products': [
                            {'sku': '001', 'line_id': native, 'customer': 'PRIVATE',
                             'phone': 'PRIVATE', 'quantity': 2}]}],
                        'has_next': False, 'cursor': ''}
                    result = m.seller_read('demo', op, self.params())
                    self.assertEqual(result['postings'][0]['products'], [
                        {'sku': '001', 'line_id': native, 'quantity': 2}])
                    self.assertNotIn('PRIVATE', repr(result))
        for native in (True, False, None, [], {}, ['N1'], {'id': 'N1'},
                       1.5, '', '  ', 'N\n1', 'x' * 257):
            with self.subTest(invalid=repr(native)):
                self.result['response'] = {
                    'postings': [{'products': [{'sku': '001', 'line_id': native}]}],
                    'has_next': False, 'cursor': ''}
                result = m.seller_read('demo', 'PostingFbsList', self.params())
                self.assertEqual(result['postings'][0]['products'], [{'sku': '001'}])

    def test_gateway_to_order_reads_native_identity_consistency(self):
        from order_reads.seller_orders_v2 import collect, OPS

        for scheme in ('fbs', 'fbo'):
            for native in ('N1', '0001', 7):
                calls = []
                posting = {
                    'posting_number': '001-01', 'shipment_date': '2026-12-02T00:00:00Z',
                    'customer': {'phone': 'PRIVATE'}, 'address': 'PRIVATE',
                    'products': [{'sku': '001', 'offer_id': 'offer-01',
                                  'line_id': native, 'quantity': 2, 'buyer': 'PRIVATE'}]}

                class RoutedTransport:
                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        pass

                    def tool(self, name, arguments):
                        calls.append((name, copy.deepcopy(arguments)))
                        op = arguments['operation_id']
                        if name == 'ozon_describe_method':
                            return {'operation_id': op, 'api': 'seller', 'method': 'POST',
                                    'path': m._SELLER_READS[op][0], 'safety': 'read'}
                        if op == OPS[scheme + '_list']:
                            response = {'postings': [posting], 'has_next': False, 'cursor': ''}
                        elif op == OPS[scheme + '_get']:
                            response = {'result': posting}
                        elif op == OPS['returns']:
                            response = {'returns': [
                                {'id': '01', 'posting_number': '001-01', 'schema': scheme,
                                 'product': {'sku': '001', 'offer_id': 'offer-01', 'quantity': 1}},
                                {'id': '02', 'posting_number': '001-01', 'schema': scheme,
                                 'product': {'sku': '001', 'offer_id': 'offer-01',
                                             'quantity': 1, 'line_id': native}}],
                                'has_next': False}
                        else:
                            raise AssertionError('unexpected operation')
                        return {'ok': True, 'response': copy.deepcopy(response)}

                with self.subTest(scheme=scheme, native=native), patch.object(
                        m, '_TRANSPORT_FACTORY', RoutedTransport):
                    listed, _ = collect('order list', {
                        'live': 'seller', 'store': 'demo', 'scheme': scheme,
                        'from': '2026-12-01', 'to': '2026-12-02', 'tz': 'UTC'}, {})
                    shown, _ = collect('order show', {
                        'live': 'seller', 'store': 'demo', 'scheme': scheme,
                        'posting': '001-01'}, {})
                    returned, meta = collect('return list', {
                        'live': 'seller', 'store': 'demo', 'include': 'posting-lines'}, {})
                    lines = [listed['orders']['records'][0]['items'][0],
                             shown['orders']['records'][0]['items'][0],
                             *returned['returns']['records']]
                    for line in lines:
                        self.assertEqual(line['line_id'], str(native))
                        self.assertEqual(line['line_identity_source'], 'platform:line_id')
                        self.assertIs(line['line_identity_derived'], False)
                    self.assertEqual(meta['posting_line_queries'], 1)
                    self.assertNotIn('PRIVATE', repr((listed, shown, returned, meta)))
                    business = [args['operation_id'] for name, args in calls
                                if name == 'ozon_call_method']
                    self.assertEqual(business, [OPS[scheme + '_list'], OPS[scheme + '_get'],
                                                OPS['returns'], OPS[scheme + '_get']])

    def test_single_result_wrapper_matches_root_projection(self):
        page = {
            'postings': [{'posting_number': '001-01', 'customer': 'PRIVATE',
                          'products': [{'sku': '001', 'line_id': '0001',
                                        'quantity': 2, 'buyer': 'PRIVATE'}]}],
            'has_next': True, 'cursor': 'next-page', 'address': 'PRIVATE'}
        for op in CURRENT:
            for payload in (page, {'postings': [], 'has_next': False, 'cursor': ''}):
                with self.subTest(op=op, empty=not payload['postings']):
                    self.result = {'ok': True, 'response': copy.deepcopy(payload)}
                    expected = m.seller_read('demo', op, self.params())
                    self.result['response'] = {'result': copy.deepcopy(payload)}
                    before = copy.deepcopy(self.result)
                    self.calls.clear()
                    actual = m.seller_read('demo', op, self.params())
                    self.assertEqual(actual, expected)
                    self.assertEqual(self.result, before)
                    self.assertNotIn('PRIVATE', repr(actual))
                    self.assertEqual(self.calls, [
                        ('ozon_describe_method', {'operation_id': op}),
                        ('ozon_call_method', {'operation_id': op, 'params': self.params()})])
                    with self.assertRaises(ValueError):
                        m.call('demo', op, self.params())
        self.assertEqual(len(m.OPERATIONS), 4)

    def test_result_wrapper_rejects_ambiguous_malformed_and_error_payloads(self):
        page = {'postings': [], 'has_next': False, 'cursor': ''}
        cases = [({'result': value}, 'seller_schema_rejected')
                 for value in (None, [], 'PRIVATE', True, {'result': page})]
        for key in page:
            cases.append(({'result': {k: v for k, v in page.items() if k != key}},
                          'seller_schema_rejected'))
            cases.append(({'result': page, key: page[key]}, 'seller_schema_rejected'))
        for key, value in (('postings', [None]), ('postings', {}),
                           ('has_next', 1), ('cursor', None),
                           ('postings', [{'products': [None]}]),
                           ('result', {}), ('ok', False), ('isError', True),
                           ('error', 'PRIVATE'),
                           ('error_type', 'OzonClientValidationError'),
                           ('error_type', 'error'), ('status_code', 403),
                           ('http_status', '429')):
            expected = ('seller_http_403' if key == 'status_code' else
                        'seller_http_429' if key == 'http_status' else
                        'seller_schema_rejected')
            cases.append(({'result': {**page, key: value}}, expected))
        cases.extend([
            ({'result': page, 'ok': False}, 'seller_schema_rejected'),
            ({'result': page, 'error': 'PRIVATE'}, 'seller_schema_rejected'),
            ({'result': page, 'status_code': 500}, 'seller_http_500'),
        ])
        for op in CURRENT:
            for response, expected in cases:
                with self.subTest(op=op, response=response):
                    self.result = {'ok': True, 'response': copy.deepcopy(response)}
                    self.calls.clear()
                    with self.assertRaises(m.AdapterError) as caught:
                        m.seller_read('demo', op, self.params())
                    self.assertEqual(caught.exception.args, (expected,))
                    self.assertNotIn('PRIVATE', str(caught.exception))
                    self.assertEqual(len(self.calls), 2)

    def test_current_response_schema_rejected(self):
        for response in ({}, {'postings': {}, 'has_next': False, 'cursor': ''},
                         {'postings': [], 'has_next': 1, 'cursor': ''},
                         {'postings': [], 'has_next': False, 'cursor': None},
                         {'postings': [{'products': [None]}], 'has_next': False, 'cursor': ''}):
            self.result = {'ok': True, 'response': response}
            with self.assertRaises(m.AdapterError) as caught:
                m.seller_read('demo', 'PostingFbsList', self.params())
            self.assertEqual(caught.exception.args, ('seller_schema_rejected',))


if __name__ == '__main__':
    unittest.main()
