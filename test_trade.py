"""Offline trade interface tests: no credentials, files, transport or writes."""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

import trade as t


class Fake:
    def __init__(self):
        self.calls = []
        self.member_calls = []
        self.data = {
            t.INFO: {'items': [{'id': 7, 'offer_id': 'O7', 'currency_code': 'RUB', 'price': '10', 'stocks': {'present': 8}}]},
            t.PRICES: {'items': [{'product_id': 7, 'offer_id': 'O7', 'price': {'price': 10, 'currency_code': 'RUB', 'old_price': 12, 'min_price': 5}}], 'cursor': ''},
            t.STOCKS: {'products': [{'product_id': 7, 'offer_id': 'O7', 'warehouse_id': 8, 'free_stock': 4, 'present': 6, 'reserved': 2}], 'has_next': False},
            t.WAREHOUSES: {'warehouses': [{'warehouse_id': 8}], 'has_next': False},
            t.ACTIONS: {'result': [{'id': 9, 'title': 'Synthetic'}]},
            t.CANDIDATES: {'products': [{'id': 7, 'max_action_price': {'amount': '10', 'currency': 'RUB'}}], 'last_id': '', 'total': 1},
            t.MEMBERS: {'products': [], 'last_id': '', 'total': 0},
        }

    def describe(self, op):
        return {'operation_id': op}

    def call(self, op, params):
        if op in (t.MEMBERS, t.CANDIDATES):
            raise AssertionError('Generic member access forbidden')
        self.calls.append((op, copy.deepcopy(params)))
        return copy.deepcopy(self.data[op])

    def members(self, op, params):
        if op not in (t.MEMBERS, t.CANDIDATES):
            raise AssertionError('Unexpected member operation')
        self.member_calls.append((op, copy.deepcopy(params)))
        return copy.deepcopy(self.data[op])

    def submit(self, *args):
        raise AssertionError('Business modules never submit')


class TradeTests(unittest.TestCase):
    def setUp(self):
        self.require = Mock()
        self.contracts = patch.dict(sys.modules, {'contracts': types.SimpleNamespace(require=self.require)})
        self.contracts.start()
        self.addCleanup(self.contracts.stop)
        self.g = Fake()

    def price(self, **kw):
        return t.prepare(self.g, 'price set', dict(product_id='7', price='9.50', currency='RUB', **kw))

    def promo(self, command='promo join', **kw):
        opts = {'product_id': '7', 'action_id': '9'}
        if command != 'promo leave':
            opts.update(price='8.50', currency='RUB')
        opts.update(kw)
        return t.prepare(self.g, command, opts)

    def member(self):
        self.g.data[t.MEMBERS] = {'products': [{'id': 7, 'action_price': {'amount': '8.50', 'currency': 'RUB'}, 'stock': 3}], 'last_id': '', 'total': 1}

    def test_price_plan_and_before(self):
        p = self.price(old_price='12', min_price='5')
        self.assertEqual(p['op'], t.OPS['price set'])
        self.assertEqual(p['params'], {'prices': [{'product_id': 7, 'price': '9.50', 'currency_code': 'RUB', 'old_price': '12', 'min_price': '5'}]})
        self.assertEqual(p['before']['price']['price'], '10')
        json.dumps(p, allow_nan=False)
        self.assertEqual(self.require.call_count, 3)

    def test_price_target_matches_listing_update_for_verified_offer(self):
        import listing
        offer = 'verified:offer-007'
        self.g.data[t.INFO]['items'][0].update(
            offer_id=offer, name='Previous synthetic product', vat='0.2',
            description_category_id=9, type_id=19)
        self.g.data[t.PRICES]['items'][0]['offer_id'] = offer
        # Listing updates bind before-state from three authoritative endpoints.
        self.g.data[listing.ATTRIBUTES] = {'result': [{
            'id': 7, 'offer_id': offer, 'weight': 90, 'width': 9,
            'height': 19, 'depth': 29, 'dimension_unit': 'mm',
            'weight_unit': 'g', 'attributes': [],
        }]}
        previous_image = 'https://cdn.example.org/previous-synthetic.jpg'
        self.g.data[listing.PICTURES] = {'items': [{
            'product_id': 7, 'primary_photo': [previous_image],
            'photo': [previous_image], 'color_photo': [], 'errors': [],
        }]}
        price = self.price()
        listing_read_start = len(self.g.calls)
        update = listing.prepare(self.g, 'listing update', {
            'offer': offer, 'name': 'Synthetic', 'price': '11', 'currency': 'RUB',
            'category_id': '1', 'type_id': '2', 'weight': '3', 'width': '4',
            'height': '5', 'depth': '6', 'vat': '0',
            'image': 'https://cdn.example.org/synthetic.jpg',
        })
        self.assertEqual(self.g.calls[listing_read_start:], [
            (listing.INFO, {'offer_id': [offer]}),
            (listing.ATTRIBUTES, {'filter': {'product_id': ['7']}, 'limit': 1}),
            (listing.PICTURES, {'product_id': ['7']}),
        ])
        self.assertEqual(update['before']['name'], 'Previous synthetic product')
        self.assertEqual(update['before']['price'], '10')
        self.assertEqual(update['before']['weight'], 90)
        self.assertEqual(update['before']['images'], [previous_image])
        self.assertEqual(price['target'], 'listing:offer:' + offer)
        self.assertEqual(price['target'], update['target'])
        # An unknown receipt must not allow a different desired price to evade the lock.
        self.assertFalse(t.verify(self.g, price, {}))
        changed = t.prepare(self.g, 'price set', {
            'product_id': '7', 'price': '11', 'currency': 'RUB'})
        self.assertEqual(changed['target'], update['target'])
        self.g.data[t.INFO]['items'][0]['offer_id'] = 'different-offer'
        self.g.data[t.PRICES]['items'][0]['offer_id'] = 'different-offer'
        self.assertNotEqual(self.price()['target'], price['target'])

    def test_stock_target_remains_warehouse_scoped(self):
        opts = {'product_id': '7', 'warehouse_id': '8', 'quantity': '3'}
        first = t.prepare(self.g, 'stock set', opts)
        self.assertEqual(first['target'], 'product:7:warehouse:8')
        opts['quantity'] = '9'
        self.assertEqual(t.prepare(self.g, 'stock set', opts)['target'], first['target'])
        self.g.data[t.WAREHOUSES]['warehouses'].append({'warehouse_id': 9})
        other = dict(self.g.data[t.STOCKS]['products'][0], warehouse_id=9)
        self.g.data[t.STOCKS]['products'].append(other)
        opts['warehouse_id'] = '9'
        self.assertNotEqual(t.prepare(self.g, 'stock set', opts)['target'], first['target'])

    def test_price_strict_number_readback(self):
        p = self.price()
        receipt = {'result': [{'product_id': 7, 'offer_id': 'O7', 'updated': True, 'errors': []}]}
        self.assertFalse(t.verify(self.g, p, receipt))
        self.g.data[t.PRICES]['items'][0]['price']['price'] = 9.5
        self.assertTrue(t.verify(self.g, p, receipt))
        self.g.data[t.PRICES]['items'][0]['price']['price'] = '9.50'
        self.assertFalse(t.verify(self.g, p, receipt))

    def test_price_optional_fields_verified(self):
        p = self.price(old_price='12', min_price='5')
        receipt = {'result': [{'product_id': 7, 'offer_id': 'O7', 'updated': True, 'errors': []}]}
        self.g.data[t.PRICES]['items'][0]['price']['price'] = 9.5
        self.assertTrue(t.verify(self.g, p, receipt))
        del self.g.data[t.PRICES]['items'][0]['price']['min_price']
        self.assertFalse(t.verify(self.g, p, receipt))

    def test_syntax_rejected_before_reads(self):
        base = {'product_id': '7', 'price': '9', 'currency': 'RUB'}
        for key, bad in [('product_id', '0'), ('product_id', True), ('product_id', ['7']),
                         ('product_id', '01'), ('product_id', '9223372036854775808'),
                         ('price', 'NaN'), ('price', 'Infinity'), ('price', '1e2'),
                         ('price', '-1'), ('price', '0'), ('price', '1.001'),
                         ('price', ' 1'), ('currency', 'rub'), ('currency', 'XXX'),
                         ('store', 'elsewhere'), ('body', '{}')]:
            with self.subTest(key=key, bad=bad):
                opts = dict(base, **{key: bad})
                with self.assertRaisesRegex(ValueError, '^Trade preparation rejected$'):
                    t.prepare(self.g, 'price set', opts)
        self.assertEqual(self.g.calls, [])

    def test_price_bounds(self):
        for kw in ({'old_price': '8'}, {'min_price': '10'}):
            with self.assertRaises(ValueError):
                self.price(**kw)
        self.price(old_price='0', min_price='0')

    def test_wrong_product_currency_or_offer(self):
        self.g.data[t.INFO]['items'][0]['id'] = 999
        with self.assertRaises(ValueError):
            self.price()
        self.g = Fake()
        self.g.data[t.INFO]['items'][0]['currency_code'] = 'USD'
        with self.assertRaises(ValueError):
            self.price()
        self.g = Fake()
        self.g.data[t.PRICES]['items'][0]['offer_id'] = 'OTHER'
        with self.assertRaises(ValueError):
            self.price()

    def test_duplicate_product_rejected(self):
        self.g.data[t.INFO]['items'] *= 2
        with self.assertRaises(ValueError):
            self.price()

    def test_stock_plan_specific_warehouse_and_offer(self):
        p = t.prepare(self.g, 'stock set', {'product_id': '7', 'warehouse_id': '8', 'quantity': '0'})
        self.assertEqual(p['params']['stocks'][0], {'product_id': 7, 'offer_id': 'O7', 'warehouse_id': 8, 'stock': 0})
        self.assertEqual(p['before']['stock']['free_stock'], 4)
        receipt = {'result': [{'product_id': 7, 'offer_id': 'O7', 'warehouse_id': 8, 'updated': True, 'errors': []}]}
        self.assertFalse(t.verify(self.g, p, receipt))
        self.g.data[t.STOCKS]['products'][0]['free_stock'] = 0
        self.assertTrue(t.verify(self.g, p, receipt))
        receipt['result'][0]['warehouse_id'] = 99
        self.assertFalse(t.verify(self.g, p, receipt))

    def test_stock_wrong_target_and_quantity(self):
        for field, value in [('warehouse_id', '9'), ('quantity', '-1'), ('quantity', '1.0'), ('quantity', 'true')]:
            with self.subTest(field=field):
                opts = dict(product_id='7', warehouse_id='8', quantity='3')
                opts[field] = value
                with self.assertRaises(ValueError):
                    t.prepare(self.g, 'stock set', opts)
        self.g.data[t.STOCKS]['products'][0]['offer_id'] = 'OTHER'
        with self.assertRaises(ValueError):
            t.prepare(self.g, 'stock set', dict(product_id='7', warehouse_id='8', quantity='3'))

    def test_read_commands(self):
        for command, opts in [('warehouse list', {}), ('stock warehouse', {'offer': 'O7'}),
                              ('promo list', {}), ('promo candidates', {'action_id': '9'}),
                              ('promo members', {'action_id': '9'})]:
            result = t.read(self.g, command, opts)
            self.assertTrue(result['complete'])
            self.assertEqual(result['errors'], [])
        self.assertEqual([op for op, _ in self.g.member_calls], [t.CANDIDATES, t.MEMBERS])

    def test_read_unknown_options_or_action(self):
        for command, opts in [('warehouse list', {'body': '{}'}), ('stock warehouse', {}),
                              ('promo members', {'action_id': '10'}), ('api call', {})]:
            with self.assertRaises(ValueError):
                t.read(self.g, command, opts)

    def test_promo_payloads_and_stable_target(self):
        joined = self.promo(stock='3')
        self.assertEqual(joined['op'], 'ActionsProductsUpdate')
        self.assertEqual(joined['params']['products'][0]['action_price'], {'amount': '8.50', 'currency': 'RUB'})
        self.assertEqual([op for op, _ in self.g.member_calls], [t.CANDIDATES, t.MEMBERS])
        self.member()
        updated = self.promo('promo update', stock='3')
        self.assertEqual(updated['op'], joined['op'])
        self.assertEqual(updated['params'], joined['params'])
        self.assertEqual(joined['target'], updated['target'])
        for plan in (joined, updated):
            self.assertIn('可能改变商品卡限价', plan['warning'])
            self.assertIn('超过活动上限', plan['warning'])
            self.assertIn('退出', plan['warning'])
            json.dumps(plan, allow_nan=False)

    def test_promo_amount_boundaries_and_optional_stock(self):
        for price in ('0.01', '999999999999.99'):
            plan = self.promo(price=price)
            self.assertEqual(plan['params']['products'][0], {
                'product_id': 7, 'action_price': {'amount': price, 'currency': 'RUB'}})
            self.assertIn('warning', plan)
        for command in ('promo join', 'promo update'):
            for extra in ({'price': '0'}, {'price': '1.001'}, {'stock': '-1'},
                          {'stock': ['3']}, {'body': '{}'}, {'store': 'other'}):
                gateway = Mock()
                opts = dict(product_id='7', action_id='9', price='8.50', currency='RUB')
                opts.update(extra)
                with self.assertRaises(ValueError):
                    t.prepare(gateway, command, opts)
                self.assertEqual(gateway.mock_calls, [])

    def test_promo_reentrant_concurrent_call_counts(self):
        opts = dict(product_id='7', action_id='9', price='8.50', currency='RUB', stock='3')
        original = copy.deepcopy(opts)
        with ThreadPoolExecutor(max_workers=4) as pool:
            plans = list(pool.map(lambda _: t.prepare(self.g, 'promo join', opts), range(8)))
        self.assertEqual(opts, original)
        self.assertTrue(all(plan == plans[0] for plan in plans))
        self.assertEqual(len(self.g.calls), 24)
        self.assertEqual(len(self.g.member_calls), 16)
        self.assertEqual(self.require.call_count, 48)
        plans[0]['params']['products'][0]['action_price']['amount'] = '1'
        self.assertEqual(plans[1]['params']['products'][0]['action_price']['amount'], '8.50')

    def test_promo_target_validation(self):
        self.g.data[t.CANDIDATES]['products'][0]['id'] = 99
        with self.assertRaises(ValueError):
            self.promo()
        self.g = Fake()
        self.member()
        with self.assertRaises(ValueError):
            self.promo()
        self.g = Fake()
        with self.assertRaises(ValueError):
            self.promo('promo update')
        with self.assertRaises(ValueError):
            self.promo('promo leave')

    def test_promo_join_readback_and_rejection(self):
        p = self.promo(stock='3')
        receipt = {'active_product_ids': ['7'], 'deactivated_product_ids': [], 'rejected': [], 'warnings': []}
        self.assertFalse(t.verify(self.g, p, receipt))
        self.member()
        self.assertTrue(t.verify(self.g, p, receipt))
        self.g.data[t.MEMBERS]['products'][0]['action_price']['currency'] = 'USD'
        self.assertFalse(t.verify(self.g, p, receipt))
        receipt['rejected'] = [{'reason': 'Synthetic'}]
        self.assertFalse(t.verify(self.g, p, receipt))

    def test_promo_update_verify(self):
        self.member()
        p = self.promo('promo update', stock='3')
        receipt = {'active_product_ids': ['7'], 'deactivated_product_ids': [], 'rejected': [], 'warnings': []}
        self.assertTrue(t.verify(self.g, p, receipt))
        self.g.data[t.MEMBERS]['products'][0]['stock'] = 2
        self.assertFalse(t.verify(self.g, p, receipt))

    def test_promo_leave_rejected_before_any_gateway_access(self):
        self.assertIn('promo leave', t.WRITES)
        self.assertNotIn('promo leave', t.OPS)
        gateway = Mock()
        for opts in ({'product_id': '7', 'action_id': '9'}, {},
                     {'product_id': '7', 'action_id': '9', 'type': 'promocode'}, None):
            with self.subTest(opts=opts):
                with self.assertRaisesRegex(ValueError, '拒绝退出活动.*v1.*v2.*仅适用于促销码.*无可靠枚举.*自相矛盾'):
                    t.prepare(gateway, 'promo leave', opts)
        gateway.assert_not_called()
        self.assertEqual(gateway.mock_calls, [])
        forged = {'command': 'promo leave', 'product_id': 7}
        self.assertFalse(t.verify(gateway, forged, {'product_ids': ['7']}))
        self.assertEqual(gateway.mock_calls, [])

    def test_promo_shared_receipt_failures_do_not_read(self):
        joined = self.promo(stock='3')
        self.member()
        updated = self.promo('promo update', stock='3')
        good = {'active_product_ids': ['7'], 'deactivated_product_ids': [], 'rejected': [], 'warnings': []}
        bad = [
            {'result': {'product_ids': [7], 'rejected': []}},
            dict(good, active_product_ids=[7]),
            dict(good, active_product_ids=['7', '8']),
            dict(good, deactivated_product_ids=['7']),
            dict(good, rejected=[{'reason': 'synthetic'}]),
            dict(good, warnings=['synthetic']),
        ]
        bad.extend({k: v for k, v in good.items() if k != missing} for missing in good)
        for plan in (joined, updated):
            for receipt in bad:
                with self.subTest(command=plan['command'], receipt=receipt):
                    count = (len(self.g.calls), len(self.g.member_calls))
                    self.assertFalse(t.verify(self.g, plan, receipt))
                    self.assertEqual((len(self.g.calls), len(self.g.member_calls)), count)

    def test_promo_shared_strict_member_readback(self):
        joined = self.promo(stock='3')
        self.member()
        updated = self.promo('promo update', stock='3')
        receipt = {'active_product_ids': ['7'], 'deactivated_product_ids': [], 'rejected': [], 'warnings': []}
        for plan in (joined, updated):
            self.member()
            count = (len(self.g.calls), len(self.g.member_calls))
            self.assertTrue(t.verify(self.g, plan, receipt))
            self.assertEqual((len(self.g.calls), len(self.g.member_calls)), (count[0] + 1, count[1] + 1))
            for row in ({'id': 7}, {'id': 7, 'action_price': 8.5, 'stock': 3},
                        {'id': 7, 'action_price': {'amount': '8.50'}, 'stock': 3},
                        {'id': 7, 'action_price': {'amount': '8.50', 'currency': 'USD'}, 'stock': 3},
                        {'id': 7, 'action_price': {'amount': '8.51', 'currency': 'RUB'}, 'stock': 3},
                        {'id': 7, 'action_price': {'amount': '8.50', 'currency': 'RUB'}, 'stock': True}):
                self.g.data[t.MEMBERS] = {'products': [row], 'total': 1}
                self.assertFalse(t.verify(self.g, plan, receipt))
            self.g.data[t.MEMBERS] = {'products': [], 'total': 0}
            self.assertFalse(t.verify(self.g, plan, receipt))

    def test_top_level_error_markers_reject_all_write_receipts_without_reads(self):
        price = self.price()
        self.g.data[t.PRICES]['items'][0]['price']['price'] = 9.5
        stock = t.prepare(self.g, 'stock set', {
            'product_id': '7', 'warehouse_id': '8', 'quantity': '4'})
        joined = self.promo(stock='3')
        self.member()
        updated = self.promo('promo update', stock='3')
        cases = [
            (price, {'result': [{'product_id': 7, 'offer_id': 'O7', 'updated': True, 'errors': []}]}),
            (stock, {'result': [{'product_id': 7, 'offer_id': 'O7', 'warehouse_id': 8, 'updated': True, 'errors': []}]}),
            (joined, {'active_product_ids': ['7'], 'deactivated_product_ids': [], 'rejected': [], 'warnings': []}),
            (updated, {'active_product_ids': ['7'], 'deactivated_product_ids': [], 'rejected': [], 'warnings': []}),
        ]
        for plan, receipt in cases:
            self.assertTrue(t.verify(self.g, plan, receipt))
            for key in ('error', 'errors', '_raw'):
                for value in (None, '', [], {}, 'synthetic-error'):
                    with self.subTest(command=plan['command'], key=key, value=value):
                        count = (len(self.g.calls), len(self.g.member_calls))
                        self.assertFalse(t.verify(self.g, plan, dict(receipt, **{key: value})))
                        self.assertEqual((len(self.g.calls), len(self.g.member_calls)), count)

    def test_receipt_failure_never_reads(self):
        p = self.price()
        count = len(self.g.calls)
        for receipt in ({}, None, {'result': []}, {'result': [{'updated': True}]}):
            self.assertFalse(t.verify(self.g, p, receipt))
        self.assertEqual(len(self.g.calls), count)

    def test_pagination_repeated_cursor_and_cap(self):
        self.g.data[t.STOCKS]['has_next'] = True
        self.g.data[t.STOCKS]['cursor'] = 'same'
        with self.assertRaises(ValueError):
            t.read(self.g, 'stock warehouse', {'offer': 'O7'})
        self.assertEqual(len(self.g.calls), 2)
        count = 0
        def endless(op, params):
            nonlocal count
            count += 1
            return {'products': [{'offer_id': 'O7'}], 'has_next': True, 'cursor': str(count)}
        self.g.call = endless
        with self.assertRaises(ValueError):
            t.read(self.g, 'stock warehouse', {'offer': 'O7'})
        self.assertEqual(count, 20)

    def test_pagination_multiple_pages(self):
        self.g.call = Mock(side_effect=[{'warehouses': [{'warehouse_id': 8}], 'cursor': 'next', 'has_next': True},
                                       {'warehouses': [{'warehouse_id': 9}], 'cursor': '', 'has_next': False}])
        result = t.read(self.g, 'warehouse list', {})
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(self.g.call.call_args_list[1].args[1]['cursor'], 'next')

    def test_incomplete_total_or_malformed_rows(self):
        for bad in ({'products': [], 'total': 1}, {'products': [{'id': 7}, {'id': 7}]},
                    {'products': [{'wrong': 7}]}, {'products': [], 'has_next': True}):
            self.g.data[t.MEMBERS] = bad
            with self.assertRaises(ValueError):
                t.read(self.g, 'promo members', {'action_id': '9'})

    def test_contract_failure_and_exception_redaction(self):
        self.require.side_effect = RuntimeError('synthetic-private-marker')
        with self.assertRaisesRegex(ValueError, '^Trade preparation rejected$'):
            self.price()
        self.assertEqual(self.g.calls, [])
        self.assertFalse(t.verify(self.g, {}, {}))

    def test_reentrant_and_concurrent_plans(self):
        opts = dict(product_id='7', price='9.50', currency='RUB')
        original = copy.deepcopy(opts)
        def make(_):
            return t.prepare(self.g, 'price set', opts)
        with ThreadPoolExecutor(max_workers=4) as pool:
            plans = list(pool.map(make, range(8)))
        self.assertEqual(opts, original)
        self.assertTrue(all(p == plans[0] for p in plans))
        self.assertEqual(len(self.g.calls), 16)
        plans[0]['params']['prices'][0]['price'] = '1'
        self.assertEqual(plans[1]['params']['prices'][0]['price'], '9.50')


if __name__ == '__main__':
    unittest.main()
