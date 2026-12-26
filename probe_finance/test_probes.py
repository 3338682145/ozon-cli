"""Synthetic regression assertions only; no engine execution or network access."""
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch

from probe_finance import _check, _engine_options, _options, _samples, main


class ProbeRegressionTests(unittest.TestCase):
    def test_profit_opt_in_matches_j03(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(_engine_options('finance profit'))
        with patch.dict(os.environ, {'OZON_FINANCE_PROFIT_FILE': '/synthetic/audited.py'}, clear=True):
            opts = _engine_options('finance profit')
        self.assertEqual(opts[opts.index('--engine') + 1], 'ozon-finance-profit')
        self.assertEqual(opts[opts.index('--to') + 1], '2026-12-02')
        self.assertTrue(opts[opts.index('--fixture') + 1].endswith('profit-native-fixture.json'))
        self.assertNotIn('--apply', opts)

    def test_price_requires_explicit_known_engine(self):
        for env in ({}, {'OZON_PROBE_PRICE_ENGINE': 'unknown'}):
            with patch.dict(os.environ, env, clear=True):
                self.assertIsNone(_engine_options('price simulate'))
        with patch.dict(os.environ, {'OZON_PROBE_PRICE_ENGINE': 'ozon-agent'}, clear=True):
            opts = _engine_options('price simulate')
        self.assertEqual(opts[:4], ['--engine', 'ozon-agent', '--sku', '001'])
        self.assertTrue(opts[-1].endswith('/finance/examples/quote.json'))
        self.assertNotIn('--apply', opts)

    def test_profit_numeric_business_result_required(self):
        item = {'status': 'ok', 'result': {'summary': {'net_profit_cny': '7.25'}},
                'analyzed': {'sales': '100'}, 'net_profit_confirmed': False}
        self.assertTrue(_check('finance profit', item, engine=True)[0])
        for value in ('NaN', None, True):
            bad = copy.deepcopy(item)
            bad['result']['summary']['net_profit_cny'] = value
            with self.assertRaises(AssertionError):
                _check('finance profit', bad, engine=True)
        item['net_profit_confirmed'] = True
        with self.assertRaises(AssertionError):
            _check('finance profit', item, engine=True)

    def test_nested_pricing_outputs_and_missing_results(self):
        result = {'native': {'profit': '381.0',
                             'scenarios': [dict(price='800.0', profit='226.8', margin='28.35')
                                           for _ in range(5)]}}
        item = {'status': 'ok', 'maturity': 'estimate', 'result': result}
        self.assertTrue(_check('price simulate', item, engine=True)[0])
        flat = dict(item, result=copy.deepcopy(result['native']))
        self.assertTrue(_check('price simulate', flat, engine=True)[0])
        for maturity in (None, 'actual'):
            with self.assertRaises(AssertionError):
                _check('price simulate', dict(item, maturity=maturity), engine=True)
        for field in ('price', 'profit', 'margin'):
            for value in ('NaN', 'Infinity', None, True, 'not numeric'):
                bad = copy.deepcopy(item)
                bad['result']['native']['scenarios'][4][field] = value
                with self.assertRaises(AssertionError):
                    _check('price simulate', bad, engine=True)
            bad = copy.deepcopy(item)
            del bad['result']['native']['scenarios'][4][field]
            with self.assertRaises(AssertionError):
                _check('price simulate', bad, engine=True)
            bad = copy.deepcopy(item)
            bad['result']['native']['scenarios'][0][field] = '0'
            with self.assertRaises(AssertionError):
                _check('price simulate', bad, engine=True)
        for value in ('380.0', 'NaN', None, True):
            bad = copy.deepcopy(item)
            bad['result']['native']['profit'] = value
            with self.assertRaises(AssertionError):
                _check('price simulate', bad, engine=True)
        result['native']['scenarios'].pop()
        with self.assertRaises(AssertionError):
            _check('price simulate', item, engine=True)
        self.assertFalse(_check('price simulate', {'status': 'partial', 'result': None,
                         'missing_reasons': ['engine_dependency_unavailable']}, engine=True)[0])
        with self.assertRaises(AssertionError):
            _check('price simulate', {'status': 'ok', 'result': {'scenarios': [{}] * 5}}, engine=True)

    def test_jsonl_has_exactly_five_keys(self):
        def fake_cli(args, stdout, stderr):
            json.dump({'status': 'ok', 'items': [{}]}, stdout)
            return 0
        for raises in (False, True):
            stream = io.StringIO()
            with patch('finance.COMMANDS', {'price simulate': {}}), \
                 patch('core.cli.main', side_effect=fake_cli), \
                 patch('probe_finance._engine_options', return_value=None), \
                 patch('probe_finance._check', side_effect=AssertionError('synthetic') if raises else None,
                       return_value=(True, 'synthetic check', '')), redirect_stdout(stream):
                code = main()
            lines = stream.getvalue().splitlines()
            self.assertEqual(len(lines), 1)
            record = json.loads(lines[0])
            self.assertEqual(set(record), {'command', 'status', 'check', 'reason', 'verified'})
            self.assertEqual(record['verified'], not raises)
            self.assertEqual(code, 1 if raises else 0)

    def test_sku_list_completeness_gap_is_not_a_pass(self):
        from finance.inspection import handle
        item = handle('inspect sku', {'store': 'demo', 'sku': '001', 'include': 'products'},
                      _samples()['fixture'])
        verified, check, reason = _check('inspect sku', item, sku_complete=False)
        self.assertFalse(verified)
        self.assertIn('source_completeness_unknown', reason)
        self.assertIn('001', item['product_view']['identifiers']['sku'])
        bad = copy.deepcopy(item)
        bad['status'] = 'ok'
        with self.assertRaises(AssertionError):
            _check('inspect sku', bad, sku_complete=False)

    def test_products_snapshot_through_load_fixture_and_real_cli(self):
        from core.cli import load_fixture, load_registry, main as cli_main
        registry, gaps = load_registry(('finance',))
        self.assertEqual(gaps, {})
        samples = _samples()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for key, expected_status, expected_code in (
                    ('fixture-products', 'ok', 0), ('fixture', 'partial', 4)):
                fixture = root / (key + '.json')
                fixture.write_text(json.dumps(samples[key], ensure_ascii=False), encoding='utf-8')
                # core accepts a top-level object without coercing nested products.
                self.assertEqual(load_fixture(str(fixture)), samples[key])
                out, err = io.StringIO(), io.StringIO()
                args = ['inspect', 'sku', '--store', 'demo', '--fixture', str(fixture),
                        '--state-dir', str(root / 'state')] + _options('inspect sku', {})
                code = cli_main(args, stdout=out, stderr=err, registry=registry)
                self.assertEqual(code, expected_code, err.getvalue())
                result = json.loads(out.getvalue())
                self.assertEqual(result['status'], expected_status)
                self.assertEqual(len(result['items']), 1)
                verified, _, reason = _check('inspect sku', result['items'][0],
                                             sku_complete=key == 'fixture-products')
                self.assertEqual(verified, key == 'fixture-products')
                if not verified:
                    self.assertIn('source_completeness_unknown', reason)
            self.assertFalse((root / 'state').exists())

    def test_snapshot_assertions_reject_corrupted_business_results(self):
        from finance import handle
        opts = dict(store='demo', sku='001', offer_id='demo-a', product_id='0007', include='products')
        item = handle('inspect sku', opts, {}, _samples()['fixture-products'])
        self.assertTrue(_check('inspect sku', item)[0])
        mutations = [
            lambda x: x['selected_sources'].append('prices'),
            lambda x: x['product_view']['identifiers'].update(product_id='7'),
            lambda x: x['product_view']['facts_by_source']['products'][0].update(title='错误标题'),
            lambda x: x['product_view']['facts_by_source']['products'][0].update(stock=0),
            lambda x: x['product_view'].update(missing_values_imputed=True),
            lambda x: x['sources']['products'].update(completeness='partial'),
            lambda x: x['sources']['products']['source'].update(key='prices'),
        ]
        for mutate in mutations:
            bad = copy.deepcopy(item)
            mutate(bad)
            with self.assertRaises(AssertionError):
                _check('inspect sku', bad)
        bad_opts = dict(opts, product_id='7')
        with self.assertRaises(ValueError):
            handle('inspect sku', bad_opts, {}, _samples()['fixture-products'])

    def test_main_selects_complete_products_fixture(self):
        from core.cli import main as cli_main
        def local_cli(args, stdout, stderr):
            fixture = Path(args[args.index('--fixture') + 1])
            self.assertEqual(fixture.name, 'fixture-products.json')
            self.assertIs(json.loads(fixture.read_text(encoding='utf-8'))['products']['complete'], True)
            return cli_main(args, stdout=stdout, stderr=stderr)
        stream = io.StringIO()
        with patch('finance.COMMANDS', {'inspect sku': __import__('finance').COMMANDS['inspect sku']}), \
             patch('core.cli.main', side_effect=local_cli), \
             patch('probe_finance._engine_options', return_value=None), redirect_stdout(stream):
            code = main()
        self.assertEqual(code, 0)
        record = json.loads(stream.getvalue())
        self.assertEqual(set(record), {'command', 'status', 'check', 'reason', 'verified'})
        self.assertTrue(record['verified'])
        self.assertEqual(record['status'], 'ok')


if __name__ == '__main__':
    unittest.main()
