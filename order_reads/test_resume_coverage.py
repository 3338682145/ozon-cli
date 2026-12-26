"""Synthetic continuation coverage regressions; no transport or network access."""
import sys
import types
import unittest
from unittest.mock import Mock, patch

from .seller_orders_v2 import collect


class ResumeCoverageTests(unittest.TestCase):
    def setUp(self):
        self.call = Mock()
        module = types.ModuleType('readonly_mcp')
        module.seller_read = self.call
        module.AdapterError = type('AdapterError', (Exception,), {})
        patcher = patch.dict(sys.modules, {'readonly_mcp': module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.options = {'live': 'seller', 'store': 'demo', 'scheme': 'fbs'}
        self.window = {'from': '2026-12-01', 'to': '2026-12-02', 'tz': 'UTC'}

    def posting(self, name='P1'):
        return {'posting_number': name, 'shipment_date': '2026-12-03T00:00:00Z',
                'products': [{'sku': '001', 'line_id': 'L1', 'quantity': 1}]}

    def assert_resumed_tail(self, data, meta, key, count):
        self.assertEqual(meta['status'], 'partial')
        self.assertFalse(meta['complete'])
        self.assertTrue(meta['reached_end'])
        self.assertIsNone(meta['next_cursor'])
        self.assertIn('earlier_pages_not_requested', meta['missing_reasons'])
        self.assertNotIn('pages_incomplete', meta['missing_reasons'])
        self.assertFalse(data[key]['complete'])
        self.assertEqual(len(data[key]['records']), count)

    def test_order_list_export_resumed_final_page(self):
        for scheme in ('fbo', 'fbs'):
            for verb in ('list', 'export'):
                for empty in (False, True):
                    for wrapped in (False, True):
                        with self.subTest(scheme=scheme, verb=verb, empty=empty, wrapped=wrapped):
                            payload = {'postings': [] if empty else [self.posting()],
                                       'has_next': False, 'cursor': ''}
                            self.call.return_value = {'result': payload} if wrapped else payload
                            data, meta = collect('order ' + verb,
                                                 {**self.options, **self.window, 'scheme': scheme},
                                                 {'cursor': 'resume/+==007'})
                            self.assert_resumed_tail(data, meta, 'orders', 0 if empty else 1)
                            self.assertEqual(meta['missing_reasons'], ['earlier_pages_not_requested'])
                            self.assertEqual(self.call.call_args.args[2]['cursor'], 'resume/+==007')

    def test_return_list_reconcile_resumed_final_page(self):
        raw = {'id': 13, 'posting_number': 'P1',
               'product': {'sku': '001', 'line_id': 'L1'}}
        for command in ('return list', 'return reconcile'):
            for empty in (False, True):
                with self.subTest(command=command, empty=empty):
                    self.call.return_value = {'returns': [] if empty else [raw], 'has_next': False}
                    data, meta = collect(command, self.options, {'cursor': '12'})
                    self.assert_resumed_tail(data, meta, 'returns', 0 if empty else 1)
                    self.assertEqual(self.call.call_args.args[2]['last_id'], 12)

    def test_unfulfilled_positive_offset_final_page(self):
        for empty in (False, True):
            with self.subTest(empty=empty):
                self.call.return_value = {'result': {'postings': [] if empty else [self.posting()],
                                                      'has_next': False}}
                data, meta = collect('order unfulfilled', self.options, {'cursor': '7'})
                self.assert_resumed_tail(data, meta, 'orders', 0 if empty else 1)
                self.assertEqual(meta['missing_reasons'], ['earlier_pages_not_requested'])
                self.assertEqual(self.call.call_args.args[2]['offset'], 7)

    def test_resumed_multiple_pages_preserve_records_but_not_full_coverage(self):
        self.call.side_effect = [
            {'postings': [self.posting('P1')], 'has_next': True, 'cursor': 'tail'},
            {'postings': [self.posting('P2')], 'has_next': False, 'cursor': ''}]
        data, meta = collect('order export', {**self.options, **self.window},
                             {'cursor': 'middle', 'max_pages': '2'})
        self.assert_resumed_tail(data, meta, 'orders', 2)
        self.assertEqual(meta['pages'], 2)

    def test_resumed_truncation_reports_both_gaps(self):
        self.call.return_value = {'postings': [self.posting()], 'has_next': True, 'cursor': 'next'}
        data, meta = collect('order list', {**self.options, **self.window}, {'cursor': 'middle'})
        self.assertFalse(meta['complete'])
        self.assertFalse(meta['reached_end'])
        self.assertEqual(meta['next_cursor'], 'next')
        self.assertEqual(meta['missing_reasons'], ['earlier_pages_not_requested', 'pages_incomplete'])
        self.assertEqual(len(data['orders']['records']), 1)

    def test_first_page_and_detail_keep_full_pagination_coverage(self):
        cases = [
            ('order list', self.window, {'cursor': ''},
             {'postings': [self.posting()], 'has_next': False, 'cursor': ''}, 'orders'),
            ('order unfulfilled', {}, {'cursor': '0'},
             {'result': {'postings': [self.posting()], 'has_next': False}}, 'orders'),
            ('return list', {}, {'cursor': '0'},
             {'returns': [], 'has_next': False}, 'returns'),
            ('order show', {}, {'posting': 'P1'}, {'result': self.posting()}, 'orders')]
        for command, extra, row, response, key in cases:
            with self.subTest(command=command):
                self.call.return_value = response
                data, meta = collect(command, {**self.options, **extra}, row)
                self.assertEqual(meta['status'], 'ok')
                self.assertTrue(meta['complete'])
                self.assertTrue(meta['reached_end'])
                self.assertTrue(data[key]['complete'])
                self.assertIsNone(meta['next_cursor'])
                self.assertNotIn('earlier_pages_not_requested', meta['missing_reasons'])


if __name__ == '__main__':
    unittest.main()
