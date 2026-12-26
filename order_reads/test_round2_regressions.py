"""Offline regression cases; mocked readonly_mcp, no network access."""
import sys
import types
import unittest
from unittest.mock import Mock, patch

from .seller_orders_v2 import collect


class RoundTwoTests(unittest.TestCase):
    def setUp(self):
        self.call = Mock()
        module = types.ModuleType('readonly_mcp')
        module.seller_read = self.call
        module.AdapterError = type('AdapterError', (Exception,), {})
        patcher = patch.dict(sys.modules, {'readonly_mcp': module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.opts = {'live': 'seller', 'store': 'demo'}

    def ret(self, rid=12, posting='P1', sku='001', line='L1'):
        return {'id': rid, 'posting_number': posting,
                'product': {'sku': sku, 'line_id': line}}

    def test_shared_return_id_keeps_sku_line_and_posting(self):
        records = [self.ret(), self.ret(sku='002'), self.ret(line='L2'),
                   self.ret(posting='P2')]
        for command in ('return list', 'return reconcile'):
            with self.subTest(command=command):
                self.call.return_value = {'returns': records, 'has_next': False}
                data, _ = collect(command, self.opts, {})
                self.assertEqual(len(data['returns']['records']), 4)
                data, _ = collect(command, self.opts, {'sku': '002'})
                self.assertEqual(len(data['returns']['records']), 1)
                self.assertEqual(data['returns']['records'][0]['sku'], '002')

    def test_cross_page_identity_and_exact_duplicate(self):
        self.call.side_effect = [
            {'returns': [self.ret()], 'has_next': True},
            {'returns': [self.ret(), self.ret(sku='002')], 'has_next': False}]
        data, meta = collect('return list', self.opts, {'max_pages': '2', 'sku': '002'})
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(data['returns']['records'][0]['sku'], '002')
        self.assertIn('duplicate_or_conflicting_identity', meta['missing_reasons'])

    def test_incomplete_identity_preserved_without_dedup(self):
        for field in ('id', 'posting_number', 'sku', 'line_id'):
            with self.subTest(field=field):
                raw = self.ret()
                if field in ('sku', 'line_id'):
                    del raw['product'][field]
                else:
                    del raw[field]
                self.call.return_value = {'returns': [raw, raw], 'has_next': False}
                data, meta = collect('return reconcile', self.opts, {})
                self.assertEqual(len(data['returns']['records']), 2)
                self.assertEqual(meta['status'], 'partial')
                self.assertFalse(data['returns']['complete'])
                self.assertTrue(any('identity_missing' in g for g in meta['missing_reasons']))

    def test_return_no_last_id_uses_valid_large_final_id(self):
        self.call.side_effect = [
            {'returns': [self.ret(rid=9876543210)], 'has_next': True},
            {'returns': [], 'has_next': False}]
        _, meta = collect('return list', self.opts, {'max_pages': '2'})
        self.assertEqual(self.call.call_args_list[1].args[2]['last_id'], 9876543210)
        self.assertTrue(meta['complete'])

    def test_invalid_final_id_never_continues(self):
        for rid in (None, True, -1, 0, 1.5, 'x', '12\n', 2**63):
            with self.subTest(rid=rid):
                self.call.reset_mock(side_effect=True)
                self.call.return_value = {'returns': [self.ret(rid=rid)], 'has_next': True}
                data, meta = collect('return list', self.opts, {'max_pages': '3'})
                self.assertEqual(self.call.call_count, 1)
                self.assertEqual(len(data['returns']['records']), 1)
                self.assertIn('return_cursor_unavailable', meta['missing_reasons'])
                self.assertIn('pages_incomplete', meta['missing_reasons'])

    def test_nonincreasing_final_id_stops(self):
        for rid in (11, 12):
            self.call.reset_mock(side_effect=True)
            self.call.return_value = {'returns': [self.ret(rid=rid)], 'has_next': True}
            _, meta = collect('return list', self.opts, {'cursor': '12', 'max_pages': '3'})
            self.assertEqual(self.call.call_count, 1)
            self.assertIn('pagination_no_progress', meta['missing_reasons'])

    def test_fbs_explicit_in_process_time_is_not_created_time(self):
        opts = {**self.opts, 'scheme': 'fbs', 'from': '2026-12-01',
                'to': '2026-12-02', 'tz': 'Europe/Moscow'}
        raw = {'posting_number': 'P1', 'in_process_at': '2026-12-01T00:00:00Z',
               'shipment_date': '2026-12-03T00:00:00Z',
               'products': [{'sku': '001', 'line_id': 'L1', 'quantity': 1}]}
        for verb in ('list', 'export'):
            self.call.return_value = {'postings': [raw], 'has_next': False, 'cursor': ''}
            data, meta = collect('order ' + verb, opts, {'date_field': 'in_process_at'})
            self.assertEqual(meta['window']['date_field'], 'in_process_at')
            record = data['orders']['records'][0]
            self.assertIn('in_process_at', record)
            self.assertNotIn('created_at', record)
            self.assertEqual(self.call.call_args.args[2]['filter'], {
                'since': '2026-11-30T21:00:00Z', 'to': '2026-12-02T21:00:00Z'})
        # Default still means created_at, never an implicit alias.
        _, meta = collect('order list', opts, {})
        self.assertEqual(meta['window']['date_field'], 'created_at')
        self.call.reset_mock()
        for row in ({'scheme': 'fbo', 'date_field': 'in_process_at'},
                    {'date_field': 'delivered_at'}):
            _, meta = collect('order list', opts, row)
            self.assertEqual(meta['status'], 'blocked')
        self.call.assert_not_called()


if __name__ == '__main__':
    unittest.main()
