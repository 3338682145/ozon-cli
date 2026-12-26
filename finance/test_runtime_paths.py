"""Synthetic runtime-path regressions; no installed engines or subprocesses."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from finance import local_profit, local_quote


class RuntimePathTests(unittest.TestCase):
    def test_profit_runtime_path_missing_relative_and_invalid(self):
        cases = ((None, 'engine_path_unavailable'),
                 ('relative.py', 'engine_path_not_absolute'),
                 (ValueError('private configuration'), 'engine_path_configuration_invalid'))
        for value, reason in cases:
            with self.subTest(reason=reason):
                kwargs = {'side_effect': value} if isinstance(value, Exception) else {'return_value': value}
                with mock.patch.object(local_profit, 'get_path', **kwargs) as get_path, \
                     mock.patch.object(Path, 'open') as opened:
                    with self.assertRaises(local_profit.EngineUnavailable) as caught:
                        local_profit._load_engine()
                self.assertEqual(str(caught.exception), reason)
                get_path.assert_called_once_with('OZON_FINANCE_PROFIT_FILE', default=None)
                opened.assert_not_called()

    def test_profit_runtime_path_uses_verified_source(self):
        content = (b'def analyze(rows, types): return rows\n'
                   b'def compute_profit(result, costs, **kwargs): return result\n')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'engine.py'
            path.write_bytes(content)
            with mock.patch.object(local_profit, 'get_path', return_value=str(path)) as get_path, \
                 mock.patch.object(local_profit, 'ENGINE_SHA256', hashlib.sha256(content).hexdigest()):
                analyze, compute = local_profit._load_engine()
            self.assertEqual(compute(analyze([{'synthetic': True}], {}), {}), [{'synthetic': True}])
            get_path.assert_called_once_with('OZON_FINANCE_PROFIT_FILE', default=None)

    def test_profit_configuration_error_is_redacted_partial(self):
        examples = Path(__file__).parent / 'examples'
        data = json.loads((examples / 'profit-native-fixture.json').read_text(encoding='utf-8'))
        opts = {'engine': 'ozon-finance-profit', 'store': 'demo', 'level': 'sku',
                'sku': '001', 'batch': 'b1', 'scheme': 'fbs',
                'from': '2026-12-01', 'to': '2026-12-02', 'tz': 'UTC',
                'as_of': '2026-12-04T00:00:00Z',
                'costs': str(examples / 'profit-native-costs.json'),
                'fx_source': str(examples / 'profit-native-fx.json')}
        with mock.patch.object(local_profit, 'get_path', side_effect=ValueError('private configuration')) as get_path:
            result = local_profit.profit(opts, data)
        get_path.assert_called_once_with('OZON_FINANCE_PROFIT_FILE', default=None)
        self.assertEqual(result['status'], 'partial')
        self.assertIsNone(result['result'])
        self.assertIn('engine_path_configuration_invalid', result['missing_reasons'])
        self.assertNotIn('private configuration', json.dumps(result))

    def test_quote_path_failures_do_not_start_worker(self):
        cases = ((None, 'engine_path_unavailable'),
                 ('relative', 'engine_path_not_absolute'),
                 (ValueError('private configuration'), 'engine_path_configuration_invalid'))
        for value, reason in cases:
            with self.subTest(reason=reason):
                kwargs = {'side_effect': value} if isinstance(value, Exception) else {'return_value': value}
                with mock.patch.object(local_quote, '_form', return_value={'source': 'synthetic', 'sku': '001', 'form': {}}), \
                     mock.patch.object(local_quote.impl, '_base', return_value={}), \
                     mock.patch.object(local_quote, 'get_path', **kwargs) as get_path, \
                     mock.patch.object(local_quote.subprocess, 'run') as run:
                    result = local_quote.simulate({})
                get_path.assert_called_once_with('OZON_AGENT_ROOT', default=None)
                run.assert_not_called()
                self.assertEqual(result['status'], 'partial')
                self.assertEqual(result['missing_reasons'], [reason])
                self.assertIsNone(result['result'])
                self.assertNotIn('private configuration', json.dumps(result))

    def test_quote_runtime_path_reaches_existing_worker_protocol(self):
        value = dict(profit='1', margin='1', payout='1', seller_price='1',
                     breakdown={}, scenarios=[{}, {}, {}, {}, {}])
        response = mock.Mock(returncode=0, stdout=json.dumps({'status': 'ok', 'result': value}))
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(local_quote, '_form', return_value={'source': 'synthetic', 'sku': '001', 'form': {}}), \
                 mock.patch.object(local_quote.impl, '_base', return_value={'status': 'ok'}), \
                 mock.patch.object(local_quote, 'get_path', return_value=directory) as get_path, \
                 mock.patch.object(local_quote.subprocess, 'run', return_value=response) as run:
                result = local_quote.simulate({})
            get_path.assert_called_once_with('OZON_AGENT_ROOT', default=None)
            run.assert_called_once()
            payload = json.loads(run.call_args.kwargs['input'])
            self.assertEqual(payload['root'], directory)
            self.assertEqual(payload['pins'], local_quote.PINS)
            self.assertEqual(run.call_args.kwargs['env'], {})
            self.assertEqual(run.call_args.args[0][-1], local_quote.WORKER)
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['result'], value)


if __name__ == '__main__':
    unittest.main()
