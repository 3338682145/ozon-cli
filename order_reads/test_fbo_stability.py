"""Offline detail identity and sanitized failure regressions."""
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from .seller_orders_v2 import collect


class FboStabilityTests(unittest.TestCase):
    def setUp(self):
        self.error = type('AdapterError', (Exception,), {})
        self.read = Mock()
        module = types.ModuleType('readonly_mcp')
        module.AdapterError = self.error
        module.seller_read = self.read
        patcher = patch.dict(sys.modules, {'readonly_mcp': module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.options = {'live': 'seller', 'store': 'demo', 'scheme': 'fbo'}
        self.window = {'from': '2026-12-01', 'to': '2026-12-02', 'tz': 'UTC'}

    def posting(self):
        return {'posting_number': 'P1', 'shipment_date': '2026-12-03T00:00:00Z',
                'products': [{'sku': '001', 'line_id': 'L1', 'quantity': 1}],
                'customer': 'PRIVATE_CUSTOMER', 'unknown': 'PRIVATE_SECRET'}

    def test_failure_classification_exact_allowlist_no_retry(self):
        reasons = ('method_metadata_not_approved', 'seller_schema_rejected',
                   'seller_http_404', 'seller_http_410', 'seller_http_429')
        for scheme in ('fbo', 'fbs'):
            for command in ('order list', 'order show'):
                for reason in reasons:
                    with self.subTest(scheme=scheme, command=command, reason=reason):
                        self.read.reset_mock()
                        self.read.side_effect = self.error(reason)
                        data, meta = collect(command, {
                            **self.options, **self.window, 'scheme': scheme,
                            'posting': 'P1', 'max_pages': '10'}, {})
                        self.assertEqual(data, {})
                        self.assertEqual(meta['status'], 'blocked')
                        self.assertIn('seller_read_failed', meta['missing_reasons'])
                        self.assertIn(reason, meta['missing_reasons'])
                        self.assertIn('pages_incomplete', meta['missing_reasons'])
                        self.assertEqual(self.read.call_count, 1)
                        expected = ('PostingFboList' if scheme == 'fbo' else 'PostingFbsList')
                        if command == 'order show':
                            expected = ('PostingAPI_GetFboPosting' if scheme == 'fbo'
                                        else 'PostingAPI_GetFbsPostingV3')
                        self.assertEqual(self.read.call_args.args[1], expected)

    def test_exception_details_never_projected(self):
        for args in [('PRIVATE_SECRET',),
                     ('seller_http_404 PRIVATE_SECRET',),
                     ('seller_schema_rejected\nPRIVATE_SECRET',),
                     ('seller_http_410', 'PRIVATE_SECRET'),
                     ({'reason': 'seller_http_404', 'token': 'PRIVATE_SECRET'},),
                     ('seller_http_499',), ()]:
            with self.subTest(args=args):
                self.read.reset_mock()
                self.read.side_effect = self.error(*args)
                data, meta = collect('order show', self.options, {'posting': 'P1'})
                self.assertEqual(data, {})
                self.assertEqual(meta['missing_reasons'],
                                 ['pages_incomplete', 'posting_not_found', 'seller_read_failed'])
                self.assertNotIn('PRIVATE_', json.dumps((data, meta)))
                self.assertEqual(self.read.call_count, 1)

    def test_show_same_identity_wrapped_or_direct_one_call(self):
        for scheme in ('fbo', 'fbs'):
            for wrapped in (False, True):
                with self.subTest(scheme=scheme, wrapped=wrapped):
                    self.read.reset_mock()
                    raw = self.posting()
                    self.read.return_value = {'result': raw} if wrapped else raw
                    data, meta = collect('order show', {**self.options, 'scheme': scheme},
                                         {'posting': 'P1', 'max_pages': '10'})
                    self.assertEqual(meta['status'], 'ok')
                    self.assertTrue(meta['complete'])
                    self.assertTrue(meta['reached_end'])
                    self.assertTrue(data['orders']['complete'])
                    self.assertIsNone(meta['next_cursor'])
                    self.assertNotIn('pages_incomplete', meta['missing_reasons'])
                    self.assertNotIn('PRIVATE_', json.dumps((data, meta)))
                    self.read.assert_called_once()
                    self.assertEqual(self.read.call_args.args[2], {'posting_number': 'P1'})

    def test_show_unverified_identity_or_shape_is_not_complete(self):
        for payload in ({}, {'posting_number': 'OTHER'}, {'posting_number': True},
                        [self.posting()], {'postings': [self.posting()]}, None):
            for wrapped in (False, True):
                with self.subTest(payload=payload, wrapped=wrapped):
                    self.read.reset_mock()
                    self.read.return_value = {'result': payload} if wrapped else payload
                    data, meta = collect('order show', self.options, {'posting': 'P1'})
                    self.assertEqual(data, {})
                    self.assertFalse(meta['complete'])
                    self.assertFalse(meta['reached_end'])
                    self.assertIn('pages_incomplete', meta['missing_reasons'])
                    self.assertEqual(self.read.call_count, 1)

    def test_show_missing_fields_remain_partial_without_inference(self):
        for missing in ('shipment_date', 'products'):
            with self.subTest(missing=missing):
                self.read.reset_mock()
                raw = self.posting()
                del raw[missing]
                self.read.return_value = raw
                data, meta = collect('order show', self.options, {'posting': 'P1'})
                self.assertEqual(meta['status'], 'partial')
                self.assertFalse(data['orders']['complete'])
                record = data['orders']['records'][0]
                self.assertNotIn('delivered_at', record)
                if missing == 'shipment_date':
                    self.assertIn('deadline_unknown', meta['missing_reasons'])
                    self.assertNotIn('promised_at', record)
                else:
                    self.assertIn('product_lines_missing', meta['missing_reasons'])
                    self.assertEqual(record['items'], [])
                self.assertEqual(self.read.call_count, 1)

    def test_second_page_schema_failure_preserves_records_without_fallback(self):
        for scheme in ('fbo', 'fbs'):
            with self.subTest(scheme=scheme):
                self.read.reset_mock()
                self.read.side_effect = [
                    {'postings': [self.posting()], 'has_next': True, 'cursor': 'next'},
                    self.error('seller_schema_rejected')]
                data, meta = collect('order list', {
                    **self.options, **self.window, 'scheme': scheme, 'max_pages': '10'}, {})
                self.assertEqual(meta['status'], 'partial')
                self.assertFalse(data['orders']['complete'])
                self.assertEqual(len(data['orders']['records']), 1)
                self.assertIn('seller_schema_rejected', meta['missing_reasons'])
                self.assertIn('seller_read_failed', meta['missing_reasons'])
                self.assertEqual(self.read.call_count, 2)
                self.assertEqual(self.read.call_args_list[0].args[1],
                                 self.read.call_args_list[1].args[1])


if __name__ == '__main__':
    unittest.main()
