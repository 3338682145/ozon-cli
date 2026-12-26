"""Synthetic CLI source-contract regressions. No adapter transport is invoked."""
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.cli import help_text, main


class SourceContractRegressions(unittest.TestCase):
    def setUp(self):
        self.handler = Mock(return_value={'status': 'ok', 'known': 'retained'})
        self.registry = {'product show': {
            'id': 'B02', 'mode': 'R', 'help': '合成',
            'options': ['fields', 'snapshot', 'params-file', 'asset-dir', 'shop-id'],
            'handle': self.handler}}
        self.data = {'products': [{'store': 'demo', 'sku': '001',
                                  'raw': {'statuses': {'state': 'known'}}}],
                     'status': 'ok', 'missing_reasons': [],
                     'observed_at': '2020-01-01T00:00:00Z'}

    def meta(self, status='ok', reasons=None):
        return {'source': 'synthetic', 'status': status,
                'missing_reasons': reasons or [],
                'observed_at': '2020-01-01T00:00:00Z'}

    def invoke(self, extra):
        out, err = io.StringIO(), io.StringIO()
        code = main(['product', 'show', '--store', 'demo', '--sku', '001', *extra],
                    registry=self.registry, stdout=out, stderr=err)
        self.assertEqual(err.getvalue(), '')
        return code, json.loads(out.getvalue())

    def test_legacy_mcp_dict_and_new_tuple_normalized_before_handler(self):
        for response in (self.data, (self.data, self.meta())):
            with self.subTest(tuple_contract=isinstance(response, tuple)):
                collector = Mock(return_value=response)
                with patch.dict(sys.modules, {'readonly_mcp': types.SimpleNamespace(collect=collector)}):
                    code, result = self.invoke(['--source', 'mcp'])
                self.assertEqual(code, 0)
                self.assertEqual(collector.call_count, 1)
                adapted = self.handler.call_args.args[3]
                self.assertEqual(adapted['products'][0]['status'], {'state': 'known'})
                self.assertEqual(result['items'][0]['source']['kind'], 'mcp')
                self.assertNotIn('status', self.data['products'][0])
                if isinstance(response, tuple):
                    self.assertEqual(result['items'][0]['read_meta'], self.meta())

    def test_mcp_partial_metadata_and_legacy_missing_reasons_degrade(self):
        for response in ((self.data, self.meta('partial', ['stocks_unavailable'])),
                         (self.data, self.meta('ok', ['stocks_unavailable'])),
                         {**self.data, 'missing_reasons': ['stocks_unavailable']}):
            with self.subTest(response=response):
                with patch.dict(sys.modules, {'readonly_mcp': types.SimpleNamespace(
                        collect=Mock(return_value=response))}):
                    code, result = self.invoke(['--source', 'mcp'])
                self.assertEqual(code, 4)
                self.assertEqual(result['items'][0]['known'], 'retained')
                self.assertIn('stocks_unavailable', result['items'][0]['missing_reasons'])
                self.assertFalse(result['complete'])

    def test_missing_invalid_empty_or_denied_mcp_never_reaches_handler(self):
        cases = [(None, 4), ((self.data,), 4), ((self.data, {}), 4),
                 ({**self.data, 'products': []}, 4),
                 ((self.data, self.meta('blocked', ['credentials_missing'])), 3),
                 ((self.data, self.meta('failed', ['read_failed'])), 6)]
        for response, expected in cases:
            with self.subTest(response=response):
                with patch.dict(sys.modules, {'readonly_mcp': types.SimpleNamespace(
                        collect=Mock(return_value=response))}):
                    code, result = self.invoke(['--source', 'mcp'])
                self.assertEqual(code, expected)
                self.assertFalse(result['complete'])
        with patch.dict(sys.modules, {'readonly_mcp': None}):
            code, result = self.invoke(['--source', 'mcp'])
        self.assertEqual(code, 4)
        self.assertIn('readonly_mcp_unavailable_or_failed', result['items'][0]['missing_reasons'])
        self.handler.assert_not_called()

    def test_live_rows_cannot_supply_identity_routing_or_offline_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'rows.json'
            cases = [{'source': 'offline'}, {'sku': '002'}, {'offer-id': 'other'},
                     {'product_id': '999'}, {'shop-id': 'other'}, {'fields': 'stocks'},
                     {'params-file': '/never/read.json'}, {'asset-dir': '/never/read'},
                     {'snapshot': '/never/read.json'}, {'as-of': '2020-01-01T00:00:00Z'}]
            for row in cases:
                with self.subTest(row=row):
                    path.write_text(json.dumps([row]), encoding='utf-8')
                    with patch('core.cli.importlib.import_module') as importer:
                        code, _ = self.invoke(['--live', 'seller', '--input', str(path)])
                    self.assertEqual(code, 3)
                    importer.assert_not_called()
        self.handler.assert_not_called()

    def test_live_cli_offline_paths_block_before_import(self):
        for name in ('params-file', 'snapshot', 'asset-dir', 'plan'):
            with self.subTest(name=name):
                with patch('core.cli.importlib.import_module') as importer:
                    code, _ = self.invoke(['--live', 'seller', '--' + name, '/never/read'])
                self.assertEqual(code, 3)
                importer.assert_not_called()
        self.handler.assert_not_called()

    def test_live_matching_single_input_retains_cli_identity(self):
        collector = Mock(return_value=(self.data, self.meta()))
        module = types.SimpleNamespace(COMMAND_SET={'product show'}, collect=collector)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'rows.json'
            path.write_text('[{"row_id":"same","sku":"001","store":"demo"}]', encoding='utf-8')
            with patch.dict(sys.modules, {'catalog_reads': module}):
                code, result = self.invoke(['--live', 'seller', '--input', str(path)])
        self.assertEqual(code, 0)
        self.assertEqual(result['items'][0]['row_id'], 'same')
        self.assertEqual(collector.call_count, 1)

    def test_history_cutoff_does_not_relax_empty_data_guard(self):
        cases = [({'history': []}, 3, 'no_usable_read_data'),
                 ({}, 3, 'no_usable_read_data'),
                 ({'history': [{'observed_at': '2020-02-01T00:00:00Z'}]},
                  4, 'history_unavailable'),
                 ({'history': [{'observed_at': '2019-01-01T00:00:00Z',
                                'window_end': '2020-02-01T00:00:00Z', 'value': 'future'}]},
                  4, 'history_unavailable')]
        for data, expected, reason in cases:
            with self.subTest(data=data):
                self.handler.reset_mock()
                collector = Mock(return_value=(data, self.meta()))
                module = types.SimpleNamespace(COMMAND_SET={'product show'}, collect=collector)
                with patch.dict(sys.modules, {'history_reads': module}):
                    code, result = self.invoke(['--live', 'ozondata', '--as-of', '2020-01-01T00:00:00Z'])
                self.assertEqual(code, expected)
                self.assertIn(reason, result['items'][0]['missing_reasons'])
                if expected == 4:
                    self.assertEqual(self.handler.call_args.args[3]['history'], [])
                else:
                    self.handler.assert_not_called()

    def test_help_describes_live_and_no_production_writes(self):
        text = help_text(self.registry)
        self.assertIn('显式只读适配', text)
        self.assertIn('无生产写入入口', text)
        self.assertIn('--source mcp', text)
        self.assertIn('input 单行仅可重复相同参数', text)
        self.assertNotIn('无生产传输', text)


if __name__ == '__main__':
    unittest.main()
