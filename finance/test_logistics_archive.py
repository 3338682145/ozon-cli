"""Synthetic archives only. Execution is delegated to the project supervisor."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from finance import COMMANDS, handle


class LogisticsArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # macOS /var and /tmp can themselves be links; use real temporary root.
        self.root = Path(self.tmp.name).resolve()
        self.rows = [self.accrual()]
        self.statement = {'p1': {'status': 'delivered', 'products': [
            {'sku': '001', 'offer_id': 'o1', 'quantity': 1}]}}

    def accrual(self, ref='a1', posting='p1', total='-10', services=None):
        money = lambda n: {'amount': n, 'currency': 'RUB'}
        return {'accrual_id': ref, 'date': '2026-12-01', 'unit_number': posting,
                'posting': {'products': [{'sku': '001',
                    'commission': {'sale_amount': money('100')},
                    'delivery': {'total_accrued': money(total), 'services': services if services is not None else [
                        {'type_id': 32, 'accrued': money(total)}]}}]}}

    def run_archive(self, extra=None, data=None):
        basis, statement = self.root / 'basis.json', self.root / 'quantities.json'
        basis.write_text(json.dumps(self.rows), encoding='utf-8')
        statement.write_text(json.dumps(self.statement), encoding='utf-8')
        opts = {'store': 'S', 'archive_store': 'S', 'archive_kind': 'logistics',
                'basis': str(basis), 'statement': str(statement),
                'from': '2026-12-01', 'to': '2026-12-02'}
        opts.update(extra or {})
        return handle('finance reconcile', opts, {}, data or {})

    def test_registry_and_minimum_sample(self):
        self.assertIn('archive-kind', COMMANDS['finance reconcile']['options'])
        result = self.run_archive()
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(result['net_profit_confirmed'])
        self.assertEqual(result['summary'][0]['weighted_mean'], '10.00')
        self.assertEqual(result['summary'][0]['sku'], '001')
        self.assertEqual(result['summary'][0]['single_logistic_range'],
                         {'min': '10.00', 'max': '10.00', 'orders': 1})
        self.assertIsNone(result['summary'][0]['single_dropoff_range'])
        self.assertEqual(len(result['sources']['basis']['sha256']), 64)

    def test_weighted_statistics_and_nearest_rank(self):
        self.rows = []
        self.statement = {}
        for i, (fee, qty) in enumerate([(1, 1), (2, 1), (3, 1), (4, 1), (100, 1), (20, 2)]):
            post = 'p' + str(i)
            self.rows.append(self.accrual(str(i), post, '-' + str(fee)))
            self.statement[post] = {'status': 'delivered', 'products': [
                {'sku': '001', 'offer_id': 'o1', 'quantity': qty}]}
        s = self.run_archive()['summary'][0]
        self.assertEqual((s['orders'], s['units'], s['single_orders']), (6, 7, 5))
        self.assertEqual(s['weighted_mean'], '18.57')
        self.assertEqual(s['single_mean'], '22.00')
        self.assertEqual(s['single_median'], '3.00')
        self.assertEqual(s['single_p80'], '4.00')
        self.assertEqual((s['min_unit'], s['max_unit']), ('1.00', '100.00'))

    def test_duplicate_and_conflict(self):
        self.rows.append(copy.deepcopy(self.rows[0]))
        r = self.run_archive()
        self.assertEqual(r['exact_duplicates_removed'], 1)
        self.assertEqual(r['included_orders'], 1)
        self.rows[1]['date'] = '2026-12-02'
        with self.assertRaises(ValueError):
            self.run_archive()

    def test_ordered_exclusions(self):
        cases = [
            ('not_confirmed_delivered', lambda r, s: s.update(status='cancelled')),
            ('mixed_sku', lambda r, s: s['products'].append(dict(s['products'][0], sku='002'))),
            ('quantity_mismatch', lambda r, s: s['products'][0].update(quantity=0)),
            ('quantity_mismatch', lambda r, s: s['products'][0].update(sku='002')),
            ('multiple_accruals', lambda r, s: self.rows.append(self.accrual('a2'))),
            ('not_forward_sale', lambda r, s: r['commission']['sale_amount'].update(amount='0')),
            ('not_forward_sale', lambda r, s: r['delivery']['total_accrued'].update(amount='0')),
            ('other_services', lambda r, s: r['delivery']['services'][0].update(type_id=999)),
            ('service_sum_mismatch', lambda r, s: r['delivery']['services'][0]['accrued'].update(amount='-9.97')),
            ('not_forward_sale', lambda r, s: r['commission'].update(sale_amount=None)),
            ('missing_values', lambda r, s: r['delivery'].update(services=None)),
            ('currency_mismatch', lambda r, s: r['delivery']['services'][0]['accrued'].update(currency='CNY'))]
        for reason, mutate in cases:
            with self.subTest(reason=reason):
                self.rows = [self.accrual()]
                self.statement = {'p1': {'status': 'delivered', 'products': [
                    {'sku': '001', 'offer_id': 'o1', 'quantity': 1}]}}
                mutate(self.rows[0]['posting']['products'][0], self.statement['p1'])
                result = self.run_archive()
                self.assertEqual(result['excluded'], {reason: 1})
                self.assertEqual(result['summary'], [])

    def test_tolerance_service_groups_and_missing_is_not_zero(self):
        self.rows[0]['posting']['products'][0]['delivery']['services'] = [
            {'type_id': 16, 'accrued': {'amount': '-3', 'currency': 'RUB'}},
            {'type_id': 17, 'accrued': {'amount': '-2', 'currency': 'RUB'}},
            {'type_id': 28, 'accrued': {'amount': '-4.98', 'currency': 'RUB'}}]
        s = self.run_archive()['summary'][0]
        self.assertEqual(s['single_dropoff_range']['min'], '5.00')
        self.assertEqual(s['single_last_range']['max'], '4.98')
        self.assertIsNone(s['single_logistic_range'])
        self.statement['p1']['products'][0]['quantity'] = 2
        s = self.run_archive()['summary'][0]
        self.assertEqual(s['single_orders'], 0)
        self.assertIsNone(s['single_mean'])
        self.assertIsNone(s['single_p80'])

    def test_scope_windows_filters_and_whitelist(self):
        self.rows[0]['secret'] = 'DO_NOT_ECHO'
        self.statement['p1']['buyer'] = 'DO_NOT_ECHO'
        self.assertNotIn('DO_NOT_ECHO', json.dumps(self.run_archive()))
        self.assertEqual(self.run_archive({'sku': 'other'})['summary'], [])
        self.rows[0]['date'] = '2026-11-30'
        self.assertEqual(self.run_archive()['outside_window'], 1)
        for opts in ({'archive_store': 'other'}, {'archive_kind': 'other'}, {'live': 'seller'},
                     {'fixture': 'x'}, {'as_of': '2026-12-03T00:00:00Z'}, {'from': None},
                     {'apply': True}, {'archive_store': ['S', 'S']}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.run_archive(opts)
        with self.assertRaises(ValueError):
            self.run_archive(data={'finance': {}})

    def test_null_posting_and_missing_service_amount_explained(self):
        self.rows[0]['posting'] = None
        self.assertEqual(self.run_archive()['excluded'], {'non_posting': 1})
        self.rows = [self.accrual()]
        self.rows[0]['posting']['products'][0]['delivery']['services'][0]['accrued'] = None
        self.assertEqual(self.run_archive()['excluded'], {'missing_values': 1})

    def test_non_posting_without_identifier_and_invalid_structures(self):
        for unit in (None, '', False, []):
            with self.subTest(unit=unit):
                self.rows = [self.accrual()]
                self.rows[0].update(posting=None, unit_number=unit)
                result = self.run_archive()
                self.assertEqual(result['excluded'], {'non_posting': 1})
                self.assertEqual(result['included_orders'], 0)
                self.assertEqual(result['status'], 'partial')
        del self.rows[0]['unit_number']
        self.assertEqual(self.run_archive()['excluded'], {'non_posting': 1})
        self.rows.append(copy.deepcopy(self.rows[0]))
        self.assertEqual(self.run_archive()['exact_duplicates_removed'], 1)
        self.assertEqual(self.run_archive()['excluded'], {'non_posting': 1})
        for bad in (False, [], 'bad', {'products': None}, {'products': [None]},
                    {'products': [{'sku': None}]}):
            with self.subTest(posting=bad):
                self.rows = [self.accrual()]
                self.rows[0]['posting'] = bad
                with self.assertRaises(ValueError):
                    self.run_archive()
        self.rows = [self.accrual()]
        del self.rows[0]['posting']
        with self.assertRaises(ValueError):
            self.run_archive()

    def test_non_posting_window_and_posting_identifier_validation(self):
        self.rows[0].update(posting=None, date='2026-11-30')
        del self.rows[0]['unit_number']
        result = self.run_archive()
        self.assertEqual(result['outside_window'], 1)
        self.assertEqual(result['excluded'], {})
        self.rows = [self.accrual()]
        del self.rows[0]['unit_number']
        with self.assertRaises(ValueError):
            self.run_archive()

    def test_group_each_product_not_each_posting(self):
        product = copy.deepcopy(self.rows[0]['posting']['products'][0])
        product['sku'] = '002'
        self.rows[0]['posting']['products'].append(product)
        result = self.run_archive()
        self.assertEqual(result['included_orders'], 1)
        self.assertEqual(result['excluded'], {'quantity_mismatch': 1})
        self.assertEqual(result['exclusions'][0]['sku'], '002')
        self.statement['p1']['products'].append(
            {'sku': '002', 'offer_id': 'o2', 'quantity': 1})
        self.assertEqual(self.run_archive()['excluded'], {'mixed_sku': 2})
        self.statement = {}
        self.assertEqual(self.run_archive()['excluded'], {'not_confirmed_delivered': 2})

    def test_numeric_sku_uses_string_group_key(self):
        self.rows[0]['posting']['products'][0]['sku'] = 1
        self.statement['p1']['products'][0]['sku'] = '1'
        self.assertEqual(self.run_archive()['summary'][0]['sku'], '1')
        self.rows.append(self.accrual('a2'))
        self.rows[1]['posting']['products'][0]['sku'] = '1'
        self.assertEqual(self.run_archive()['excluded'], {'multiple_accruals': 1})

    def test_repeated_product_elements_count_as_multiple_accruals(self):
        self.rows[0]['posting']['products'].append(
            copy.deepcopy(self.rows[0]['posting']['products'][0]))
        self.assertEqual(self.run_archive()['excluded'], {'multiple_accruals': 1})
        self.statement['p1']['products'][0]['quantity'] = None
        self.assertEqual(self.run_archive()['excluded'], {'quantity_mismatch': 1})
        self.statement['p1']['products'] = []
        self.assertEqual(self.run_archive()['excluded'], {'mixed_sku': 1})

    def test_missing_forward_amounts_have_explicit_detail(self):
        for field in ('sale_amount', 'total_accrued'):
            with self.subTest(field=field):
                self.rows = [self.accrual()]
                p = self.rows[0]['posting']['products'][0]
                del p['commission' if field == 'sale_amount' else 'delivery'][field]
                result = self.run_archive()
                self.assertEqual(result['excluded'], {'not_forward_sale': 1})
                self.assertEqual(result['exclusions'][0]['detail'], {'missing_fields': [field]})
                self.assertEqual(result['summary'], [])

    def test_reader_links_directory_oversize_and_duplicate_keys(self):
        from finance.logistics_archive import _read, MAX_BYTES
        target = self.root / 'raw.json'
        target.write_text('{}')
        link = self.root / 'link.json'
        link.symlink_to(target)
        folder = self.root / 'linked'
        folder.symlink_to(self.root, target_is_directory=True)
        for p in (link, folder / 'raw.json', self.root):
            with self.subTest(path=str(p)), self.assertRaises(ValueError):
                _read({'basis': str(p)}, 'basis')
        target.write_text('{"p":1,"p":2}')
        with self.assertRaises(ValueError):
            _read({'basis': str(target)}, 'basis')
        with target.open('wb') as f:
            f.truncate(MAX_BYTES + 1)
        with self.assertRaises(ValueError):
            _read({'basis': str(target)}, 'basis')

    def test_currencies_not_combined(self):
        second = self.accrual('a2', 'p2')
        p = second['posting']['products'][0]
        p['commission']['sale_amount']['currency'] = 'CNY'
        p['delivery']['total_accrued']['currency'] = 'CNY'
        p['delivery']['services'][0]['accrued']['currency'] = 'CNY'
        self.rows.append(second)
        self.statement['p2'] = copy.deepcopy(self.statement['p1'])
        self.assertEqual(len(self.run_archive()['summary']), 2)


if __name__ == '__main__':
    unittest.main()
