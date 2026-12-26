"""Synthetic-only tests; run by the project supervisor, not during file creation."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from decimal import Decimal

from finance import COMMANDS, handle, configure_adapters


class FinanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(configure_adapters)
        self.start = '2026-12-01T00:00:00Z'
        self.end = '2026-12-03T00:00:00Z'
        self.observed = '2026-12-03T01:00:00Z'
        self.transaction = {'row_id': 'r1', 'transaction_id': 't1', 'store': 'demo',
                            'sku': '001', 'posting': 'p1', 'component': 'commission',
                            'amount': '-10.25', 'currency': 'RUB',
                            'occurred_at': '2026-12-01T12:00:00Z', 'observed_at': self.observed}
        self.env = {'rows': [self.transaction], 'complete': True, 'observed_at': self.observed,
                    'period_start': self.start, 'period_end': self.end,
                    'pages_fetched': 1, 'total': 1, 'total_basis': 'synthetic_source'}
        self.data = {'finance': {k: copy.deepcopy(self.env) for k in
                     ('transactions', 'accruals', 'settlement', 'cashflow', 'balance')}}
        self.data['finance']['types'] = {'commission': 'synthetic'}

    def file(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def run_command(self, command, opts=None, data=None, row=None):
        return handle(command, {'store': 'demo', **(opts or {})}, row or {}, self.data if data is None else data)

    def cost_file(self, **changes):
        item = {'store': 'demo', 'sku': '001', 'procurement': '1.20', 'logistics': '2.30',
                'tax': '0', 'currency': 'CNY', 'source': 'synthetic_cost',
                'period_start': self.start, 'period_end': self.end, 'observed_at': self.observed}
        item.update(changes)
        return self.file('costs.json', {'allocation_policy': 'actual_supersedes_estimate', 'items': [item]})

    def profit_opts(self):
        return {'sku': '001', 'level': 'sku', 'costs': self.cost_file(),
                'fx_source': self.file('fx.json', {'rub_to_cny': '0.08', 'source': 'synthetic_fx',
                                                'method': 'batch', 'observed_at': self.observed})}

    def pricing_opts(self):
        return {'currency': 'RUB', 'scheme': 'fbs', 'costs': self.cost_file(),
                'scenarios': self.file('scenarios.json', [{'id': 'base', 'price': '100.00', 'at': '2026-12-02'}]),
                'rates': self.file('rates.json', {'category_id': '1', 'dimensions': {'unit': 'mm', 'length': '10'},
                          'scheme': 'fbs', 'currency': 'RUB', 'source': 'synthetic_rates',
                          'effective_from': '2026-12-01', 'effective_to': '2026-12-31'})}

    def test_registry(self):
        self.assertEqual(len(COMMANDS), 14)
        for name, spec in COMMANDS.items():
            self.assertEqual(len(name.split()), 2)
            self.assertEqual(spec['mode'], 'R')
            self.assertIn('--store', spec['help'])
            self.assertTrue(all('_' not in k for k in spec['options']))

    def test_all_j01_verbs_and_signs(self):
        for verb in ('transactions', 'accruals', 'settlement', 'cashflow', 'balance', 'export'):
            with self.subTest(verb=verb):
                result = self.run_command('finance ' + verb)
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(result['rows'][0]['amount'], '-10.25')
                self.assertFalse(result['source']['platform_verified'])
                if verb == 'balance':
                    self.assertIsNone(result['known_row_totals'])
                else:
                    self.assertEqual(result['known_row_totals'], {'RUB': '-10.25'})
        self.assertEqual(self.run_command('finance export')['export_rows'][0]['transaction_id'], 't1')

    def test_exact_decimals_separate_currencies(self):
        env = copy.deepcopy(self.env)
        env['rows'] += [dict(self.transaction, row_id='r2', amount='0.10'),
                        dict(self.transaction, row_id='r3', currency='CNY', amount='1.0001')]
        r = self.run_command('finance transactions', data={'finance': {'transactions': env}})
        self.assertEqual(r['known_row_totals'], {'RUB': '-10.15', 'CNY': '1.0001'})
        env['rows'][0]['amount'] = 0.1
        with self.assertRaises(ValueError):
            self.run_command('finance transactions', data={'finance': {'transactions': env}})

    def test_filters_and_row_precedence(self):
        r = self.run_command('finance transactions', {'sku': 'other'}, row={'sku': '001', 'row_id': 'input-1'})
        self.assertEqual(r['row_id'], 'input-1')
        self.assertEqual(len(r['rows']), 1)
        self.assertEqual(self.run_command('finance transactions', {'sku': '1'})['rows'], [])
        self.assertEqual(self.run_command('finance transactions', {'store': 'other'})['rows'], [])
        with self.assertRaises(ValueError):
            self.run_command('finance transactions', {'store': ['a', 'b']})

    def test_timezone_inclusive_business_dates(self):
        r = self.run_command('finance transactions', {'from': '2026-12-01', 'to': '2026-12-01', 'tz': 'Europe/Moscow'})
        self.assertEqual(r['window']['from_inclusive'], '2026-11-30T21:00:00+00:00')
        self.assertEqual(r['window']['to_exclusive'], '2026-12-01T21:00:00+00:00')
        self.assertEqual(len(r['rows']), 1)
        for opts in ({'from': '2026-12-01'}, {'from': '2026-12-02', 'to': '2026-12-01'},
                     {'tz': 'not/a/zone'}, {'as_of': '2026-12-01'}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.run_command('finance transactions', opts)

    def test_missing_and_pagination(self):
        r = self.run_command('finance accruals', data={})
        self.assertEqual(r['status'], 'partial')
        self.assertIn('source_unavailable', r['missing_reasons'])
        env = copy.deepcopy(self.env)
        env['rows'].append(dict(self.transaction, row_id='r2'))
        env['next_cursor'] = 'next'
        env['complete'] = False
        r = self.run_command('finance transactions', {'limit': '1'}, {'finance': {'transactions': env}})
        self.assertEqual(r['status'], 'partial')
        self.assertTrue(r['pagination']['truncated'])
        self.assertIn('more_source_pages', r['missing_reasons'])
        with self.assertRaises(ValueError):
            self.run_command('finance transactions', {'cursor': 'wrong'})
        for key in ('limit', 'max_pages'):
            with self.assertRaises(ValueError):
                self.run_command('finance transactions', {key: '0'}, data={})

    def test_historical_excludes_late_observation_and_future_windows(self):
        r = self.run_command('finance transactions', {'as_of': '2026-12-02T00:00:00Z'})
        self.assertEqual(r['rows'], [])
        self.assertIn('history_unavailable', r['missing_reasons'])
        env = copy.deepcopy(self.env)
        env['rows'][0]['observed_at'] = '2026-12-01T14:00:00Z'
        r = self.run_command('finance transactions', {'as_of': '2026-12-02T00:00:00Z'}, {'finance': {'transactions': env}})
        self.assertIn('future_window', r['missing_reasons'])

    def test_reconcile_components_duplicates_and_differences(self):
        left = copy.deepcopy(self.env)
        left['rows'] += [copy.deepcopy(self.transaction)]  # exact duplicate does not double debit
        right = copy.deepcopy(self.env)
        right['rows'][0]['amount'] = '-9.00'
        opts = {'basis': self.file('basis.json', left), 'statement': self.file('statement.json', right)}
        r = self.run_command('finance reconcile', opts)
        self.assertEqual(r['matches'][0]['difference'], '1.25')
        self.assertEqual(len(r['matches'][0]['basis_rows']), 1)
        self.assertFalse(r['return_quantity_inferred'])
        self.assertEqual(r['status'], 'partial')
        right['rows'][0]['amount'] = '-10.25'
        opts['statement'] = self.file('statement.json', right)
        self.assertEqual(self.run_command('finance reconcile', opts)['status'], 'ok')
        right['rows'] = []
        opts['statement'] = self.file('statement.json', right)
        self.assertIsNone(self.run_command('finance reconcile', opts)['matches'][0]['difference'])
        left['rows'][1]['amount'] = '999'
        opts['basis'] = self.file('basis.json', left)
        with self.assertRaises(ValueError):
            self.run_command('finance reconcile', opts)

    def test_profit_dependency_and_existing_engine_signature(self):
        opts = self.profit_opts()
        r = self.run_command('finance profit', opts)
        self.assertIn('external_profit_engine_unavailable', r['missing_reasons'])
        calls = []
        def analyze(accruals, types):
            calls.append(('analyze', accruals, types))
            return {'original_engine_value': '7.77'}
        def compute(result, costs, *, rub_to_cny):
            calls.append(('compute', result, costs, rub_to_cny))
            return {'existing_profit': Decimal('7.77')}
        configure_adapters(analyze=analyze, compute_profit=compute)
        r = self.run_command('finance profit', opts)
        self.assertEqual([x[0] for x in calls], ['analyze', 'compute'])
        self.assertEqual(calls[-1][-1], Decimal('0.08'))
        self.assertEqual(r['result'], {'existing_profit': '7.77'})
        self.assertFalse(r['net_profit_confirmed'])
        opts['costs'] = self.cost_file(period_end='2026-12-04T00:00:00Z')
        calls.clear()
        r = self.run_command('finance profit', opts)
        self.assertIn('cost_period_mismatch', r['missing_reasons'])
        self.assertEqual(calls, [])

    def test_profit_missing_cost_engine_error_and_bad_fx(self):
        opts = self.profit_opts()
        opts['costs'] = self.cost_file(procurement=None)
        self.assertIn('cost_missing:procurement', self.run_command('finance profit', opts)['missing_reasons'])
        opts = self.profit_opts()
        def fail(*args, **kwargs):
            raise RuntimeError('must not leak engine details')
        configure_adapters(analyze=fail, compute_profit=fail)
        r = self.run_command('finance profit', opts)
        self.assertIn('profit_engine_failed:RuntimeError', r['missing_reasons'])
        self.assertNotIn('must not leak', json.dumps(r))
        opts['fx_source'] = self.file('fx.json', {'rub_to_cny': '-1', 'source': 's', 'method': 'batch', 'observed_at': self.observed})
        with self.assertRaises(ValueError):
            self.run_command('finance profit', opts)

    def test_price_simulate_external_engine_only(self):
        opts = self.pricing_opts()
        self.assertIn('external_pricing_engine_unavailable', self.run_command('price simulate', opts)['missing_reasons'])
        contexts = []
        def pricing(context):
            contexts.append(context)
            return {'unit_contribution': 'engine-owned', 'break_even': None}
        configure_adapters(pricing=pricing)
        r = self.run_command('price simulate', opts)
        self.assertEqual(r['status'], 'ok')
        self.assertEqual(contexts[0]['rates']['category_id'], '1')
        self.assertEqual(r['kind'], 'forecast_not_actual_or_ad_increment')
        for values in ({'return_rate': '1.1'}, {'ad_spend': '-1'}, {'scheme': 'x'}, {'currency': 'CNY'}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.run_command('price simulate', {**opts, **values})
        opts['scenarios'] = self.file('scenarios.json', [{'id': 'base', 'price': '1', 'at': '2027-01-01'}])
        with self.assertRaises(ValueError):
            self.run_command('price simulate', opts)

    def test_read_only_and_files(self):
        for command in COMMANDS:
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.run_command(command, {'apply': True})
        with self.assertRaises(ValueError):
            self.run_command('finance reconcile', {'basis': str(self.root / 'missing'), 'statement': 'missing'})
        with self.assertRaises(ValueError):
            self.run_command('unknown verb')
        with self.assertRaises(ValueError):
            handle('finance balance', {}, {}, {})


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.time = '2026-12-20T10:00:00Z'
        self.row = {'store': 'demo', 'sku': '001', 'offer_id': 'a', 'product_id': '01',
                    'campaign_id': 'c1', 'action_id': 'a1', 'batch': 'b1',
                    'occurred_at': self.time, 'observed_at': self.time}
        self.env = {'rows': [self.row], 'complete': True, 'observed_at': self.time}
        self.data = {'products': copy.deepcopy(self.env), 'history': copy.deepcopy(self.env),
                     'snapshots': {n: copy.deepcopy(self.env) for n in ('ads', 'prices', 'profit', 'promotions', 'changes', 'batches')}}

    def run_inspect(self, verb, opts, data=None):
        return handle('inspect ' + verb, {'store': 'demo', **opts}, {}, self.data if data is None else data)

    def test_five_paths(self):
        examples = [('sku', {'sku': '001', 'include': 'products,history'}, 'product_view'),
                    ('ads', {'campaign_id': 'c1', 'include': 'ads'}, 'advertising_view'),
                    ('promotion', {'action_id': 'a1', 'include': 'promotions,prices,profit'}, 'promotion_view'),
                    ('change', {'as_of': self.time, 'include': 'changes'}, 'change_view'),
                    ('batch', {'batch': 'b1', 'include': 'batches'}, 'batch_view')]
        for verb, opts, key in examples:
            with self.subTest(verb=verb):
                r = self.run_inspect(verb, opts)
                self.assertEqual(r['status'], 'ok')
                self.assertIn(key, r)
                self.assertEqual(r['writes_performed'], 0)
                self.assertFalse(r['collection_performed'])

    def test_only_selected_sources_and_source_isolation(self):
        self.data['snapshots']['ads'] = 'malformed'
        r = self.run_inspect('sku', {'sku': '001', 'include': ['products', 'ads']})
        self.assertEqual(r['sources']['products']['status'], 'ok')
        self.assertEqual(r['sources']['ads']['status'], 'partial')
        self.assertEqual(r['status'], 'partial')
        r = self.run_inspect('sku', {'sku': '001', 'include': 'products'})
        self.assertEqual(r['status'], 'ok')
        self.assertNotIn('ads', r['sources'])

    def test_readback_diff_not_effect(self):
        r = self.data['snapshots']['changes']['rows'][0]
        r.update(before={'title': 'a'}, after={'title': 'b'}, expected={'title': 'b'})
        result = self.run_inspect('change', {'as_of': self.time, 'include': 'changes'})
        comparison = result['change_view']['comparisons'][0]
        self.assertEqual(comparison['changed_fields'][0]['field'], 'title')
        self.assertEqual(comparison['readback'], 'matches_expected')
        self.assertEqual(comparison['business_effect'], 'not_inferred_from_readback')

    def test_historical_missing_is_not_current(self):
        self.data.pop('history')
        r = self.run_inspect('sku', {'sku': '001', 'include': 'history', 'as_of': self.time})
        self.assertEqual(r['sources']['history']['rows'], [])
        self.assertIn('history_unavailable', r['sources']['history']['missing_reasons'])
        self.assertEqual(r['status'], 'partial')

    def test_required_selectors_and_conflicts(self):
        for verb in ('sku', 'ads', 'promotion', 'change', 'batch'):
            with self.subTest(verb=verb), self.assertRaises(ValueError):
                self.run_inspect(verb, {'include': 'products'})
        with self.assertRaises(ValueError):
            self.run_inspect('sku', {'sku': '001', 'include': 'unknown'})
        with self.assertRaises(ValueError):
            self.run_inspect('sku', {'sku': '001', 'offer_id': 'wrong', 'include': 'products'})
        r = self.run_inspect('sku', {'sku': '001', 'offer_id': 'a', 'include': 'products'})
        self.assertEqual(len(r['sources']['products']['rows']), 1)


if __name__ == '__main__':
    unittest.main()
