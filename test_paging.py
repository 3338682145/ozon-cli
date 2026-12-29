"""Offline pagination checks; no transport, credentials or production writes."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import unittest
from unittest.mock import patch

import paging


class FakeGateway:
    def __init__(self, op, responses):
        self.op = op
        self.responses = list(responses)
        self.calls = []
        self.descriptions = 0

    def describe(self, op):
        self.descriptions += 1
        raise AssertionError('Paging must delegate contract checks to Gateway.call')

    def call(self, op, params):
        self.calls.append((op, deepcopy(params)))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        # A hostile service must not mutate caller-owned params.
        params.clear()
        return response


class PagingTests(unittest.TestCase):
    def setUp(self):
        self.approval = patch.object(paging.gateway, 'approved', return_value=True)
        self.approval.start()
        self.addCleanup(self.approval.stop)

    def fetch(self, responses, params=None, op='ProductAPI_GetProductList', **kw):
        g = FakeGateway(op, responses)
        result = paging.fetch(g, op, params or {}, **kw)
        self.assertEqual(set(result), {'complete', 'items', 'errors', 'meta'})
        return result, g

    def test_nested_last_id_and_string_total(self):
        params = {'filter': {'visibility': 'ALL'}, 'limit': 1}
        original = deepcopy(params)
        result, g = self.fetch([
            {'result': {'items': [{'id': 1}], 'last_id': 'a', 'total': '2'}},
            {'result': {'items': [{'id': 2}], 'last_id': 'b', 'total': '2'}},
        ], params)
        self.assertTrue(result['complete'])
        self.assertEqual(result['items'], [{'id': 1}, {'id': 2}])
        self.assertEqual(g.calls[1][1]['last_id'], 'a')
        self.assertEqual(params, original)
        self.assertEqual(g.descriptions, 0)

    def test_attributes_result_array(self):
        result, _ = self.fetch([{'result': [1], 'last_id': 'a', 'total': '1'}],
                               op='ProductAPI_GetProductAttributesV4')
        self.assertEqual(result['items'], [1])
        self.assertTrue(result['complete'])

    def test_every_cursor_collection(self):
        for op, (position, collection) in paging._SPECS.items():
            if position == 'page':
                continue
            with self.subTest(op=op):
                first = {collection: [1], position: 'next', 'has_next': True}
                second = {collection: [2], position: 'end', 'has_next': False}
                result, g = self.fetch([first, second], op=op)
                self.assertEqual(result['items'], [1, 2])
                self.assertEqual(g.calls[1][1][position], 'next')
                self.assertTrue(result['complete'])

    def test_performance_page_and_path_params(self):
        for op, collection in [('GetProductsV2', 'products'), ('ListCampaigns', 'list')]:
            result, g = self.fetch([{collection: [1, 2]}, {collection: [3]}],
                                   {'page': 1, 'pageSize': 2, 'campaignId': '123'}, op=op)
            self.assertTrue(result['complete'])
            self.assertEqual(g.calls[1][1]['page'], 2)
            self.assertEqual(g.calls[1][1]['campaignId'], '123')

    def test_max_pages_resumes_without_repeating(self):
        result, g = self.fetch([{'result': {'items': [1], 'last_id': 'a'}}], max_pages=1)
        self.assertFalse(result['complete'])
        self.assertTrue(result['meta']['resumable'])
        resumed, _ = self.fetch([{'result': {'items': [2], 'last_id': ''}}],
                                result['meta']['next_params'])
        self.assertEqual(resumed['items'], [2])
        self.assertTrue(resumed['complete'])
        self.assertEqual(len(g.calls), 1)

    def test_exception_keeps_results_and_failed_request(self):
        result, g = self.fetch([{'result': {'items': [1], 'last_id': 'a'}},
                                RuntimeError('credential-must-not-leak')])
        self.assertEqual(result['items'], [1])
        self.assertEqual(result['meta']['pages'], 1)
        self.assertEqual(result['meta']['next_params']['last_id'], 'a')
        self.assertNotIn('credential-must-not-leak', repr(result))
        self.assertEqual(len(g.calls), 2)

    def test_first_exception(self):
        result, _ = self.fetch([ValueError('private')])
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'], [])
        self.assertEqual(result['meta']['pages'], 0)

    def test_cursor_cycle(self):
        result, g = self.fetch([
            {'result': {'items': [1], 'last_id': 'a'}},
            {'result': {'items': [2], 'last_id': 'b'}},
            {'result': {'items': [3], 'last_id': 'a'}},
        ])
        self.assertEqual(result['meta']['stop_reason'], 'repeated_cursor')
        self.assertFalse(result['meta']['resumable'])
        self.assertEqual(len(g.calls), 3)

    def test_starting_cursor_repeated(self):
        result, g = self.fetch([{'result': {'items': [1], 'last_id': 'a'}}], {'last_id': 'a'})
        self.assertEqual(result['meta']['stop_reason'], 'repeated_cursor')
        self.assertEqual(len(g.calls), 1)

    def test_empty_page(self):
        for has_next, complete in [(True, False), (False, True), (None, True)]:
            result, g = self.fetch([{'result': {'items': [], 'has_next': has_next}}])
            self.assertEqual(result['complete'], complete)
            self.assertEqual(len(g.calls), 1)

    def test_missing_cursor_with_more_results(self):
        for fields in [{'has_next': True}, {'total': 10}]:
            result, _ = self.fetch([{'result': dict(items=[1], **fields)}])
            self.assertEqual(result['meta']['stop_reason'], 'missing_cursor')
            self.assertFalse(result['complete'])

    def test_resumed_cursor_total_is_not_suffix_count(self):
        result, g = self.fetch([
            {'result': {'items': [1], 'last_id': 'b', 'total': 1}},
            {'result': {'items': [], 'last_id': ''}},
        ], {'last_id': 'a'})
        self.assertTrue(result['complete'])
        self.assertEqual(len(g.calls), 2)

    def test_bad_response_does_not_leak(self):
        for response in [None, [], {'secret': 'private'}, {'result': {'items': 'private'}},
                         {'result': {'items': [1], 'total': 'private'}},
                         {'result': {'items': [1], 'has_next': 'private'}}]:
            with self.subTest(response=response):
                result, _ = self.fetch([response])
                self.assertFalse(result['complete'])
                self.assertEqual(result['meta']['stop_reason'], 'invalid_page')
                self.assertNotIn('private', repr(result))

    def test_unsupported_and_not_approved_never_described(self):
        g = FakeGateway('ProductAPI_GetProductList', [])
        for op in ['Unknown', 'ActionsCandidates', 'DeleteProduct']:
            with self.assertRaises(ValueError):
                paging.fetch(g, op, {})
        with patch.object(paging.gateway, 'approved', return_value=False):
            with self.assertRaises(ValueError):
                paging.fetch(g, g.op, {})
        self.assertEqual(g.descriptions, 0)
        self.assertEqual(g.calls, [])

    def test_bad_parameters_never_call(self):
        for params, limit in [({}, 0), ({}, True), ({}, 1001), ([], 1),
                              ({'limit': 0}, 1), ({'limit': True}, 1),
                              ({'limit': '5'}, 1), ({'last_id': 3}, 1)]:
            g = FakeGateway('ProductAPI_GetProductList', [])
            with self.assertRaises(ValueError):
                paging.fetch(g, g.op, params, limit)
            self.assertEqual(g.calls, [])
        for params in [{'page': 0}, {'page': True}, {'pageSize': '2'}]:
            g = FakeGateway('ListCampaigns', [])
            with self.assertRaises(ValueError):
                paging.fetch(g, g.op, params)
            self.assertEqual(g.calls, [])

    def test_gateway_contract_failure_is_partial_without_extra_discovery(self):
        result, g = self.fetch([ValueError('private contract failure')])
        self.assertFalse(result['complete'])
        self.assertEqual(result['meta']['stop_reason'], 'call_failed')
        self.assertEqual(len(g.calls), 1)
        self.assertEqual(g.descriptions, 0)
        self.assertNotIn('private', repr(result))

    def test_empty_page_with_new_cursor_continues(self):
        for op, (position, collection) in paging._SPECS.items():
            with self.subTest(op=op):
                first = {collection: [], 'has_next': True}
                if position != 'page':
                    first[position] = 'next'
                result, g = self.fetch([
                    first, {collection: [1], 'has_next': False},
                ], op=op)
                self.assertTrue(result['complete'])
                self.assertEqual(result['items'], [1])
                self.assertEqual(len(g.calls), 2)
                self.assertEqual(g.calls[1][1][position],
                                 2 if position == 'page' else 'next')

    def test_empty_page_missing_or_repeated_cursor_is_partial(self):
        for cursor, reason in [(None, 'missing_cursor'), ('', 'missing_cursor'),
                               ('a', 'repeated_cursor')]:
            fields = {'items': [], 'has_next': True}
            if cursor is not None:
                fields['last_id'] = cursor
            result, g = self.fetch([{'result': fields}], {'last_id': 'a'})
            self.assertFalse(result['complete'])
            self.assertFalse(result['meta']['resumable'])
            self.assertEqual(result['meta']['stop_reason'], reason)
            self.assertEqual(len(g.calls), 1)

    def test_empty_page_limit_and_resume(self):
        result, g = self.fetch([
            {'result': {'items': [], 'has_next': True, 'last_id': 'a'}},
        ], max_pages=1)
        self.assertFalse(result['complete'])
        self.assertTrue(result['meta']['resumable'])
        self.assertEqual(result['meta']['stop_reason'], 'max_pages')
        self.assertEqual(result['meta']['next_cursor'], 'a')
        self.assertEqual(len(g.calls), 1)
        resumed, _ = self.fetch([
            {'result': {'items': [1], 'has_next': False}},
        ], result['meta']['next_params'])
        self.assertTrue(resumed['complete'])
        self.assertEqual(resumed['items'], [1])

    def test_total_and_termination_contradictions_are_partial(self):
        for fields in [
            {'items': [], 'total': 1, 'has_next': False},
            {'items': [1], 'total': 2, 'has_next': False},
            {'items': [1, 2], 'total': 1},
            {'items': [1], 'total': 1, 'has_next': True, 'last_id': 'a'},
            {'items': [], 'total': 0, 'has_next': True, 'last_id': 'a'},
            {'items': [1], 'total': 2, 'last_id': ''},
        ]:
            with self.subTest(fields=fields):
                result, g = self.fetch([{'result': fields}])
                self.assertFalse(result['complete'])
                self.assertFalse(result['meta']['resumable'])
                self.assertEqual(len(g.calls), 1)

    def test_previous_total_still_checks_terminal_page(self):
        for fields in [{'items': [], 'has_next': False}, {'items': []},
                       {'items': [2], 'total': 2, 'has_next': False}]:
            with self.subTest(fields=fields):
                result, g = self.fetch([
                    {'result': {'items': [1], 'total': 3, 'last_id': 'a'}},
                    {'result': fields},
                ])
                self.assertFalse(result['complete'])
                self.assertFalse(result['meta']['resumable'])
                self.assertEqual(len(g.calls), 2)

    def test_page_total_and_termination_contradiction(self):
        result, g = self.fetch([
            {'list': [1], 'total': 5, 'has_next': False},
        ], {'page': 2, 'pageSize': 2}, op='ListCampaigns')
        self.assertFalse(result['complete'])
        self.assertEqual(result['meta']['stop_reason'], 'inconsistent_total')
        self.assertEqual(len(g.calls), 1)

    def test_concurrent_and_reentrant_independent_state(self):
        def run(_):
            return self.fetch([{'result': {'items': [1], 'last_id': 'a'}},
                               {'result': {'items': [], 'last_id': ''}}])
        with ThreadPoolExecutor(max_workers=4) as pool:
            outputs = list(pool.map(run, range(8)))
        for result, g in outputs:
            self.assertTrue(result['complete'])
            self.assertEqual(result['items'], [1])
            self.assertEqual(len(g.calls), 2)
        self.assertIsNot(outputs[0][0]['items'], outputs[1][0]['items'])


if __name__ == '__main__':
    unittest.main()
