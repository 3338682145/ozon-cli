"""Synthetic transport mocks only; never opens a network connection."""
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from .seller_orders_v2 import collect, COMMAND_SET


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.options = {'live': 'seller', 'store': 'demo', 'scheme': 'fbs',
                        'from': '2026-12-01', 'to': '2026-12-02', 'tz': 'Europe/Moscow'}
        self.error = type('AdapterError', (Exception,), {})
        self.call = Mock()
        module = types.ModuleType('readonly_mcp')
        module.seller_read = self.call
        module.AdapterError = self.error
        self.patch = patch.dict(sys.modules, {'readonly_mcp': module})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def posting(self, name='P1'):
        return {'posting_number': name, 'status': 'awaiting_packaging',
                'created_at': '2026-12-01T00:00:00Z',
                'shipment_date': '2026-12-03T00:00:00Z',
                'customer': {'name': 'PRIVATE_BUYER'}, 'address': 'PRIVATE_ADDRESS',
                'unknown': {'token': 'PRIVATE_SECRET'},
                'products': [{'sku': 1, 'offer_id': '001', 'quantity': 2,
                              'name': 'PRIVATE_TEXT'}]}

    def test_order_verbs_schemes(self):
        for scheme in ('fbo', 'fbs'):
            for verb in ('list', 'show', 'export', 'unfulfilled'):
                if scheme == 'fbo' and verb == 'unfulfilled':
                    continue
                with self.subTest(scheme=scheme, verb=verb):
                    opts = {**self.options, 'scheme': scheme, 'posting': 'P1'}
                    if verb == 'unfulfilled':
                        opts = {k: v for k, v in opts.items() if k not in ('from', 'to', 'tz')}
                    payload = self.posting()
                    if verb in {'list', 'export'}:
                        payload = {'postings': [payload], 'has_next': False, 'cursor': ''}
                        self.call.return_value = payload
                    else:
                        if verb == 'unfulfilled':
                            payload = {'postings': [payload], 'has_next': False}
                        self.call.return_value = {'result': payload}
                    data, meta = collect('order ' + verb, opts, {})
                    self.assertEqual(data['orders']['records'][0]['posting'], 'P1')
                    self.assertNotIn('PRIVATE_', json.dumps((data, meta)))
                    self.assertNotIn('shipped_at', data['orders']['records'][0])
                    line = data['orders']['records'][0]['items'][0]
                    self.assertTrue(line['line_identity_derived'])
                    self.assertEqual(line['line_identity_source'], 'local:posting+sku')

    def test_missing_window_no_request(self):
        data, meta = collect('order list', {'live': 'seller', 'store': 'demo', 'scheme': 'fbs'}, {})
        self.assertEqual((data, meta['status']), ({}, 'blocked'))
        self.call.assert_not_called()

    def test_bounded_pages(self):
        self.call.return_value = {'postings': [self.posting()], 'has_next': True, 'cursor': 'page-2'}
        data, meta = collect('order list', self.options, {})
        self.assertEqual(self.call.call_count, 1)
        self.assertFalse(data['orders']['complete'])
        self.assertIn('pages_incomplete', meta['missing_reasons'])

    def test_duplicate_pages_stop(self):
        self.call.return_value = {'postings': [self.posting()], 'has_next': True, 'cursor': 'page-2'}
        data, meta = collect('order list', {**self.options, 'max_pages': '10'}, {})
        self.assertEqual(self.call.call_count, 2)
        self.assertIn('pagination_no_progress', meta['missing_reasons'])

    def test_return_cursor_and_minimal_projection(self):
        self.call.side_effect = [
            {'returns': [{'id': 12, 'posting_number': 'P1', 'product': {'sku': 1},
                          'customer': 'PRIVATE_BUYER'}], 'has_next': True},
            {'returns': [], 'has_next': False}]
        data, meta = collect('return reconcile', {'live': 'seller', 'store': 'demo', 'max_pages': '2'}, {})
        self.assertEqual(self.call.call_args.args[2]['last_id'], 12)
        self.assertNotIn('PRIVATE_', json.dumps(data))
        self.assertNotIn('received_quantity', data['returns']['records'][0])
        self.assertEqual(meta['status'], 'partial')

    def test_failures_sanitized_no_fallback(self):
        self.call.side_effect = self.error('PRIVATE_SECRET')
        data, meta = collect('order list', self.options, {})
        self.assertEqual(data, {})
        self.assertEqual(meta['status'], 'blocked')
        self.assertNotIn('PRIVATE_SECRET', json.dumps(meta))
        self.assertEqual(self.call.call_count, 1)

    def test_empty_success(self):
        self.call.return_value = {'postings': [], 'has_next': False, 'cursor': ''}
        data, meta = collect('order list', self.options, {})
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['orders']['records'], [])

    def test_blocked_paths(self):
        for command, row in [('order unfulfilled', {'scheme': 'fbo'}),
                             ('case show', {}), ('case list', {}), ('case deadlines', {}),
                             ('order list', {'as_of': '2026-12-01T00:00:00Z'})]:
            data, meta = collect(command, self.options, row)
            self.assertEqual((data, meta['status']), ({}, 'blocked'))
        self.call.assert_not_called()

    def test_rejections(self):
        for row in ({'apply': True}, {'fixture': 'x'}, {'source': 'mcp'},
                    {'store': ['a', 'b']}, {'limit': True}, {'max_pages': '101'}):
            with self.assertRaises(ValueError):
                collect('order list', self.options, row)
        self.call.assert_not_called()

    def test_current_list_export_contract(self):
        for scheme, operation in (('fbo', 'PostingFboList'), ('fbs', 'PostingFbsList')):
            for verb in ('list', 'export'):
                for wrapped in (False, True):
                    with self.subTest(scheme=scheme, verb=verb, wrapped=wrapped):
                        self.call.reset_mock(side_effect=True)
                        pages = [
                            {'postings': [self.posting('P1')], 'has_next': True, 'cursor': 'opaque/+==2'},
                            {'postings': [], 'has_next': False, 'cursor': ''}]
                        self.call.side_effect = [{'result': p} for p in pages] if wrapped else pages
                        data, meta = collect('order ' + verb, {
                            **self.options, 'scheme': scheme, 'status': 'awaiting_packaging',
                            'limit': '2', 'max_pages': '2'}, {})
                        expected = {'cursor': '', 'limit': 2, 'filter': {
                            'since': '2026-11-30T21:00:00Z', 'to': '2026-12-02T21:00:00Z',
                            'status': ['awaiting_packaging']}}
                        self.assertEqual(self.call.call_args_list[0].args, ('demo', operation, expected))
                        self.assertEqual(self.call.call_args_list[1].args,
                                         ('demo', operation, {**expected, 'cursor': 'opaque/+==2'}))
                        self.assertEqual(meta['pages'], 2)
                        self.assertTrue(meta['complete'])
                        self.assertIsNone(meta['next_cursor'])
                        self.assertEqual(data['orders']['records'][0]['posting'], 'P1')
                        self.assertNotIn('PRIVATE_', json.dumps((data, meta)))

    def test_current_resume_and_truncation(self):
        self.call.return_value = {'postings': [self.posting()], 'has_next': True, 'cursor': 'next-token'}
        _, meta = collect('order export', self.options, {'cursor': 'resume/+==007'})
        params = self.call.call_args.args[2]
        self.assertEqual(params['cursor'], 'resume/+==007')
        self.assertNotIn('offset', params)
        self.assertNotIn('status', params['filter'])
        self.assertEqual(meta['next_cursor'], 'next-token')
        self.assertIn('pages_incomplete', meta['missing_reasons'])

    def test_current_repeated_cursor_with_new_records_stops(self):
        self.call.side_effect = [
            {'postings': [self.posting('P1')], 'has_next': True, 'cursor': 'c2'},
            {'postings': [self.posting('P2')], 'has_next': True, 'cursor': 'c2'}]
        data, meta = collect('order list', self.options, {'max_pages': '10'})
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(len(data['orders']['records']), 2)
        self.assertIn('pagination_no_progress', meta['missing_reasons'])
        self.assertFalse(meta['complete'])

    def test_current_shapes_fail_closed_without_fallback(self):
        for payload in ([self.posting()], {'postings': []},
                        {'postings': [], 'has_next': False},
                        {'postings': [], 'has_next': 0, 'cursor': ''},
                        {'postings': [], 'has_next': False, 'cursor': 0},
                        {'postings': [], 'has_next': False, 'cursor': 'bad\n'},
                        {'postings': [None], 'has_next': False, 'cursor': ''}):
            with self.subTest(payload=payload):
                self.call.reset_mock(side_effect=True)
                self.call.return_value = {'result': payload}
                data, meta = collect('order list', self.options, {})
                self.assertEqual(data, {})
                self.assertEqual(meta['status'], 'blocked')
                self.assertIn('response_shape_unverified', meta['missing_reasons'])
                self.assertEqual(self.call.call_count, 1)

    def test_current_empty_continuation_stops(self):
        self.call.return_value = {'postings': [], 'has_next': True, 'cursor': 'next'}
        _, meta = collect('order list', self.options, {'max_pages': '10'})
        self.assertEqual(self.call.call_count, 1)
        self.assertIn('pagination_no_progress', meta['missing_reasons'])

    def test_current_second_page_failure_preserves_first_no_retry(self):
        self.call.side_effect = [
            {'postings': [self.posting()], 'has_next': True, 'cursor': 'next'},
            self.error('PRIVATE_SECRET')]
        data, meta = collect('order export', self.options, {'max_pages': '5'})
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(data['orders']['records'][0]['posting'], 'P1')
        self.assertEqual(meta['status'], 'partial')
        self.assertIn('seller_read_failed', meta['missing_reasons'])
        self.assertNotIn('PRIVATE_', json.dumps((data, meta)))
        self.assertTrue(all(c.args[1] == 'PostingFbsList' for c in self.call.call_args_list))

    def test_current_cursor_validation(self):
        for cursor in (0, True, None, ['x'], 'bad\n', 'x' * 4097):
            with self.subTest(cursor=cursor):
                with self.assertRaises(ValueError):
                    collect('order list', self.options, {'cursor': cursor})
        self.call.assert_not_called()

    def test_root_contract(self):
        from . import collect as root_collect, COMMAND_SET as root_commands
        self.assertIs(root_collect, collect)
        self.assertEqual(root_commands, COMMAND_SET)


if __name__ == '__main__':
    unittest.main()
