"""Offline supply export regressions adapted from the supplied FBO tests.

No CLI integration or raw-byte gateway tests: those have separate owners.
"""
import copy
import io
import json
import unittest
from unittest.mock import patch

from supply import (AdapterError, COMMANDS, STATES, _Unavailable, _supply_ids,
                    collect, composition, run, verified_body)


def order(oid=1, children=None):
    return {'order_id': oid, 'order_number': str(oid), 'state': 'IN_TRANSIT',
            'created_date': '2025-01-01T00:00:00Z',
            'state_updated_date': '2025-01-02T00:00:00Z',
            'supplies': children if children is not None else [
                {'supply_id': oid, 'bundle_id': 'b' + str(oid)}],
            'address': 'PRIVATE'}


def page(items=None, total=1, more=False, cursor=''):
    return {'items': items if items is not None else [
                {'sku': 7, 'offer_id': 'offer', 'quantity': 3, 'address': 'PRIVATE'}],
            'total_count': total, 'has_next': more, 'last_id': cursor}


class SupplyExportTests(unittest.TestCase):
    def run_collect(self, obj=None, pages=None, **kwargs):
        self.calls = []
        queues = copy.deepcopy(pages if pages is not None else {'b1': [page()]})
        def fetch(op, params):
            self.calls.append((op, copy.deepcopy(params)))
            if op == 'SupplyOrderList':
                return {'order_ids': [1], 'last_id': ''}
            if op == 'SupplyOrderGet':
                return {'orders': [copy.deepcopy(obj if obj is not None else order())]}
            self.assertEqual(op, 'SupplyOrderBundle')
            value = queues[params['bundle_ids'][0]].pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        return collect('demo', fetch, **kwargs)

    def assert_blocked(self, result, meta):
        self.assertEqual(result['rows'], [])
        self.assertNotEqual(meta['status'], 'ok')
        self.assertFalse(meta['coverage']['complete'])
        self.assertTrue(meta['gaps'])

    def test_single_projection_and_all_eleven_states(self):
        envelope, manifest = self.run_collect()
        self.assertEqual(manifest['status'], 'ok')
        self.assertEqual(envelope['rows'][0]['items'], [
            {'sku': '7', 'offer_id': 'offer', 'quantity': 3}])
        self.assertNotIn('PRIVATE', json.dumps((envelope, manifest)))
        self.assertRegex(envelope['capturedAt'], r'\.\d{3}Z$')
        self.assertEqual(envelope['schemaVersion'], 'fbo-supply.v1')
        self.assertEqual(envelope['scope'], 'recent')
        expected = ('DATA_FILLING', 'READY_TO_SUPPLY', 'ACCEPTED_AT_SUPPLY_WAREHOUSE',
                    'IN_TRANSIT', 'ACCEPTANCE_AT_STORAGE_WAREHOUSE',
                    'REPORTS_CONFIRMATION_AWAITING', 'REPORT_REJECTED', 'COMPLETED',
                    'REJECTED_AT_SUPPLY_WAREHOUSE', 'CANCELLED', 'OVERDUE')
        self.assertEqual(STATES, expected)
        self.assertEqual(self.calls[0][1], {
            'filter': {'states': list(expected)}, 'sort_by': 'ORDER_STATE_UPDATED_AT',
            'sort_dir': 'DESC', 'limit': 100})
        self.assertEqual(manifest['coverage']['states'], list(expected))
        for state in expected:
            with self.subTest(state=state):
                result, meta = self.run_collect(dict(order(), state=state), statuses=[state])
                self.assertEqual(meta['status'], 'ok')
                self.assertEqual(result['rows'][0]['state'], state)
                self.assertEqual(self.calls[0][1]['filter']['states'], [state])

    def test_id_scope_skips_discovery(self):
        result, meta = self.run_collect(supply_id='1')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(result['scope'], 'id')
        self.assertEqual(meta['coverage']['states'], [])
        self.assertEqual(self.calls[0], ('SupplyOrderGet', {'order_ids': [1]}))
        self.assertNotIn('SupplyOrderList', [op for op, _ in self.calls])

    def test_multi_bundle_additive(self):
        obj = order(children=[{'supply_id': 2, 'bundle_id': 'A'},
                              {'supply_id': 3, 'bundle_id': 'B'}])
        result, meta = self.run_collect(obj, {'A': [page()], 'B': [page()]})
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(result['rows'][0]['items'][0]['quantity'], 6)
        self.assertEqual(len(meta['orders'][0]['children']), 2)

    def test_pages_replay_and_mixed_sku(self):
        a = page(more=True, cursor='next', total=2)
        b = page(items=a['items'] + [{'sku': 8, 'offer_id': 'other', 'quantity': 1}],
                 total=2, cursor='terminal-line')
        result, meta = self.run_collect(pages={'b1': [a, b]})
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(len(result['rows'][0]['items']), 2)
        self.assertEqual(result['rows'][0]['items'][0]['quantity'], 3)
        requests = [params for op, params in self.calls if op == 'SupplyOrderBundle']
        self.assertEqual(requests, [{'bundle_ids': ['b1'], 'limit': 100},
                                    {'bundle_ids': ['b1'], 'limit': 100, 'last_id': 'next'}])
        self.assertEqual(meta['orders'][0]['children'][0]['pages'], 2)

    def test_terminal_bundle_cursor_is_not_a_next_page(self):
        result, meta = self.run_collect(pages={'b1': [page(cursor='live-terminal')]})
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(len(result['rows']), 1)
        self.assertEqual(len(self.calls), 3)

    def test_incomplete_or_invalid_bundle_never_exports(self):
        bad_cases = [
            [page([], total=0)],
            [page(more=True, cursor='x'), page(more=True, cursor='x')],
            [page(total=2)],
            [page(more=True, cursor='x', total=2), page(total=1)],
            [page(more=True)],
            [page([], more=True, cursor='x')],
            [page(more=1)],
            [page(cursor=None)],
            [page(cursor='bad\n')],
            [dict(page(), total_count=True)],
            [dict(page(), total_count=-1)],
            [dict(page(), items={})],
            [dict(page(), error='PRIVATE')],
            [page(items=[{'sku': 7, 'quantity': 3}])],
            [page(items=[{'sku': True, 'offer_id': 'x', 'quantity': 3}])],
            [page(items=[{'sku': 7, 'offer_id': 'x', 'quantity': 0}])],
            [page(items=[{'sku': 7, 'offer_id': 'x', 'quantity': True}])],
            [page(items=[{'sku': 7, 'offer_id': 'x', 'quantity': 2**63}])],
            [page(items=[{'sku': 7, 'offer_id': 'x', 'quantity': 1},
                         {'sku': 7, 'offer_id': 'x', 'quantity': 2}])],
            [AdapterError('secret')],
        ]
        for pages in bad_cases:
            with self.subTest(pages=pages):
                result, meta = self.run_collect(pages={'b1': pages})
                self.assert_blocked(result, meta)
                self.assertNotIn('secret', json.dumps(meta))
                self.assertNotIn('PRIVATE', json.dumps(meta))

    def test_missing_wrong_store_state_and_dates(self):
        for obj in (dict(order(), store='wrong'), order(children=[]),
                    dict(order(), state_updated_date=None),
                    dict(order(), state='UNKNOWN'),
                    dict(order(), state='COMPLETED'),
                    dict(order(), created_date='2025-02-01T00:00:00Z'),
                    dict(order(), state_updated_date='2999-01-01T00:00:00Z'),
                    dict(order(), created_date='2025-01-01T00:00:00+00:00')):
            with self.subTest(obj=obj):
                result, meta = self.run_collect(obj, statuses=['IN_TRANSIT'])
                self.assert_blocked(result, meta)

    def test_failed_child_does_not_skip_later_children(self):
        obj = order(children=[{'supply_id': 2, 'bundle_id': 'A'},
                              {'supply_id': 3, 'bundle_id': 'B'}])
        for failed in ('A', 'B'):
            pages = {'A': [page()], 'B': [page()]}
            pages[failed] = [AdapterError('seller_http_403')]
            with self.subTest(failed=failed):
                result, meta = self.run_collect(obj, pages)
                self.assert_blocked(result, meta)
                self.assertEqual(meta['gaps'][0]['reason'], 'seller_permission_denied')
                children = meta['orders'][0]['children']
                self.assertEqual(len(children), 2)
                self.assertEqual([x['complete'] for x in children],
                                 [failed != 'A', failed != 'B'])

    def test_cross_bundle_offer_conflict_and_sum_overflow(self):
        obj = order(children=[{'supply_id': 2, 'bundle_id': 'A'},
                              {'supply_id': 3, 'bundle_id': 'B'}])
        for line, reason in (({'sku': 7, 'offer_id': 'different', 'quantity': 1},
                              'cross_bundle_offer_conflict'),
                             ({'sku': 7, 'offer_id': 'offer', 'quantity': 2**63 - 1},
                              'invalid_bundle_quantity')):
            result, meta = self.run_collect(obj, {'A': [page()], 'B': [page([line])]})
            self.assert_blocked(result, meta)
            self.assertEqual(meta['gaps'][0]['reason'], reason)

    def test_bundle_page_bound(self):
        result, meta = self.run_collect(pages={'b1': [page(more=True, cursor='next')]},
                                        max_pages=1)
        self.assert_blocked(result, meta)
        self.assertEqual(meta['gaps'][0]['reason'], 'bundle_max_pages_reached')

    def test_duplicate_children_or_bundles_rejected_before_fetch(self):
        for children in ([{'supply_id': 2, 'bundle_id': 'A'},
                          {'supply_id': 2, 'bundle_id': 'B'}],
                         [{'supply_id': 2, 'bundle_id': 'A'},
                          {'supply_id': 3, 'bundle_id': 'A'}]):
            result, meta = self.run_collect(order(children=children))
            self.assert_blocked(result, meta)
            self.assertNotIn('SupplyOrderBundle', [op for op, _ in self.calls])


class SupplyDiscoveryAndMembershipTests(unittest.TestCase):
    def test_discovery_chunks_and_terminal_bundle_cursor(self):
        calls, chunks = [], []
        def fetch(op, params):
            calls.append((op, copy.deepcopy(params)))
            if op == 'SupplyOrderList':
                if 'last_id' not in params:
                    return {'order_ids': list(range(1, 41)), 'last_id': 'next', 'has_next': True}
                return {'order_ids': list(range(41, 56)), 'last_id': '', 'has_next': False}
            if op == 'SupplyOrderGet':
                chunks.append(len(params['order_ids']))
                return {'orders': [order(x) for x in reversed(params['order_ids'])]}
            return page(cursor='live-terminal')
        envelope, meta = collect('shop', fetch)
        self.assertEqual(chunks, [50, 5])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual([x['order_id'] for x in envelope['rows']],
                         [str(x) for x in range(1, 56)])
        self.assertEqual(meta['coverage']['list_pages'], 2)
        self.assertEqual(meta['coverage']['discovered'], 55)
        self.assertEqual(meta['coverage']['verified'], 55)
        self.assertEqual(calls[1][1]['last_id'], 'next')

    def test_cursor_fail_closed(self):
        cases = ([{'order_ids': [1]}],
                 [{'order_ids': [1], 'last_id': '', 'has_next': True}],
                 [{'order_ids': [1], 'last_id': 'x', 'has_next': False}],
                 [{'order_ids': [1], 'last_id': '', 'has_next': 0}],
                 [{'order_ids': [1], 'last_id': 'x'}, {'order_ids': [2], 'last_id': 'x'}],
                 [{'order_ids': [], 'last_id': 'x'}],
                 [{'order_ids': [True], 'last_id': ''}],
                 [{'order_ids': list(range(1, 102)), 'last_id': ''}],
                 [{'order_ids': [1], 'last_id': 'x' * 257}],
                 [{'order_ids': [1], 'last_id': 'bad\n'}])
        for responses in cases:
            with self.subTest(responses=responses):
                iterator, reasons = iter(responses), []
                _, complete = _supply_ids(lambda *a: next(iterator), {}, 100, 3, '', {}, reasons.append)
                self.assertFalse(complete)
                self.assertTrue(reasons)

    def test_discovery_deduplicates_and_resumption_is_not_full_dataset(self):
        responses = iter([{'order_ids': [1, '1', 2], 'last_id': 'x'},
                          {'order_ids': [2, 3], 'last_id': ''}])
        reasons, meta = [], {}
        ids, complete = _supply_ids(lambda *a: next(responses), {}, 100, 3, '', meta, reasons.append)
        self.assertEqual(ids, ['1', '2', '3'])
        self.assertTrue(complete)
        self.assertEqual(reasons, [])
        self.assertIsNone(meta['next_cursor'])
        reasons = []
        _, complete = _supply_ids(lambda *a: {'order_ids': [2], 'last_id': ''},
                                 {}, 100, 3, 'resumed', {}, reasons.append)
        self.assertFalse(complete)
        self.assertEqual(reasons, ['resumed_page_not_full_dataset'])

    def test_selected_bundle_only_and_unknown_membership(self):
        parent = order(children=[{'supply_id': 1, 'bundle_id': 'b1'},
                                 {'supply_id': 2, 'bundle_id': 'b2'}])
        calls, proof = [], []
        def fetch(op, params):
            calls.append(params['bundle_ids'])
            return page(cursor='live-terminal')
        self.assertTrue(composition(parent, fetch, 2, proof, store='shop', bundle_id='b2'))
        self.assertEqual(calls, [['b2']])
        self.assertEqual([p['bundle_id'] for p in proof], ['b2'])
        with self.assertRaises(_Unavailable):
            composition(parent, fetch, 2, [], store='shop', bundle_id='unknown')
        self.assertEqual(calls, [['b2']])

    def test_membership_boundaries(self):
        expected = dict(store='shop', order_id='1', supply_id='1', bundle_id='b1')
        for key, wrong in (('store', 'wrong'), ('order_id', 99),
                           ('supply_id', 99), ('bundle_id', 'wrong')):
            for wrapped in (False, True):
                payload = {key: wrong}
                if wrapped:
                    payload = {'result': payload}
                with self.subTest(key=key, wrapped=wrapped), self.assertRaises(_Unavailable):
                    verified_body(payload, **expected)
            for where in ('child', 'line', 'root', 'result'):
                parent, payload = order(), page()
                if where == 'child':
                    if key in ('supply_id', 'bundle_id'):
                        continue  # These fields define child identity, not parent membership.
                    parent['supplies'][0][key] = wrong
                elif where == 'line':
                    payload['items'][0][key] = wrong
                elif where == 'root':
                    payload = dict(result=payload, **{key: wrong})
                else:
                    payload[key] = wrong
                with self.subTest(key=key, where=where), self.assertRaises(_Unavailable):
                    composition(parent, lambda *a: payload, 2, [], store='shop')
        self.assertEqual(verified_body({'order_id': 1, 'result': {'order_id': '1'}},
                                       order_id='1'), {'order_id': '1'})

    def test_order_get_membership_and_shared_child_fail_closed(self):
        for orders in ([order(2)], [order(), order()], [],
                       [order(), order(2, children=[{'supply_id': 1, 'bundle_id': 'b1'}])]):
            with self.subTest(orders=orders):
                def fetch(op, params):
                    if op == 'SupplyOrderList':
                        return {'order_ids': [1, 2], 'last_id': ''}
                    if op == 'SupplyOrderGet':
                        return {'orders': copy.deepcopy(orders)}
                    return page()
                result, meta = collect('shop', fetch)
                self.assertEqual(result['rows'], [])
                self.assertFalse(meta['coverage']['complete'])

    def test_list_bound_suppresses_even_verified_orders(self):
        def fetch(op, params):
            if op == 'SupplyOrderList':
                return {'order_ids': [1], 'last_id': 'more'}
            if op == 'SupplyOrderGet':
                return {'orders': [order()]}
            return page()
        result, meta = collect('shop', fetch, max_pages=1)
        self.assertEqual(result['rows'], [])
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['coverage']['verified'], 1)
        self.assertEqual(meta['gaps'][0]['reason'], 'max_pages_reached')

    def test_empty_discovery_is_complete_but_transport_error_is_sanitized(self):
        result, meta = collect('shop', lambda *a: {'order_ids': [], 'last_id': ''})
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(result['rows'], [])
        def fail(*args):
            raise RuntimeError('PRIVATE credential-like diagnostic')
        result, meta = collect('shop', fail)
        self.assertEqual(result['rows'], [])
        self.assertEqual(meta['status'], 'blocked')
        self.assertNotIn('PRIVATE', json.dumps(meta))


class SupplyModuleTests(unittest.TestCase):
    def test_only_export_is_registered(self):
        self.assertEqual(set(COMMANDS), {'supply export'})

    def test_module_streams_use_only_dedicated_fake_gateway(self):
        for unavailable in (False, True):
            out, err = io.StringIO(), io.StringIO()
            def fetch(op, params):
                if unavailable:
                    raise RuntimeError('PRIVATE')
                if op == 'SupplyOrderGet':
                    return {'orders': [order()]}
                self.assertEqual(op, 'SupplyOrderBundle')
                return page()
            with self.subTest(unavailable=unavailable), patch('supply.Gateway') as gateway:
                gateway.return_value.__enter__.return_value.supply.side_effect = fetch
                code = run('supply export', ['--store', 'demo', '--live', 'seller',
                           '--supply-id', '1'], io.StringIO(), out, err,
                           {'OZON_CLI_STORE': 'demo'})
                gateway.assert_called_once_with('demo')
                self.assertEqual(code, 3 if unavailable else 0)
                self.assertEqual(json.loads(err.getvalue())['status'],
                                 'blocked' if unavailable else 'ok')
                self.assertNotIn('PRIVATE', err.getvalue())
                if unavailable:
                    self.assertEqual(out.getvalue(), '')
                else:
                    self.assertEqual(json.loads(out.getvalue())['schemaVersion'], 'fbo-supply.v1')


if __name__ == '__main__':
    unittest.main()
