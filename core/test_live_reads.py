"""Synthetic CLI regressions; no network, credentials or installed adapters needed."""
import io
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.cli import main, parse, UsageError
from core.live_reads import ADAPTERS


class LiveReadsTests(unittest.TestCase):
    def setUp(self):
        self.handler = Mock(return_value={'status': 'ok', 'known': 'retained'})
        self.registry = {'product show': {'id': 'B02', 'mode': 'R', 'help': '合成',
                                         'options': [], 'handle': self.handler}}
        self.collector = Mock(return_value=({'products': [{'store': 'demo', 'sku': '001'}]},
                                           self.meta()))
        self.modules = {'catalog_reads': types.SimpleNamespace(
            COMMAND_SET={'product show'}, collect=self.collector)}
        self.imports = []

    def meta(self, status='ok'):
        return {'source': 'synthetic:catalog', 'status': status,
                'missing_reasons': ['truncated'] if status == 'partial' else [],
                'observed_at': '2020-01-01T00:00:00Z', 'pages': 1}

    def invoke(self, extra=(), mode='R', base=True):
        self.registry['product show']['mode'] = mode
        def importer(name):
            self.imports.append(name)
            if name in self.modules:
                return self.modules[name]
            raise ModuleNotFoundError(name)
        args = ['product', 'show']
        if base:
            args += ['--store', 'demo', '--sku', '001', '--live', 'seller']
        out, err = io.StringIO(), io.StringIO()
        with patch('core.cli.importlib.import_module', side_effect=importer):
            code = main(args + list(extra), registry=self.registry, stdout=out, stderr=err)
        return code, json.loads(out.getvalue())

    def test_success_exact_data_and_metadata(self):
        code, result = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(result['items'][0]['read_meta'], self.meta())
        self.assertEqual(result['source']['kind'], 'seller')
        self.assertEqual(self.collector.call_count, 1)
        self.assertEqual(self.handler.call_args.args[3], self.collector.return_value[0])
        self.assertEqual(result['items'][0]['sku'], '001')

    def test_partial_not_promoted_and_known_data_retained(self):
        self.collector.return_value = ({'products': [{'sku': '001'}]}, self.meta('partial'))
        code, result = self.invoke()
        self.assertEqual(code, 4)
        self.assertEqual(result['items'][0]['known'], 'retained')
        self.assertIn('truncated', result['items'][0]['missing_reasons'])
        self.assertFalse(result['complete'])

    def test_empty_tables_and_blocked_never_reach_handler(self):
        for data, status in [({}, 'ok'), ({'products': []}, 'ok'),
                             ({'products': []}, 'partial'), ({}, 'blocked')]:
            with self.subTest(data=data, status=status):
                self.collector.return_value = (data, self.meta(status))
                code, result = self.invoke()
                self.assertEqual(code, 3)
                self.assertEqual(result['items'][0]['status'], 'blocked')
        self.handler.assert_not_called()

    def test_failed_and_exception_are_sanitized(self):
        self.collector.return_value = ({}, self.meta('failed'))
        code, result = self.invoke()
        self.assertEqual(code, 6)
        self.assertIn('read_meta', result['items'][0])
        self.collector.side_effect = RuntimeError('SECRET buyer@example.invalid')
        code, result = self.invoke()
        self.assertEqual(code, 6)
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertNotIn('buyer@', json.dumps(result))
        self.handler.assert_not_called()

    def test_missing_packages_skipped_and_command_set_required(self):
        self.modules.clear()
        code, result = self.invoke()
        self.assertEqual(code, 3)
        self.assertEqual(self.imports, list(ADAPTERS['seller']))
        self.imports.clear()
        self.modules['catalog_reads'] = types.SimpleNamespace(
            COMMAND_SET={'other read'}, collect=self.collector)
        self.modules['trade_reads'] = types.SimpleNamespace(
            COMMAND_SET={'product show'}, collect=self.collector)
        code, result = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(self.imports, ['catalog_reads', 'trade_reads'])
        self.assertEqual(self.collector.call_count, 1)

    def test_guards_before_any_adapter_import(self):
        for extra, mode in [(['--source', 'mcp'], 'R'), (['--apply'], 'R'),
                            (['--simulate'], 'R'), ([], 'W'), ([], 'P'),
                            (['--as-of', '2020-01-01T00:00:00Z'], 'R'),
                            (['--store', 'other'], 'R'), (['--sku', '002'], 'R'),
                            (['--from', '9999-01-01', '--to', '9999-01-02'], 'R')]:
            with self.subTest(extra=extra, mode=mode):
                self.imports.clear()
                code, result = self.invoke(extra, mode)
                self.assertEqual(code, 3)
                self.assertFalse(self.imports)
        self.collector.assert_not_called()
        self.handler.assert_not_called()

    def test_fixture_and_row_source_mixing_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'fixture.json'
            fixture.write_text('{}', encoding='utf-8')
            code, _ = self.invoke(['--fixture', str(fixture)])
            self.assertEqual(code, 3)
            rows = Path(directory) / 'rows.json'
            for value in ([{'source': 'mcp'}], [{'sku': '001'}, {'sku': '001'}]):
                rows.write_text(json.dumps(value), encoding='utf-8')
                code, _ = self.invoke(['--input', str(rows)])
                self.assertEqual(code, 3)
            rows.write_text('[{"live":"seller"}]', encoding='utf-8')
            code, _ = self.invoke(['--input', str(rows)])
            self.assertEqual(code, 2)
        self.assertFalse(self.imports)

    def test_ozondata_requires_cutoff_and_filters_future_records(self):
        self.modules = {'history_reads': types.SimpleNamespace(
            COMMAND_SET={'product show'}, collect=self.collector)}
        args = ['--store', 'demo', '--sku', '001', '--live', 'ozondata']
        code, _ = self.invoke(args, base=False)
        self.assertEqual(code, 3)
        self.assertFalse(self.imports)
        self.collector.return_value = ({'history': [
            {'observed_at': '2019-12-01T00:00:00Z', 'value': 'known'},
            {'observed_at': '2020-02-01T00:00:00Z', 'value': 'future'}]}, self.meta())
        code, result = self.invoke(args + ['--as-of', '2020-01-01T00:00:00Z',
                                         '--from', '2019-12-01', '--to', '2019-12-31'], base=False)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.handler.call_args.args[3]['history']), 1)
        self.assertEqual(self.imports, ['history_reads'])
        self.collector.return_value = ({'history': [
            {'observed_at': '2020-02-01T00:00:00Z'}]}, self.meta())
        code, result = self.invoke(args + ['--as-of', '2020-01-01T00:00:00Z'], base=False)
        self.assertEqual(code, 4)
        self.assertIn('history_unavailable', result['items'][0]['missing_reasons'])

    def test_performance_and_unknown_provider(self):
        self.modules = {'ad_reads': types.SimpleNamespace(
            COMMAND_SET={'product show'}, collect=self.collector)}
        code, _ = self.invoke(['--store', 'demo', '--live', 'performance'], base=False)
        self.assertEqual(code, 0)
        self.assertEqual(self.imports, ['ad_reads'])
        self.imports.clear()
        code, _ = self.invoke(['--store', 'demo', '--live', 'arbitrary_module'], base=False)
        self.assertEqual(code, 3)
        self.assertFalse(self.imports)

    def test_bad_contract_no_handler_and_repeated_live_is_usage_error(self):
        for meta in ({}, {**self.meta(), 'observed_at': 'not-a-time'},
                     {**self.meta(), 'missing_reasons': 'wrong'}):
            self.collector.return_value = ({'products': [{}]}, meta)
            code, result = self.invoke()
            self.assertEqual(code, 6)
            self.assertIn('read_meta', result['items'][0])
        self.handler.assert_not_called()
        with self.assertRaises(UsageError):
            parse(['product', 'show', '--live', 'seller', '--live', 'seller'], self.registry)


if __name__ == '__main__':
    unittest.main()
