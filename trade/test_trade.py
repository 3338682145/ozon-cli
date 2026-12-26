"""Synthetic-only tests, discoverable from project root."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from trade import COMMANDS, handle


def fixture():
    p = {'store': 'demo', 'sku': '001', 'offer_id': 'a', 'product_id': '01'}
    stamp = '2026-12-20T00:00:00Z'
    def record(**kw):
        return {**p, 'observed_at': stamp, **kw}
    data = {
        'products': [p],
        'prices': [record(source='seller', price='100.00', old_price='120.00', min_price='50.00', currency='RUB', constraints_verified=True, quarantine=False)],
        'promotions': [{'store': 'demo', 'action_id': 'a1', 'observed_at': stamp, 'registration_open': True, 'constraints_verified': True, 'currency': 'RUB', 'min_price': '50.00', 'max_price': '100.00', 'available_quantity': 10}, {'store': 'demo', 'action_id': 'a2', 'observed_at': stamp}],
        'promo_candidates': [record(action_id='a1', eligible=True)],
        'promo_members': [record(action_id='a2', price='80.00', quantity=1)],
        'promo_pending': [record(action_id='a2', auto_add_date='2026-12-28')],
        'promo_auto': [record(enabled=True)],
        'discounts': [record(request_id='d1', state='pending', requested_price='90.00', min_price='60.00', currency='RUB', expires_at='2099-12-31T00:00:00Z')],
        'warehouses': [{'store': 'demo', 'warehouse_id': 'w1', 'scheme': 'fbs', 'active': True, 'observed_at': stamp}],
        'stocks': [record(warehouse_id='w1', scheme='fbs', quantity=5, sellable=4, reserved=1, in_transit=0, unsellable=0)],
        'history': [record(kind='price', price='80.00'), record(kind='stock', warehouse_id='w1', scheme='fbs', quantity=3)],
        'supplies': [{'store': 'demo', 'supply_id': 's1', 'bundle_id': 'b1', 'status': 'accepting', 'observed_at': stamp, 'items': [{'sku': '001', 'quantity': 3}], 'acceptance': [{'sku': '001', 'expected': 3, 'received': 2, 'difference': -1}], 'label_refs': ['local-label.pdf']}],
        'sales': [record(warehouse_id='w1', scheme='fbs', window_days=30, effective_days=20, units=10, source='synthetic_sales', complete=True)],
        'inbound': [record(warehouse_id='w1', scheme='fbs', batch_id='b1', quantity=5, eta_days=10)],
        'supply_capabilities': [{'store': 'demo', 'warehouse_id': 'w1', 'observed_at': stamp, 'actions': ['create', 'book'], 'slots': ['slot1']}],
    }
    data['completeness'] = {'demo': {key: True for key in data}}
    return data


class TradeTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.row = {'store': 'demo', 'sku': '001'}
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def file(self, name, value):
        path = Path(self.tmp.name) / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def run_command(self, command, **kwargs):
        return handle(command, {}, {**self.row, **kwargs}, self.data)

    def test_registry(self):
        for name, spec in COMMANDS.items():
            self.assertEqual(len(name.split()), 2)
            self.assertIn(spec['mode'], ('R', 'W', 'P'))
            self.assertTrue(spec['help'])
            self.assertEqual(len(spec['options']), len(set(spec['options'])))

    def test_every_read_verb(self):
        for command in ('price show', 'price quarantine', 'price history', 'promo list', 'promo candidates', 'promo members', 'promo pending', 'discount list', 'warehouse list', 'stock show', 'stock history', 'supply list', 'supply show', 'supply items', 'supply acceptance'):
            with self.subTest(command=command):
                result = self.run_command(command, as_of='2026-12-21T00:00:00Z', supply_id='s1')
                self.assertIn(result['status'], ('ok', 'partial'))
                self.assertTrue(result['records'])
                self.assertFalse(result['source']['platform_verified'])

    def test_promo_catalog_is_store_level_not_sku_eligibility(self):
        self.data['promotions'].append({'store': 'other', 'action_id': 'a1'})
        r = self.run_command('promo list', action_id='a1', auto_add_date='2099-01-01')
        self.assertEqual([x['action_id'] for x in r['records']], ['a1'])
        self.assertEqual(r['records'][0]['store'], 'demo')
        self.assertEqual(r['scope'], 'store')
        self.assertFalse(r['eligibility_verified'])
        self.assertIn('不代表此 SKU 可参加', r['note'])
        # Even an unknown SKU cannot turn a store catalog into eligibility evidence.
        self.assertEqual(len(self.run_command('promo list', sku='unknown')['records']), 2)
        self.assertEqual(self.run_command('promo list', action_id='unknown')['records'], [])

    def test_promo_product_lists_keep_identity_and_store_filters(self):
        for verb, key in (('candidates', 'promo_candidates'), ('members', 'promo_members'), ('pending', 'promo_pending')):
            original = copy.deepcopy(self.data[key][0])
            self.data[key].extend([{**original, 'store': 'other'}, {**original, 'sku': '002'}])
            with self.subTest(verb=verb):
                r = self.run_command('promo ' + verb, action_id=original['action_id'])
                self.assertEqual(r['records'], [original])
                self.assertEqual(self.run_command('promo ' + verb, sku='unknown')['records'], [])
                self.assertEqual(self.run_command('promo ' + verb, offer_id='wrong')['records'], [])
                self.assertEqual(self.run_command('promo ' + verb, action_id='unknown')['records'], [])
        self.assertEqual(self.run_command('promo pending', auto_add_date='2099-01-01')['records'], [])

    def test_price_and_stock_aliases_have_stable_requests_and_flat_impact(self):
        product = self.data['products'][0]
        cases = [('price set', {'price': '90.00', 'currency': 'RUB'}),
                 ('stock set', {'scheme': 'fbs', 'warehouse_id': 'w1', 'quantity': '0'})]
        for command, args in cases:
            plans = []
            for alias in ('sku', 'offer_id', 'product_id'):
                row = {'store': 'demo', alias: product[alias], **args}
                plans.append(handle(command, {}, row, self.data))
            with self.subTest(command=command):
                self.assertTrue(all(p['status'] == 'preview' for p in plans))
                self.assertTrue(all(p['request'] == plans[0]['request'] for p in plans))
                for plan in plans:
                    for key in ('store', 'sku', 'offer_id', 'product_id'):
                        self.assertEqual(plan['impact'][0][key], product[key])
                    self.assertEqual(plan['request']['payload']['product'], product)
                    if command == 'stock set':
                        self.assertEqual(plan['impact'][0]['warehouse_id'], 'w1')
                        self.assertEqual(set(plan['request']['payload']), {'product', 'warehouse_id', 'scheme', 'quantity'})
                    else:
                        self.assertEqual(set(plan['request']['payload']), {'product', 'currency', 'changes'})

    def test_price_set_only_selected(self):
        before = copy.deepcopy(self.data)
        r = self.run_command('price set', price='90.00', currency='RUB')
        self.assertEqual(r['status'], 'preview')
        self.assertEqual(r['after']['min_price'], '50.00')
        self.assertEqual(r['request']['payload']['changes'], {'price': '90.00'})
        self.assertEqual(before, self.data)
        self.assertEqual(self.run_command('price set', price='100.00', currency='RUB')['status'], 'skipped')
        for kw in ({'price': '40.00', 'currency': 'RUB'}, {'price': '90.001', 'currency': 'RUB'}, {'price': 90.0, 'currency': 'RUB'}, {'price': 'NaN', 'currency': 'RUB'}, {'currency': 'RUB'}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.run_command('price set', **kw)
        self.assertEqual(self.run_command('price set', price='90.00', currency='USD')['status'], 'blocked')

    def test_front_price_never_falls_back(self):
        r = self.run_command('price show')
        self.assertEqual(r['status'], 'partial')
        self.assertIn('front_price', r['missing_fields'])
        self.assertNotIn('front_price', r['records'][0])

    def test_history_visibility_and_empty(self):
        self.data['history'].append({**self.data['history'][0], 'observed_at': '2026-12-23T00:00:00Z'})
        self.data['history'].append({**self.data['history'][0], 'window_end': '2026-12-23T00:00:00Z'})
        self.assertEqual(len(self.run_command('price history', as_of='2026-12-21T00:00:00Z')['records']), 1)
        self.assertEqual(self.run_command('price history', as_of='2020-01-01T00:00:00Z')['missing_reason'], 'history_unavailable')
        with self.assertRaises(ValueError):
            self.run_command('stock history')

    def test_promo_join_update_leave(self):
        self.assertEqual(self.run_command('promo join', action_id='a1', price='80.00', quantity='2')['status'], 'preview')
        self.data['promo_members'][0]['action_id'] = 'a1'
        self.assertEqual(self.run_command('promo update', action_id='a1', price='85.00')['status'], 'preview')
        r = self.run_command('promo leave', action_id='a1')
        self.assertEqual(r['after'], [])
        self.assertNotIn('enabled', r['request']['payload'])
        self.assertEqual(self.run_command('promo join', action_id='unknown', price='80.00')['status'], 'blocked')
        with self.assertRaises(ValueError):
            self.run_command('promo update', action_id='a1', price='101.00')

    def test_e05_isolation_and_completeness(self):
        before = copy.deepcopy(self.data)
        calls = [('promo disable-auto', {}), ('promo remove-pending', {'action_id': 'a2', 'auto_add_date': '2026-12-28'}), ('promo leave-except', {})]
        expected = ['promo_auto', 'promo_pending', 'promo_members']
        for (command, args), key in zip(calls, expected):
            with self.subTest(command=command):
                r = self.run_command(command, keep_action_ids='a1', **args)
                self.assertEqual(r['status'], 'preview')
                self.assertEqual(r['source']['key'], key)
                self.assertEqual(r['request']['operation'], command)
                self.assertEqual(self.data, before)
                self.data['completeness']['demo'][key] = False
                self.assertEqual(self.run_command(command, keep_action_ids='a1', **args)['status'], 'blocked')
                self.data['completeness']['demo'][key] = True
                with self.assertRaises(ValueError):
                    self.run_command(command, **args)
        self.assertEqual(self.run_command('promo remove-pending', action_id='a2', auto_add_date='2026-12-28', keep_action_ids='a2')['status'], 'blocked')
        self.assertEqual(self.run_command('promo leave-except', keep_action_ids='a2')['status'], 'skipped')

    def test_discount_simulate_and_approve(self):
        rules = self.file('rules.json', {'min_price': '70.00', 'currency': 'RUB'})
        r = self.run_command('discount simulate', request_ids='d1', rules=rules)
        self.assertTrue(r['decisions'][0]['would_approve'])
        self.assertFalse(r['decisions'][0]['executed'])
        self.assertEqual(self.run_command('discount approve', request_ids='d1', price='80.00', currency='RUB')['status'], 'preview')
        with self.assertRaises(ValueError):
            self.run_command('discount approve', request_ids='d1,d2', price='80.00', currency='RUB')
        self.data['discounts'][0]['expires_at'] = '2000-01-01T00:00:00Z'
        self.assertEqual(self.run_command('discount approve', request_ids='d1', price='80.00', currency='RUB')['status'], 'blocked')
        self.data['discounts'][0]['state'] = 'approved'
        self.assertEqual(self.run_command('discount approve', request_ids='d1', price='80.00', currency='RUB')['status'], 'skipped')

    def test_fbs_zero_and_ownership(self):
        kw = {'scheme': 'fbs', 'warehouse_id': 'w1', 'quantity': '0'}
        r = self.run_command('stock set', **kw)
        self.assertEqual(r['after']['quantity'], 0)
        self.assertEqual(r['after']['sellable'], 4)  # not falsely claimed immediately effective
        with self.assertRaises(ValueError):
            self.run_command('stock set', scheme='fbs', warehouse_id='w1')
        for bad in ('-1', '1.1', True, ''):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_command('stock set', **{**kw, 'quantity': bad})
        with self.assertRaises(ValueError):
            self.run_command('stock set', **{**kw, 'scheme': 'fbo'})
        for change in ({'store': 'other'}, {'scheme': 'fbo'}, {'active': False}):
            original = copy.deepcopy(self.data['warehouses'][0])
            self.data['warehouses'][0].update(change)
            self.assertEqual(self.run_command('stock set', **kw)['status'], 'blocked')
            self.data['warehouses'][0] = original
        self.data['warehouses'].append(copy.deepcopy(self.data['warehouses'][0]))
        self.assertEqual(self.run_command('stock set', **kw)['status'], 'blocked')

    def test_coverage(self):
        kw = {'window': '30', 'inbound': 'include', 'warehouse_id': 'w1', 'scheme': 'fbs', 'lead_days': '10'}
        r = self.run_command('stock coverage', **kw)
        self.assertEqual(r['coverage_days'], '8')
        self.assertEqual(r['gap_units_at_lead'], '1')
        self.assertEqual(r['batch_gaps'][0]['gap_units'], '1')
        self.data['sales'][0]['units'] = 0
        self.assertIsNone(self.run_command('stock coverage', **kw)['coverage_days'])
        self.data['stocks'] = []
        self.assertEqual(self.run_command('stock coverage', **kw)['status'], 'partial')
        self.assertEqual(self.run_command('stock show')['missing_reason'], 'warehouse_stock_unavailable')

    def test_p_only(self):
        items = self.file('items.json', [{'sku': '001', 'quantity': 2}])
        draft = self.file('warehouse.json', {'name': 'synthetic', 'scheme': 'fbs', 'address': 'offline'})
        for command, kw in [('supply preview', {'action': 'create', 'warehouse_id': 'w1', 'items': items}), ('warehouse preview', {'draft': draft})]:
            self.assertEqual(self.run_command(command, **kw)['status'], 'preview')
            with self.assertRaises(ValueError):
                self.run_command(command, apply=True, **kw)
        self.assertEqual(self.run_command('supply preview', action='book', warehouse_id='w1', items=items)['status'], 'partial')
        self.assertEqual(self.run_command('supply preview', action='book', warehouse_id='w1', items=items, slot='slot1')['status'], 'preview')

    def test_pagination_and_no_data(self):
        self.data['warehouses'] *= 3
        r = self.run_command('warehouse list', limit='1', max_pages='1')
        self.assertEqual(r['next_cursor'], '1')
        self.assertEqual(r['missing_reason'], 'truncated')
        self.assertEqual(handle('warehouse list', {}, {'store': 'demo'}, {})['missing_reason'], 'source_unavailable')
        self.data['supplies'][0].pop('acceptance')
        self.assertEqual(self.run_command('supply acceptance', supply_id='s1')['status'], 'partial')

    def test_conflicting_identity_and_input_types(self):
        self.assertEqual(self.run_command('stock show', offer_id='wrong')['status'], 'blocked')
        with self.assertRaises(ValueError):
            self.run_command('price show', sku=1)
        with self.assertRaises(ValueError):
            self.run_command('warehouse list', store=['demo', 'other'])
        with self.assertRaises(ValueError):
            self.run_command('warehouse preview', draft=str(Path(self.tmp.name) / 'missing.json'))
        # Row takes precedence over global defaults.
        self.assertTrue(handle('warehouse list', {'store': 'other'}, {'store': 'demo'}, self.data)['records'])


if __name__ == '__main__':
    unittest.main()
