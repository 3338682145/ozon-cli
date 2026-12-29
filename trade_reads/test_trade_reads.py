"""Synthetic responses only; these tests never contact Seller or MCP."""
import unittest
from unittest.mock import patch

import trade_reads as reads
from readonly_mcp import AdapterError


class TradeReadsTests(unittest.TestCase):
    def collect(self, command, responses, **row):
        with patch.object(reads, 'seller_read', side_effect=responses) as mock:
            data, meta = reads.collect(command, {'live': 'seller', 'store': 'demo'}, row)
        return data, meta, mock

    def test_unknown_and_write_never_send(self):
        with patch.object(reads, 'seller_read') as mock:
            for command in ('price set', 'promo join', 'api call', 'supply preview'):
                with self.assertRaises(ValueError):
                    reads.collect(command, {'live': 'seller', 'store': 'demo'}, {})
            mock.assert_not_called()

    def test_policy_and_single_store(self):
        for extra in ({'fixture': 'x'}, {'source': 'mcp'}, {'apply': True},
                      {'store': ['a', 'b']}, {'as_of': '2026-01-01T00:00:00Z'},
                      {'max_pages': 101}, {'limit': 0}):
            with self.subTest(extra=extra), patch.object(reads, 'seller_read') as mock:
                with self.assertRaises(ValueError):
                    reads.collect('warehouse list', {'live': 'seller', 'store': 'demo', **extra}, {})
                mock.assert_not_called()

    def test_explicit_live_required(self):
        with self.assertRaises(ValueError):
            reads.collect('warehouse list', {'store': 'demo'}, {})

    def test_warehouse_two_pages_projection(self):
        data, meta, mock = self.collect('warehouse list', [
            {'warehouses': [{'warehouse_id': 11, 'name': 'synthetic', 'buyer_phone': 'PRIVATE'}], 'cursor': 'n', 'has_next': True},
            {'result': {'warehouses': [], 'cursor': '', 'has_next': False}}], max_pages='2')
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(meta['pages'], 2)
        self.assertTrue(data['completeness']['demo']['warehouses'])
        self.assertNotIn('buyer_phone', data['warehouses'][0])
        self.assertEqual(mock.call_args_list[1].args, ('demo', 'WarehouseListV2', {'limit': 100, 'cursor': 'n'}))

    def test_empty_complete_is_ok(self):
        data, meta, _ = self.collect('warehouse list', [{'warehouses': [], 'has_next': False}])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['warehouses'], [])

    def test_pagination_truncated_repeated_and_failure(self):
        first = {'warehouses': [{'warehouse_id': 1}], 'cursor': 'n', 'has_next': True}
        cases = [([first], {}, 'max_pages_reached'),
                 ([first, first], {'max_pages': '2'}, 'pagination_empty_or_repeated_cursor'),
                 ([first, AdapterError('SECRET')], {'max_pages': '2'}, 'seller_read_unavailable_or_denied')]
        for responses, row, reason in cases:
            with self.subTest(reason=reason):
                data, meta, _ = self.collect('warehouse list', responses, **row)
                self.assertEqual(meta['status'], 'partial')
                self.assertIn(reason, meta['missing_reasons'])
                self.assertNotIn('SECRET', str(meta))
                self.assertFalse(data['completeness']['demo']['warehouses'])

    def test_denied_and_malformed_block(self):
        for response in (AdapterError('token=PRIVATE'), {}, {'result': {'warehouses': 'bad'}}):
            _, meta, _ = self.collect('warehouse list', [response])
            self.assertEqual(meta['status'], 'blocked')
            self.assertNotIn('PRIVATE', str(meta))

    def test_promo_list_get_operation(self):
        data, meta, mock = self.collect('promo list', [{'result': [{'id': 12, 'title': 'synthetic', 'secret': 'PRIVATE'}]}])
        self.assertEqual(mock.call_args.args, ('demo', 'Promos', {}))
        self.assertEqual(data['promotions'][0]['action_id'], '12')
        self.assertEqual(meta['status'], 'ok')
        self.assertNotIn('secret', data['promotions'][0])

    def test_promo_candidates_members_and_required_action(self):
        for command, operation, key in (
                ('promo candidates', 'ActionsCandidates', 'promo_candidates'),
                ('promo members', 'ActionsProducts', 'promo_members')):
            data, meta, mock = self.collect(command, [{'products': [{'id': 42, 'action_price': '10.00'}], 'last_id': '', 'total': 1}], action_id='12')
            self.assertEqual(mock.call_args.args, ('demo', operation, {'action_id': 12, 'limit': 100}))
            self.assertEqual(data[key][0]['product_id'], '42')
            self.assertNotIn('eligible', data[key][0])
            self.assertEqual(meta['status'], 'ok')
            _, meta, mock = self.collect(command, [])
            self.assertEqual(meta['status'], 'blocked')
            mock.assert_not_called()

    def test_promo_total_mismatch(self):
        _, meta, _ = self.collect('promo members', [{'products': [], 'last_id': '', 'total': 9}], action_id='12')
        self.assertEqual(meta['status'], 'blocked')
        self.assertIn('pagination_total_mismatch', meta['missing_reasons'])

    def test_price_mapping_decimal_and_missing_front(self):
        data, meta, mock = self.collect('price show', [
            {'items': [{'id': 7, 'sku': '001', 'offer_id': 'demo-a'}]},
            {'result': {'items': [{'product_id': 7, 'price': {'price': '10.00', 'old_price': '12.00', 'currency_code': 'RUB'}}]}}], sku='001')
        self.assertEqual(data['prices'][0]['price'], '10.00')
        self.assertEqual(data['prices'][0]['currency'], 'RUB')
        self.assertEqual(data['products'][0]['sku'], '001')
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(mock.call_args.args[2], {'filter': {'product_id': ['7']}, 'limit': 100})
        self.assertNotIn('front_price', data['prices'][0])

    def test_conflicting_product_identifiers(self):
        _, meta, mock = self.collect('price show', [{'items': [{'id': 7, 'sku': '002', 'offer_id': 'a'}]}], sku='001', offer_id='a')
        self.assertEqual(meta['status'], 'blocked')
        self.assertEqual(mock.call_count, 1)

    def test_stock_does_not_invent_sellable_or_warehouse(self):
        data, meta, _ = self.collect('stock show', [
            {'items': [{'id': 7, 'sku': '001'}]},
            {'items': [{'product_id': 7, 'stocks': [{'type': 'fbs', 'present': 3, 'reserved': 1}]}]}], sku='001', scheme='fbs')
        self.assertEqual(data['stocks'][0]['present'], 3)
        self.assertNotIn('sellable', data['stocks'][0])
        self.assertNotIn('warehouse_id', data['stocks'][0])
        self.assertEqual(meta['status'], 'partial')

    def test_supply_list_parameters_and_id_projection(self):
        data, meta, mock = self.collect('supply list', [
            {'order_ids': [12, 13], 'last_id': ''},
            {'orders': [{'order_id': 12, 'state': 'IN_TRANSIT'}, {'order_id': 13, 'state': 'READY_TO_SUPPLY'}]}],
            filter={'states': ['IN_TRANSIT', 'READY_TO_SUPPLY']}, sort_by='ORDER_CREATION')
        self.assertEqual(mock.call_args_list[0].args, ('demo', 'SupplyOrderList', {
            'filter': {'states': ['IN_TRANSIT', 'READY_TO_SUPPLY']}, 'sort_by': 'ORDER_CREATION', 'sort_dir': 'DESC', 'limit': 100}))
        self.assertEqual([x['supply_id'] for x in data['supplies']], ['12', '13'])
        self.assertEqual(meta['status'], 'ok')

    def test_supply_get_does_not_leak_or_invent_sections(self):
        for command in ('supply show', 'supply items', 'supply acceptance'):
            data, meta, mock = self.collect(command, [{'orders': [{'order_id': 12, 'state': 'ACCEPTANCE_AT_STORAGE_WAREHOUSE', 'buyer': {'phone': 'PRIVATE'}}]}], supply_id='12')
            self.assertEqual(mock.call_args.args, ('demo', 'SupplyOrderGet', {'order_ids': [12]}))
            self.assertEqual(meta['status'], 'ok' if command == 'supply show' else 'partial')
            self.assertNotIn('PRIVATE', str(data))
            if command == 'supply items':
                self.assertEqual(data['supplies'][0]['items'], [])
                self.assertFalse(data['supplies'][0]['items_complete'])
                self.assertIsNone(data['supplies'][0]['quantity_total'])
            else:
                self.assertNotIn('items', data['supplies'][0])
            self.assertNotIn('acceptance', data['supplies'][0])

    def test_resumed_cursor_not_full_dataset(self):
        data, meta, _ = self.collect('warehouse list', [{'warehouses': [], 'has_next': False}], cursor='opaque')
        self.assertFalse(data['completeness']['demo']['warehouses'])
        self.assertIn('resumed_page_not_full_dataset', meta['missing_reasons'])


if __name__ == '__main__':
    unittest.main()
