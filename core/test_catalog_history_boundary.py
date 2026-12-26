"""Catalog history boundary regressions, using synthetic files only."""
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.cli import help_text, load_registry, main


class CatalogHistoryBoundaryTests(unittest.TestCase):
    cutoff = '2026-12-01T00:00:00Z'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fixture = self.write_json('fixture.json', {
            'products': [{'store': 'demo', 'sku': '001', 'offer_id': 'demo-a',
                          'product_id': '101', 'title': 'synthetic', 'rating': '5',
                          'observed_at': '2026-12-21T00:00:00Z'}],
            'history': [{'observed_at': '2026-12-21T00:00:00Z'}]})

    def write_json(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def invoke(self, args, registry=None):
        out, err = io.StringIO(), io.StringIO()
        code = main(args, stdout=out, stderr=err, registry=registry)
        self.assertEqual(err.getvalue(), '')
        return code, json.loads(out.getvalue())

    def assert_blocked(self, code, result):
        self.assertEqual(code, 3, result)
        self.assertEqual(result['status'], 'blocked', result)
        self.assertFalse(result['complete'], result)
        self.assertTrue(result['missing_reasons'], result)
        for item in result['items']:
            self.assertEqual(item['status'], 'blocked', result)
            self.assertNotIn('fields', item)
            self.assertNotIn('after', item)
            self.assertNotIn('items', item)

    def test_real_entry_list_does_not_return_future_snapshot_when_history_empty(self):
        code, result = self.invoke(['product', 'list', '--store', 'demo',
                                    '--fixture', self.fixture, '--as-of', self.cutoff])
        self.assert_blocked(code, result)
        self.assertEqual(result['history_filter']['kept'], 0)
        self.assertNotIn('2026-12-21', json.dumps(result['items']))

    def test_real_entry_current_list_and_rating_remain_available(self):
        for action in ('list', 'rating'):
            with self.subTest(action=action):
                code, result = self.invoke(['product', action, '--store', 'demo',
                                            '--sku', '001', '--fixture', self.fixture])
                self.assertEqual(code, 0, result)
                self.assertTrue(result['complete'], result)
                self.assertEqual(result['status'], 'ok', result)

    def test_every_real_catalog_registration_rejects_global_and_row_cutoffs(self):
        import catalog
        original = catalog.handle
        with patch.object(catalog, 'handle', wraps=original) as handler:
            registry, _ = load_registry(('catalog',))
            self.assertTrue(registry)
            for command, spec in registry.items():
                self.assertEqual(spec['module'], 'catalog')
                for case in ('global', 'row', 'override', 'mixed'):
                    with self.subTest(command=command, case=case):
                        args = command.split() + ['--store', 'demo', '--sku', '001',
                                                  '--fixture', self.fixture]
                        if case in ('global', 'override'):
                            args += ['--as-of', self.cutoff]
                        if case != 'global':
                            rows = ([{}, {'as_of': self.cutoff}] if case == 'mixed'
                                    else [{'as-of': '2026-11-01T00:00:00Z'}])
                            args += ['--input', self.write_json('rows.json', rows)]
                        code, result = self.invoke(args, registry)
                        self.assert_blocked(code, result)
            handler.assert_not_called()

    def test_real_entry_row_override_and_mixed_rows_block_entire_batch(self):
        for rows in ([{'as_of': self.cutoff}], [{}, {'as-of': self.cutoff}]):
            with self.subTest(rows=rows):
                path = self.write_json('rows.json', rows)
                code, result = self.invoke(['product', 'rating', '--store', 'demo',
                                            '--sku', '001', '--fixture', self.fixture,
                                            '--as-of', '2026-10-01T00:00:00Z',
                                            '--input', path])
                self.assert_blocked(code, result)

    def test_real_unsupported_ozondata_cannot_reach_catalog_handler(self):
        import catalog
        with patch.object(catalog, 'handle', wraps=catalog.handle) as handler:
            code, result = self.invoke(['product', 'list', '--store', 'demo',
                                        '--live', 'ozondata', '--as-of', self.cutoff])
        self.assert_blocked(code, result)
        handler.assert_not_called()

    def test_injected_history_adapter_is_not_treated_as_real_catalog(self):
        handler = Mock(return_value={'status': 'ok'})
        collector = Mock(return_value=({'history': [
            {'observed_at': '2026-11-01T00:00:00Z', 'value': 'past'},
            {'observed_at': '2026-12-21T00:00:00Z', 'value': 'future'}]},
            {'source': 'synthetic', 'status': 'ok', 'missing_reasons': [],
             'observed_at': self.cutoff}))
        registry = {'product show': {'id': 'B02', 'mode': 'R', 'help': 'synthetic',
                                     'options': [], 'handle': handler}}
        adapter = types.SimpleNamespace(COMMAND_SET={'product show'}, collect=collector)
        with patch.dict(sys.modules, {'history_reads': adapter}):
            code, result = self.invoke(['product', 'show', '--store', 'demo',
                                        '--sku', '001', '--live', 'ozondata',
                                        '--as-of', self.cutoff], registry)
        self.assertEqual(code, 0, result)
        collector.assert_called_once()
        handler.assert_called_once()
        self.assertEqual(handler.call_args.args[3]['history'], [
            {'observed_at': '2026-11-01T00:00:00Z', 'value': 'past'}])

    def test_help_states_module_wide_history_boundary(self):
        registry, _ = load_registry(('catalog',))
        text = help_text(registry)
        for phrase in ('catalog', '全部命令', '含预览', '行覆盖', '白名单'):
            self.assertIn(phrase, text)


if __name__ == '__main__':
    unittest.main()
