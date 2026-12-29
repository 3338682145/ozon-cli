"""Synthetic FBO supply contracts; no live transport or operating data."""
import io
import json
import unittest
from unittest.mock import patch

from core.cli import main
from readonly_mcp import AdapterError
import trade_reads as reads
from trade_reads.supply import STATES


def order(ident=12, children=None, state='IN_TRANSIT', **extra):
    return {'order_id': ident, 'state': state, 'order_number': 'synthetic',
            'supplies': children if children is not None else [child(101, 'b1')], **extra}


def child(ident, bundle, state='IN_TRANSIT'):
    return {'supply_id': ident, 'bundle_id': bundle, 'state': state}


def line(sku=1, quantity=3, offer='synthetic', **extra):
    return {'sku': sku, 'quantity': quantity, 'offer_id': offer, **extra}


def page(items=None, more=False, cursor='', total=None):
    items = items if items is not None else [line()]
    return {'items': items, 'has_next': more, 'last_id': cursor,
            'total_count': len(items) if total is None else total}


class SupplyTests(unittest.TestCase):
    def collect(self, responses, command='supply items', **extra):
        args = {'store': 'demo', 'live': 'seller'}
        if command != 'supply list':
            args['supply_id'] = '12'
        args.update(extra)
        with patch.object(reads, 'seller_read', side_effect=responses) as mock:
            data, meta = reads.collect(command, args, {})
        return data, meta, mock

    def record(self, data):
        return data['supplies'][0]

    def test_quantity_not_quant_and_projection(self):
        data, meta, mock = self.collect([{'orders': [order(buyer={'phone': 'PRIVATE'},
            timeslot={'timeslot': {'from': '2026-12-01T09:00:00Z', 'to': '2026-12-01T10:00:00Z', 'phone': 'PRIVATE'}},
            dropoff_warehouse={'address': 'PRIVATE'})]}, page([line(quant=50, name='PRIVATE')])])
        record = self.record(data)
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(record['quantity_total'], 3)
        self.assertEqual(record['items'][0]['sku'], '1')
        self.assertEqual(record['items'][0]['sources'], [{'supply_id': '101', 'bundle_id': 'b1', 'quantity': 3}])
        self.assertIsNone(record['confirmed_eta'])
        self.assertIn('planned_timeslot', record)
        self.assertNotIn('PRIVATE', json.dumps(data))
        self.assertEqual(mock.call_args.args[2], {'bundle_ids': ['b1'], 'limit': 100})

    def test_multiple_bundles_pages_overlap_and_same_sku_addition(self):
        data, meta, mock = self.collect([
            {'orders': [order(children=[child(101, 'b1'), child(102, 'b2', 'READY_TO_SUPPLY')])]},
            page([line()], True, 'next', 2),
            page([line(), line(2, 5, 'other')], total=2),
            page([line(quantity=4)])], max_pages='2')
        record = self.record(data)
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(record['quantity_total'], 12)
        self.assertEqual([x['quantity'] for x in record['items']], [7, 5])
        self.assertEqual(len(record['items'][0]['sources']), 2)
        self.assertEqual([c.args[2] for c in mock.call_args_list[1:]], [
            {'bundle_ids': ['b1'], 'limit': 100},
            {'bundle_ids': ['b1'], 'limit': 100, 'last_id': 'next'},
            {'bundle_ids': ['b2'], 'limit': 100}])
        self.assertFalse(record['bundle_reads'][1]['in_transit'])
        self.assertTrue(record['in_transit'])

    def test_verified_empty_bundle_is_zero_unknown_is_not(self):
        data, meta, _ = self.collect([{'orders': [order()]}, page([])])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(self.record(data)['quantity_total'], 0)
        for response in ({}, AdapterError('PRIVATE'), page([{'sku': 1, 'offer_id': 'a'}])):
            data, meta, _ = self.collect([{'orders': [order()]}, response])
            self.assertEqual(meta['status'], 'partial')
            self.assertIsNone(self.record(data)['quantity_total'])
            self.assertIsNone(self.record(data)['known_quantity_subtotal'])
            self.assertNotIn('PRIVATE', json.dumps((data, meta)))

    def test_partial_failure_retains_known_subtotal_and_bundle_gaps(self):
        data, meta, _ = self.collect([{'orders': [order(children=[child(101, 'b1'), child(102, 'b2')])]},
                                    page(), AdapterError('PRIVATE')])
        record = self.record(data)
        self.assertEqual(meta['status'], 'partial')
        self.assertFalse(data['completeness']['demo']['supplies'])
        self.assertEqual(record['known_quantity_subtotal'], 3)
        self.assertIsNone(record['quantity_total'])
        self.assertEqual(record['bundle_reads'][1]['bundle_id'], 'b2')
        self.assertFalse(record['bundle_reads'][1]['complete'])

    def test_cursor_total_and_page_failures_do_not_complete(self):
        first = page([line()], True, 'next', 2)
        cases = [([first], {}, 'bundle_max_pages_reached'),
                 ([first, first], {'max_pages': '2'}, 'bundle_empty_or_repeated_page_or_cursor'),
                 ([first, AdapterError('PRIVATE')], {'max_pages': '2'}, 'seller_read_unavailable_or_denied'),
                 ([page(total=2)], {}, 'bundle_total_mismatch'),
                 ([page(more='true')], {}, 'bundle_has_next_missing_or_invalid'),
                 ([page(more=True)], {}, 'bundle_next_cursor_missing_or_invalid'),
                 ([first, page([line(2)], total=3)], {'max_pages': '2'}, 'bundle_total_missing_invalid_or_changed')]
        for responses, args, reason in cases:
            with self.subTest(reason=reason):
                data, meta, _ = self.collect([{'orders': [order()]}, *responses], **args)
                self.assertEqual(meta['status'], 'partial')
                self.assertIn(reason, meta['missing_reasons'])
                self.assertIsNone(self.record(data)['quantity_total'])

    def test_missing_and_invalid_quantity_never_filled_or_multiplied(self):
        for quantity in (None, 0, -1, True, '3', 1.5):
            data, meta, _ = self.collect([{'orders': [order()]}, page([line(quantity=quantity, quant=100)])])
            self.assertEqual(meta['status'], 'partial')
            self.assertEqual(self.record(data)['items'], [])
            self.assertIsNone(self.record(data)['quantity_total'])

    def test_conflicting_sku_is_quarantined_not_arbitrarily_summed(self):
        for pages in ([page([line(), line(quantity=9)])],
                      [page([line()]), page([line(offer='conflict')])]):
            children = [child(101, 'b1')] if len(pages) == 1 else [child(101, 'b1'), child(102, 'b2')]
            data, meta, _ = self.collect([{'orders': [order(children=children)]}, *pages])
            self.assertEqual(meta['status'], 'partial')
            self.assertEqual(self.record(data)['items'], [])
            self.assertIsNone(self.record(data)['quantity_total'])

    def test_membership_and_missing_children_zero_bundle_calls(self):
        for children in ([], None, [{'supply_id': 101}],
                         [child(101, 'b1'), child(101, 'b2')],
                         [child(101, 'b1'), child(102, 'b1')]):
            source = order()
            source['supplies'] = children
            data, meta, mock = self.collect([{'orders': [source]}])
            self.assertEqual(meta['status'], 'partial')
            self.assertIsNone(self.record(data)['quantity_total'])
            self.assertEqual(mock.call_count, 1)
        data, meta, mock = self.collect([{'orders': [order()]}], bundle_id='wrong')
        self.assertIn('bundle_membership_not_verified', meta['missing_reasons'])
        self.assertEqual(mock.call_count, 1)

    def test_numeric_child_aliases_fail_closed_before_bundle_reads(self):
        for identities in ((101, '0101'), ('101', '0101'), ('0101', 101)):
            for extra in ({}, {'bundle_id': 'b2'}):
                with self.subTest(identities=identities, extra=extra):
                    data, meta, mock = self.collect([{'orders': [order(children=[
                        child(identities[0], 'b1'), child(identities[1], 'b2')])]}, page(), page()], **extra)
                    record = self.record(data)
                    self.assertEqual(meta['status'], 'partial')
                    self.assertIn('supply_bundle_membership_ambiguous', meta['missing_reasons'])
                    self.assertFalse(data['completeness']['demo']['supplies'])
                    self.assertFalse(record['items_complete'])
                    self.assertIsNone(record['quantity_total'])
                    self.assertIsNone(record['known_quantity_subtotal'])
                    self.assertEqual(record['items'], [])
                    self.assertEqual(record['bundle_reads'], [])
                    self.assertEqual(mock.call_count, 1)  # Parent Get only.

    def test_selected_bundle_scope_and_parent_order_id(self):
        data, meta, mock = self.collect([{'orders': [order(children=[child(101, 'b1'), child(102, 'b2')])]}, page()], bundle_id='b2')
        record = self.record(data)
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(record['order_id'], '12')
        self.assertEqual(record['supply_id'], '12')  # legacy CLI name is parent ID
        self.assertEqual(record['items_scope'], 'bundle')
        self.assertEqual(record['items'][0]['sources'][0]['supply_id'], '102')
        self.assertEqual(mock.call_args.args[2]['bundle_ids'], ['b2'])

    def test_wrong_order_store_and_ambiguous_response_block(self):
        for orders in ([order(99)], [order(), order()], [order(store='other')]):
            _, meta, mock = self.collect([{'orders': orders}])
            self.assertEqual(meta['status'], 'blocked')
            self.assertEqual(mock.call_count, 1)

    def test_order_states_and_unknown_never_count_as_transit(self):
        for state in (*STATES, None, 'FUTURE_STATE'):
            data, meta, _ = self.collect([{'orders': [order(state=state)]}], command='supply show')
            self.assertIs(self.record(data)['in_transit'], True if state == 'IN_TRANSIT' else (False if state in STATES else None))
            if state not in STATES:
                self.assertEqual(meta['status'], 'partial')

    def test_order_list_pagination_hydration_and_status_filter(self):
        data, meta, mock = self.collect([
            {'order_ids': [12], 'last_id': 'next'}, {'order_ids': [12, 13], 'last_id': ''},
            {'orders': [order(13), order(12)]}], command='supply list', max_pages='2', status='IN_TRANSIT')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual([x['order_id'] for x in data['supplies']], ['12', '13'])
        self.assertEqual(mock.call_args_list[0].args[2]['filter'], {'states': ['IN_TRANSIT']})
        self.assertEqual(mock.call_args_list[1].args[2]['last_id'], 'next')
        self.assertEqual(mock.call_args.args[2], {'order_ids': [12, 13]})

    def test_missing_order_and_changed_state_not_silently_omitted(self):
        data, meta, _ = self.collect([{'order_ids': [12, 13], 'last_id': ''},
            {'orders': [order(state='READY_TO_SUPPLY')]}], command='supply list', status='IN_TRANSIT')
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(len(data['supplies']), 2)
        self.assertFalse(data['supplies'][0]['in_transit'])
        self.assertFalse(data['supplies'][1]['details_complete'])
        self.assertIsNone(data['supplies'][1]['quantity_total'])

    def test_numeric_order_aliases_deduplicate_before_get(self):
        data, meta, mock = self.collect([{'order_ids': ['012', 12, '12'], 'last_id': ''},
            {'orders': [order()]}], command='supply list')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(len(data['supplies']), 1)
        self.assertEqual(mock.call_args.args[2], {'order_ids': [12]})

    def test_get_batches_at_most_fifty(self):
        data, meta, mock = self.collect([{'order_ids': list(range(1, 52)), 'last_id': ''},
            {'orders': [order(x) for x in range(1, 51)]}, {'orders': [order(51)]}], command='supply list')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(len(data['supplies']), 51)
        self.assertEqual([len(c.args[2]['order_ids']) for c in mock.call_args_list[1:]], [50, 1])

    def test_list_missing_cursor_repeat_and_truncation(self):
        for responses, args in (([{'order_ids': [12]}], {}),
                ([{'order_ids': [12], 'last_id': 'next'}], {}),
                ([{'order_ids': [12], 'last_id': 'next'}] * 2, {'max_pages': '2'})):
            data, meta, _ = self.collect([*responses, {'orders': [order()]}], command='supply list', **args)
            self.assertEqual(meta['status'], 'partial')
            self.assertFalse(data['completeness']['demo']['supplies'])

    def test_empty_order_list_complete_and_denied_not_empty(self):
        data, meta, mock = self.collect([{'order_ids': [], 'last_id': ''}], command='supply list')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['supplies'], [])
        self.assertEqual(mock.call_count, 1)
        _, meta, _ = self.collect([AdapterError('PRIVATE')], command='supply list')
        self.assertEqual(meta['status'], 'blocked')

    def test_invalid_options_zero_calls(self):
        cases = [({'filter': '{}'}, 'supply list'), ({'sort_by': 'CREATED_AT'}, 'supply list'),
                 ({'status': 'open'}, 'supply list'), ({'with_items': 'true'}, 'supply list'),
                 ({'cursor': 'opaque'}, 'supply items'), ({'with_items': True}, 'supply show')]
        for args, command in cases:
            with self.subTest(args=args), patch.object(reads, 'seller_read') as mock:
                with self.assertRaises(ValueError):
                    reads.collect(command, {'live': 'seller', 'store': 'demo', 'supply_id': '12' if command != 'supply list' else None, **args}, {})
                mock.assert_not_called()

    def test_safety_gate_end_to_end_preserves_summaries_without_bundle_execution(self):
        import readonly_mcp as m
        for mode in ('write', 'missing', 'unknown', 'describe_failure'):
            calls = []

            class Transport:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def tool(self, name, args):
                    calls.append((name, args))
                    op = args['operation_id']
                    if name == 'ozon_describe_method':
                        if op == 'SupplyOrderBundle' and mode == 'describe_failure':
                            raise RuntimeError('PRIVATE')
                        desc = {'operation_id': op, 'api': 'seller', 'method': 'POST',
                                'path': '/v3/supply-order/get' if op == 'SupplyOrderGet' else '/v1/supply-order/bundle',
                                'safety': 'read' if op == 'SupplyOrderGet' else mode}
                        if mode == 'missing' and op == 'SupplyOrderBundle':
                            desc.pop('safety')
                        return desc
                    if op == 'SupplyOrderGet':
                        return {'ok': True, 'response': {'orders': [order()]}}
                    raise AssertionError('Unsafe bundle execution')

            with self.subTest(mode=mode), patch.object(m, '_TRANSPORT_FACTORY', Transport), patch.object(m, '_identity'):
                data, meta = reads.collect('supply items', {'store': 'demo', 'live': 'seller', 'supply_id': '12'}, {})
            self.assertEqual(meta['status'], 'partial')
            self.assertIsNone(self.record(data)['quantity_total'])
            self.assertIsNone(self.record(data)['known_quantity_subtotal'])
            self.assertEqual([a['operation_id'] for name, a in calls if name == 'ozon_call_method'], ['SupplyOrderGet'])
            self.assertNotIn('PRIVATE', json.dumps((data, meta)))
            self.assertTrue(all('confirm_write' not in a for _, a in calls))

    def test_list_with_items_has_per_order_missing_details_and_subtotals(self):
        data, meta, _ = self.collect([{'order_ids': [12, 13, 14], 'last_id': ''},
            {'orders': [order(), order(13)]}, page(), AdapterError('denied')],
            command='supply list', with_items=True)
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(len(data['supplies']), 3)
        self.assertEqual(data['supplies'][0]['quantity_total'], 3)
        self.assertIsNone(data['supplies'][1]['quantity_total'])
        self.assertFalse(data['supplies'][2]['details_complete'])

    def test_real_cli_filter_sort_with_items_and_opaque_order_cursor(self):
        out, err = io.StringIO(), io.StringIO()
        responses = [{'order_ids': [12], 'last_id': ''}, {'orders': [order()]}, page()]
        with patch.object(reads, 'seller_read', side_effect=responses) as mock:
            code = main(['supply', 'list', '--store', 'demo', '--live', 'seller',
                         '--filter', '{"states":["IN_TRANSIT"]}', '--sort-by', 'ORDER_STATE_UPDATED_AT',
                         '--sort-dir', 'ASC', '--with-items', '--cursor', 'opaque'], stdout=out, stderr=err)
        result = json.loads(out.getvalue())
        self.assertEqual(code, 4)  # resumed list can never claim all orders
        record = result['items'][0]['records'][0]
        self.assertEqual(record['quantity_total'], 3)
        self.assertEqual(mock.call_args_list[0].args[2], {
            'filter': {'states': ['IN_TRANSIT']}, 'sort_by': 'ORDER_STATE_UPDATED_AT',
            'sort_dir': 'ASC', 'limit': 100, 'last_id': 'opaque'})

    def test_real_cli_unknown_changed_state_not_hidden_by_trade_filter(self):
        out = io.StringIO()
        with patch.object(reads, 'seller_read', return_value={'orders': [order(state='UNSPECIFIED')]}):
            code = main(['supply', 'show', '--store', 'demo', '--live', 'seller',
                         '--supply-id', '12', '--status', 'IN_TRANSIT'], stdout=out, stderr=io.StringIO())
        result = json.loads(out.getvalue())
        self.assertEqual(code, 4)
        self.assertEqual(len(result['items'][0]['records']), 1)
        self.assertIsNone(result['items'][0]['records'][0]['in_transit'])


if __name__ == '__main__':
    unittest.main()
