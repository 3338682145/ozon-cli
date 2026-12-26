"""Synthetic return/posting correlation; no transport or credentials."""
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch
from .seller_orders_v2 import collect, _posting


class LineIdentityTests(unittest.TestCase):
    def setUp(self):
        self.call = Mock()
        self.error = type('AdapterError', (Exception,), {})
        module = types.ModuleType('readonly_mcp')
        module.seller_read, module.AdapterError = self.call, self.error
        patcher = patch.dict(sys.modules, {'readonly_mcp': module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.opts = {'live': 'seller', 'store': 'demo', 'include': 'posting-lines'}

    def ret(self, rid=1, posting='P1', scheme='Fbs'):
        return {'id': rid, 'posting_number': posting, 'schema': scheme,
                'product': {'sku': '001', 'offer_id': 'O1', 'quantity': 1},
                'exemplars': [{'id': 'NOT_A_LINE'}], 'type': 'ClientReturn',
                'customer': 'PRIVATE_BUYER'}

    def post(self, posting='P1'):
        return {'posting_number': posting, 'products': [
            {'sku': '001', 'offer_id': 'O1', 'quantity': 2}],
            'customer': 'PRIVATE_BUYER'}

    def run_read(self, returns, posting=None, opts=None, verb='list'):
        self.call.reset_mock(side_effect=True)
        self.call.side_effect = [{'returns': returns, 'has_next': False},
                                 {'result': self.post() if posting is None else posting}]
        return collect('return ' + verb, self.opts if opts is None else opts, {})

    def test_consistent_algorithm_quantity_and_no_receipt_inference(self):
        for scheme in ('Fbo', 'Fbs'):
            for verb in ('list', 'reconcile'):
                data, meta = self.run_read([self.ret(scheme=scheme)], verb=verb)
                record = data['returns']['records'][0]
                order = _posting(self.post(), 'demo', scheme.lower(), [])
                self.assertEqual(record['line_id'], order['items'][0]['line_id'])
                self.assertTrue(record['line_identity_derived'])
                self.assertEqual(record['quantity'], 1)
                self.assertEqual(meta['line_identity_counts'], {'matched': 1, 'unresolved': 0})
                self.assertEqual(meta['status'], 'partial')
                self.assertNotIn('received_quantity', record)
                self.assertNotIn('NOT_A_LINE', json.dumps(data))
                self.assertNotIn('PRIVATE_', json.dumps((data, meta)))
                self.assertEqual(self.call.call_count, 2)
                op = 'PostingAPI_GetFboPosting' if scheme == 'Fbo' else 'PostingAPI_GetFbsPostingV3'
                self.assertEqual(self.call.call_args.args, ('demo', op, {'posting_number': 'P1'}))

    def test_explicit_opt_in_native_priority(self):
        raw = self.ret()
        data, meta = self.run_read([raw], opts={'live': 'seller', 'store': 'demo'})
        self.assertEqual(self.call.call_count, 1)
        self.assertNotIn('line_id', data['returns']['records'][0])
        raw['product']['line_id'] = 'native-1'
        data, _ = self.run_read([raw])
        self.assertEqual(self.call.call_count, 1)
        self.assertEqual(data['returns']['records'][0]['line_id'], 'native-1')
        self.assertFalse(data['returns']['records'][0]['line_identity_derived'])

    def test_conflicts_and_cleaned_evidence_stay_unresolved(self):
        bad = [self.post('OTHER'), {'posting_number': 'P1'},
               {**self.post(), 'products': self.post()['products'] * 2},
               {**self.post(), 'products': [{'sku': '001', 'offer_id': 'OTHER', 'quantity': 2}]},
               {**self.post(), 'products': [{'sku': '001', 'quantity': 2}]},
               {**self.post(), 'products': [{'sku': '001', 'offer_id': 'O1', 'quantity': 0}]}]
        for response in bad:
            with self.subTest(response=response):
                data, meta = self.run_read([self.ret()], response)
                self.assertNotIn('line_id', data['returns']['records'][0])
                self.assertEqual(meta['line_identity_counts']['unresolved'], 1)
                self.assertEqual(meta['status'], 'partial')
        raw = self.ret()
        raw['product']['quantity'] = 3
        data, _ = self.run_read([raw])
        self.assertNotIn('line_id', data['returns']['records'][0])
        self.assertEqual(data['returns']['records'][0]['quantity'], 3)

    def test_filter_before_lookup_and_deduplicated_query(self):
        data, meta = self.run_read([self.ret(), self.ret(2), self.ret(3, 'P2')],
                                  opts={**self.opts, 'posting': 'P1'})
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(len(data['returns']['records']), 2)
        self.assertEqual(meta['posting_line_queries'], 1)

    def test_twenty_get_cap(self):
        rows = [self.ret(i + 1, 'P' + str(i)) for i in range(25)]
        def reply(store, op, params):
            if op == 'returnsList':
                return {'returns': rows, 'has_next': False}
            return {'result': self.post(params['posting_number'])}
        self.call.side_effect = reply
        data, meta = collect('return list', self.opts, {})
        self.assertEqual(self.call.call_count, 21)
        self.assertEqual(meta['line_identity_counts'], {'matched': 20, 'unresolved': 5})
        self.assertIn('posting_line_lookup_limit', meta['missing_reasons'])
        self.assertEqual(len(data['returns']['records']), 25)

    def test_failure_cached_without_retry(self):
        self.call.side_effect = [{'returns': [self.ret(), self.ret(2)], 'has_next': False},
                                 self.error('PRIVATE_SECRET')]
        data, meta = collect('return reconcile', self.opts, {})
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(meta['line_identity_counts']['unresolved'], 2)
        self.assertNotIn('PRIVATE_', json.dumps((data, meta)))

    def test_order_split_and_native_priority(self):
        raw = self.post()
        raw['products'] *= 2
        record = _posting(raw, 'demo', 'fbs', [])
        self.assertTrue(all('line_id' not in x for x in record['items']))
        raw['products'] = [{**self.post()['products'][0], 'line_id': 'N1'}]
        record = _posting(raw, 'demo', 'fbs', [])
        self.assertEqual(record['items'][0]['line_id'], 'N1')
        self.assertFalse(record['items'][0]['line_identity_derived'])

    def test_unknown_channel_and_include_reject(self):
        raw = self.ret(scheme='UNKNOWN')
        data, meta = self.run_read([raw])
        self.assertEqual(self.call.call_count, 1)
        self.assertEqual(meta['line_identity_counts']['unresolved'], 1)
        for include in (True, '', 'other', ['posting-lines', 'other']):
            with self.assertRaises(ValueError):
                collect('return list', {**self.opts, 'include': include}, {})


if __name__ == '__main__':
    unittest.main()
