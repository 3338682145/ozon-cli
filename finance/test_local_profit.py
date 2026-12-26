"""Mock/synthetic J03 regressions. No installed engine or network is used."""
import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from finance import COMMANDS, handle
from finance import local_profit as local


class LocalProfitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        examples = Path(__file__).parent / 'examples'
        def read(name):
            return json.loads((examples / name).read_text(encoding='utf-8'))
        self.data = read('profit-native-fixture.json')
        self.costs = read('profit-native-costs.json')
        self.fx = read('profit-native-fx.json')
        self.opts = {'engine': 'ozon-finance-profit', 'store': 'demo', 'level': 'sku',
                     'sku': '001', 'batch': 'b1', 'scheme': 'fbs',
                     'from': '2026-12-01', 'to': '2026-12-02', 'tz': 'UTC',
                     'as_of': '2026-12-04T00:00:00Z'}

    def run_profit(self):
        for key, value in (('costs', self.costs), ('fx_source', self.fx)):
            p = self.root / (key + '.json')
            p.write_text(json.dumps(value), encoding='utf-8')
            self.opts[key] = str(p)
        return handle('finance profit', self.opts, {}, self.data)

    @unittest.skipUnless(os.environ.get('OZON_FINANCE_PROFIT_FILE'), 'trusted local installation not configured')
    def test_optional_same_period_existing_engine_comparison(self):
        # Opt-in acceptance against the exact pinned local source, never fetch it.
        try:
            analyze, compute = local._load_engine()
        except local.EngineUnavailable as exc:
            self.skipTest(str(exc))
        rows = copy.deepcopy(self.data['finance']['profit_accruals']['rows'])
        rows[0]['observed_at'] = self.data['finance']['profit_accruals']['observed_at']
        rows[0]['total_amount']['amount'] = float(rows[0]['total_amount']['amount'])
        commission = rows[0]['posting']['products'][0]['commission']
        for key in ('sale_amount', 'sale_price', 'sale_commission'):
            commission[key] = float(commission[key])
        native = {k: float(v) for k, v in self.costs['native_costs'].items()}
        original = analyze(rows, copy.deepcopy(self.data['finance']['types']))
        expected = compute(original, native, rub_to_cny=float(self.fx['rub_to_cny']))
        result = self.run_profit()
        self.assertEqual(result['status'], 'ok', result['missing_reasons'])
        self.assertEqual(result['analyzed'], local._output(original))
        self.assertEqual(result['result'], local._output(expected))

    def test_native_shape_and_signatures_no_formula_added(self):
        analyze = mock.Mock(return_value={'existing_analyzed': 900.0})
        compute = mock.Mock(return_value={'existing_profit': 59.0})
        with mock.patch.object(local, '_load_engine', return_value=(analyze, compute)):
            result = self.run_profit()
        self.assertIn('engine', COMMANDS['finance profit']['options'])
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['result'], {'existing_profit': '59.0'})
        self.assertEqual(result['analyzed'], {'existing_analyzed': '900.0'})
        self.assertFalse(result['net_profit_confirmed'])
        rows, types = analyze.call_args.args
        self.assertIsInstance(types, dict)
        self.assertEqual(rows[0]['total_amount'], {'amount': 900.0, 'currency': 'RUB'})
        product = rows[0]['posting']['products'][0]
        self.assertEqual(product['sku'], '001')
        self.assertEqual(product['commission']['sale_amount'], 1000.0)
        self.assertEqual(compute.call_args.args, ({'existing_analyzed': 900.0},
            {'purchase': 10.0, 'domestic_logistics': 2.0, 'labeling': 1.0,
             'tax_pct': 0.0, 'extra_fee_rub': 0.0, 'ads_rub': 0.0}))
        self.assertIs(type(compute.call_args.kwargs['rub_to_cny']), float)
        analyze.assert_called_once()
        compute.assert_called_once()
        # No mutation of the user's fixture/costs.
        self.assertEqual(self.data['finance']['profit_accruals']['rows'][0]['total_amount']['amount'], '900.00')
        self.assertEqual(self.costs['native_costs']['purchase'], '10.00')

    def assert_partial_without_engine(self, reason):
        with mock.patch.object(local, '_load_engine') as load:
            result = self.run_profit()
        load.assert_not_called()
        self.assertEqual(result['status'], 'partial')
        self.assertIsNone(result['result'])
        self.assertTrue(any(reason in r for r in result['missing_reasons']), result)

    def test_each_native_cost_required_and_zero_not_missing(self):
        original = copy.deepcopy(self.costs)
        for key in local.FIELDS:
            with self.subTest(key=key):
                self.costs = copy.deepcopy(original)
                del self.costs['native_costs'][key]
                self.assert_partial_without_engine('cost_missing:' + key)
        self.costs = copy.deepcopy(original)
        self.costs['native_costs'] = dict.fromkeys(local.FIELDS, '0')
        for item in self.costs['supplemental_evidence'].values():
            item['basis'] = 'explicit_zero'
        with mock.patch.object(local, '_load_engine', return_value=(lambda a, t: {}, lambda r, c, **k: c)):
            self.assertEqual(self.run_profit()['status'], 'ok')

    def test_missing_nested_accrual_fields_never_become_zero(self):
        row = self.data['finance']['profit_accruals']['rows'][0]
        del row['posting']['products'][0]['commission']['sale_amount']
        self.assert_partial_without_engine('commission_missing:sale_amount')
        del row['total_amount']
        self.assert_partial_without_engine('total_amount_unavailable')
        row['posting'] = 'normalized-posting-is-not-native'
        self.assert_partial_without_engine('posting_products_unavailable')

    def test_scope_period_and_historical_evidence(self):
        base_cost, base_fx, base_data = copy.deepcopy(self.costs), copy.deepcopy(self.fx), copy.deepcopy(self.data)
        cases = [('cost_store_unproven', 'cost', 'store', 'other'),
                 ('cost_product_unproven', 'cost', 'sku', '1'),
                 ('cost_period_mismatch', 'cost', 'period_end', '2026-12-04T00:00:00Z'),
                 ('cost_history_unavailable', 'cost', 'observed_at', '2026-12-05T00:00:00Z'),
                 ('fx_history_unavailable', 'fx', 'observed_at', '2026-12-05T00:00:00Z'),
                 ('fx_cost_batch_unproven', 'fx', 'batch', 'b2'),
                 ('single_batch_fx_evidence_unavailable', 'fx', 'method', 'transaction')]
        for reason, target, key, value in cases:
            with self.subTest(reason=reason):
                self.costs, self.fx = copy.deepcopy(base_cost), copy.deepcopy(base_fx)
                (self.costs if target == 'cost' else self.fx)[key] = value
                self.assert_partial_without_engine(reason)
        self.costs, self.fx = base_cost, base_fx
        self.opts['to'] = '2026-12-03'
        self.assert_partial_without_engine('requested_period_does_not_match')
        self.opts['to'] = '2026-12-02'
        self.data = base_data
        self.data['finance']['profit_accruals']['observed_at'] = '2026-12-05T00:00:00Z'
        self.assert_partial_without_engine('history_unavailable')

    def test_mixed_sku_and_store_do_not_silently_apportion(self):
        products = self.data['finance']['profit_accruals']['rows'][0]['posting']['products']
        products.append(dict(copy.deepcopy(products[0]), sku='002'))
        self.assert_partial_without_engine('single_sku_scope_unproven')
        self.opts['level'] = 'store'
        del self.opts['sku']
        self.assert_partial_without_engine('single_sku_scope_unproven')

    def test_pagination_missing_types_duplicate_and_empty(self):
        source = self.data['finance']['profit_accruals']
        source['complete'] = False
        self.assert_partial_without_engine('source_incomplete')
        source['complete'] = True
        self.data['finance']['types'] = []
        self.assert_partial_without_engine('accrual_types_unavailable')
        source['rows'].append(copy.deepcopy(source['rows'][0]))
        with self.assertRaises(ValueError):
            self.run_profit()
        source['rows'] = []
        self.assert_partial_without_engine('accruals_unavailable')

    def test_no_double_charge_or_unproven_costs(self):
        self.costs['native_costs']['ads_rub'] = '100'
        self.costs['supplemental_evidence']['ads_rub']['basis'] = 'already_in_accruals'
        with self.assertRaises(ValueError):
            self.run_profit()
        self.costs['native_costs']['ads_rub'] = '0'
        del self.costs['supplemental_evidence']['tax_pct']
        self.assert_partial_without_engine('supplemental_evidence_missing:tax_pct')

    def test_invalid_arguments_and_native_cost_contract(self):
        original = copy.deepcopy(self.costs)
        for key, value in (('tax_pct', '101'), ('purchase', '-1'), ('ads_rub', 'NaN')):
            with self.subTest(key=key):
                self.costs = copy.deepcopy(original)
                self.costs['native_costs'][key] = value
                with self.assertRaises(ValueError):
                    self.run_profit()
        self.costs = {'items': []}
        with self.assertRaises(ValueError):
            self.run_profit()
        self.costs = original
        self.opts['engine'] = 'fixture.py'
        with self.assertRaises(ValueError):
            self.run_profit()
        self.opts['engine'] = 'ozon-finance-profit'
        self.opts['apply'] = True
        with self.assertRaises(ValueError):
            self.run_profit()

    def test_dependency_and_runtime_failures_are_partial(self):
        for error, expected in [(SystemExit('private'), 'engine_dependency_unavailable'),
                                (ImportError('private'), 'engine_dependency_unavailable'),
                                (RuntimeError('private'), 'profit_engine_failed:RuntimeError')]:
            with self.subTest(error=type(error).__name__):
                analyze = mock.Mock(side_effect=error)
                compute = mock.Mock()
                with mock.patch.object(local, '_load_engine', return_value=(analyze, compute)):
                    result = self.run_profit()
                self.assertEqual(result['status'], 'partial')
                self.assertIn(expected, result['missing_reasons'])
                self.assertNotIn('private', json.dumps(result))
                compute.assert_not_called()
        with mock.patch.object(local, '_load_engine', side_effect=local.EngineUnavailable('engine_dependency_unavailable')):
            self.assertIn('engine_dependency_unavailable', self.run_profit()['missing_reasons'])

    def test_engine_prints_and_floats_do_not_break_json(self):
        def analyze(rows, types):
            print('private engine diagnostic')
            return {'sale': 1.0}
        def compute(result, costs, **kwargs):
            print('private compute diagnostic')
            return {'profit': 0.1}
        stdout = io.StringIO()
        with mock.patch.object(local, '_load_engine', return_value=(analyze, compute)), mock.patch('sys.stdout', stdout):
            result = self.run_profit()
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(result['result']['profit'], '0.1')
        json.dumps(result, allow_nan=False)


class EngineLoaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'engine.py'

    def test_constant_and_untrusted_paths(self):
        self.assertEqual(local.ENGINE_SHA256, '4ea01f2b0955fac8658e4ae8af443aa73097720745f69c563fa4bf87560da5f8')
        for value, expected in [(None, 'engine_path_unavailable'), ('relative.py', 'engine_path_not_absolute'),
                                (str(self.path), 'engine_file_unavailable')]:
            with self.subTest(value=value), mock.patch.dict(os.environ, {}, clear=True):
                if value is not None:
                    os.environ['OZON_FINANCE_PROFIT_FILE'] = value
                with self.assertRaisesRegex(local.EngineUnavailable, expected):
                    local._load_engine()

    def test_hash_failure_does_not_execute(self):
        self.path.write_text("raise SystemExit('must not execute')", encoding='utf-8')
        with mock.patch.dict(os.environ, {'OZON_FINANCE_PROFIT_FILE': str(self.path)}):
            with self.assertRaisesRegex(local.EngineUnavailable, 'engine_sha256_mismatch'):
                local._load_engine()

    def test_same_verified_bytes_nonmain_and_two_functions_only(self):
        content = (b"if __name__ == '__main__': raise SystemExit('main forbidden')\n"
                   b"def analyze(rows, types): return {'original': 12.5}\n"
                   b"def compute_profit(result, costs, rub_to_cny=0): return result\n")
        # Test-only hash replacement for synthetic source; production pin unchanged.
        with mock.patch.dict(os.environ, {'OZON_FINANCE_PROFIT_FILE': str(self.path)}), \
             mock.patch.object(local, 'ENGINE_SHA256', hashlib.sha256(content).hexdigest()), \
             mock.patch.object(Path, 'open', return_value=io.BytesIO(content)) as opened:
            analyze, compute = local._load_engine()
        opened.assert_called_once_with('rb')
        result = analyze([], {})
        self.assertEqual(compute(result, {}, rub_to_cny=0.08), {'original': 12.5})

    def test_missing_dependency_systemexit_and_importerror(self):
        for content in (b"raise SystemExit('requests missing')", b"raise ImportError('requests missing')"):
            self.path.write_bytes(content)
            with mock.patch.dict(os.environ, {'OZON_FINANCE_PROFIT_FILE': str(self.path)}), \
                 mock.patch.object(local, 'ENGINE_SHA256', hashlib.sha256(content).hexdigest()):
                with self.assertRaisesRegex(local.EngineUnavailable, 'engine_dependency_unavailable'):
                    local._load_engine()


if __name__ == '__main__':
    unittest.main()
