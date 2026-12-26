"""Round-two synthetic regressions; adapters and safety are mocked."""
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli import main
from core.test_cli import spec, preview


class RoundTwoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = []

    def file(self, name, data):
        p = self.root / name
        p.write_text(data, encoding='utf-8')
        return str(p)

    def cli(self, command, args, handler=None, mode='R', options=None):
        def read(c, o, r, d):
            self.calls.append((o, r, d))
            return {'status': 'ok'}
        out = io.StringIO()
        code = main([*command.split(), *args], stdout=out, stderr=io.StringIO(),
                    registry={command: spec(handler or read, mode, options)})
        return code, json.loads(out.getvalue())

    def test_cli_store_is_boundary_and_row_store_remains_without_cli(self):
        path = self.file('rows.json', '[{"store":"B","sku":"001"}]')
        code, result = self.cli('product show', ['--store', 'A', '--input', path])
        self.assertEqual(code, 3)
        self.assertEqual(result['items'][0]['status'], 'blocked')
        self.assertFalse(self.calls)
        code, _ = self.cli('product show', ['--input', path])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[0][0]['store'], 'B')
        safety = types.SimpleNamespace(run=lambda *a: self.fail('must not sign'))
        with patch.dict(sys.modules, {'safety': safety}):
            code, _ = self.cli('price set', ['--store', 'A', '--input', path], preview, 'W')
        self.assertEqual(code, 3)

    def test_repeated_ids_zipped_and_effective_options_are_scalar(self):
        code, result = self.cli('product show', ['--store', 'demo', '--sku', '001', '--sku', '002',
                                                '--offer-id', 'a', '--offer-id', 'b'])
        self.assertEqual(code, 0)
        self.assertEqual([(r['sku'], r['offer_id']) for r in result['items']], [('001', 'a'), ('002', 'b')])
        self.assertEqual([o['sku'] for o, _, _ in self.calls], ['001', '002'])
        path = self.file('mixed.csv', 'sku,offer_id,product_id\n001,,\n,a,\n')
        code, _ = self.cli('product show', ['--input', path])
        self.assertEqual(code, 0)
        self.assertNotIn('offer_id', self.calls[-2][1])
        self.assertNotIn('sku', self.calls[-1][1])
        code, _ = self.cli('product show', ['--sku', '001', '--sku', '002', '--offer-id', 'a', '--offer-id', 'b', '--offer-id', 'c'])
        self.assertEqual(code, 2)

    def test_alias_price_conflict_and_warehouse_scope(self):
        fixture = self.file('fixture.json', json.dumps({'products': [{'store': 'demo', 'sku': '001', 'offer_id': 'a', 'product_id': '1'}]}))
        rows = self.file('rows.json', '[{"sku":"001","price":"1"},{"offer_id":"a","price":"2"}]')
        with patch.dict(sys.modules, {'safety': types.SimpleNamespace(run=lambda *a: self.fail('conflict signed'))}):
            code, _ = self.cli('price set', ['--store', 'demo', '--fixture', fixture, '--input', rows], preview, 'W', ['price'])
        self.assertEqual(code, 3)
        rows = self.file('rows.json', '[{"sku":"001","warehouse_id":"w1","quantity":"1"},{"sku":"001","warehouse_id":"w2","quantity":"2"}]')
        calls = []
        def run(c, o, r, p, s):
            calls.append(r)
            return {'status': 'preview', 'items': p}
        with patch.dict(sys.modules, {'safety': types.SimpleNamespace(run=run)}):
            code, _ = self.cli('stock set', ['--store', 'demo', '--fixture', fixture, '--input', rows], preview, 'W', ['warehouse-id', 'quantity'])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls[0]), 2)

    def test_empty_safety_block_preserves_reason_and_items(self):
        safety = types.SimpleNamespace(run=lambda *a: {'status': 'blocked', 'items': [], 'missing_reasons': ['specific_denial']})
        with patch.dict(sys.modules, {'safety': safety}):
            code, result = self.cli('price set', ['--store', 'demo'], preview, 'W')
        self.assertEqual(code, 3)
        self.assertEqual(result['missing_reasons'], ['specific_denial'])
        self.assertEqual(result['items'][0]['missing_reasons'], ['specific_denial'])
        self.assertEqual(result['items'][0]['status'], 'blocked')

    def test_snapshot_history_not_claimed_missing_by_core(self):
        snapshot = self.file('snapshot.json', '{"growth":{"history":{"records":[]}}}')
        code, result = self.cli('ops daily', ['--snapshot', snapshot, '--as-of', '2026-12-21T10:00:00Z', '--include', 'history,keywords'], options=['snapshot'])
        self.assertEqual(code, 0)
        self.assertEqual(result['history_filter']['status'], 'delegated')

    def test_mcp_shapes_and_no_fixture_fallback(self):
        def collect(c, o, r):
            self.assertEqual(c, 'product show')
            self.assertEqual(o['sku'], '001')
            return {'status': 'partial', 'missing_reasons': ['stocks:missing'], 'sources': {'base': {'source': 'mcp'}},
                    'products': [{'store': 'demo', 'sku': '001', 'raw': {'images': ['image'], 'model_info': {'id': 'm'}, 'statuses': {'state': 'ok'}},
                                  'attributes': {'attributes': [{'id': 4191, 'values': [{'value': 'description'}]}]}}]}
        with patch.dict(sys.modules, {'readonly_mcp': types.SimpleNamespace(collect=collect)}):
            code, result = self.cli('product show', ['--store', 'demo', '--sku', '001', '--source', 'mcp'])
        self.assertEqual(code, 4)
        p = self.calls[0][2]['products'][0]
        self.assertEqual(p['media']['images'], ['image'])
        self.assertEqual(p['model_info'], {'id': 'm'})
        self.assertEqual(p['status']['state'], 'ok')
        self.assertIsInstance(p['attributes'], list)
        self.assertEqual(p['attrs']['4191'], ['description'])
        self.assertEqual(result['source']['kind'], 'mcp')
        self.assertEqual(result['items'][0]['missing_reasons'], ['stocks:missing'])

    def test_mcp_batch_preflight_and_sanitized_errors(self):
        rows = self.file('rows.json', '[{"store":"demo","sku":"001"},{"store":"demo","sku":"002","source":"mcp"}]')
        adapter = types.SimpleNamespace(collect=lambda *a: self.fail('preflight must precede collect'))
        fixture = self.file('fixture.json', '{}')
        with patch.dict(sys.modules, {'readonly_mcp': adapter}):
            for extra in (['--input', rows], ['--source', 'mcp', '--store', 'demo', '--fixture', fixture],
                          ['--source', 'mcp', '--store', 'demo', '--store', 'other'],
                          ['--source', 'mcp', '--store', 'demo', '--as-of', '2026-12-21T10:00:00Z']):
                code, _ = self.cli('product show', extra)
                self.assertEqual(code, 3)
            code, _ = self.cli('api call', ['--input', rows], options=['source'])
            self.assertEqual(code, 3)
        def broken(*a):
            raise RuntimeError('SECRET_SYNTHETIC')
        with patch.dict(sys.modules, {'readonly_mcp': types.SimpleNamespace(collect=broken)}):
            code, result = self.cli('product resolve', ['--source', 'mcp', '--store', 'demo', '--sku', '001'])
        self.assertEqual(code, 4)
        self.assertNotIn('SECRET_SYNTHETIC', json.dumps(result))

    def test_out_protects_business_file_options_and_row_files(self):
        for key in ('patch', 'snapshot', 'draft', 'inbound-plan'):
            path = self.file(key + '.json', '{}')
            code, _ = self.cli('product show', ['--' + key, path, '--out', path], options=[key])
            self.assertEqual(code, 2)
            rows = self.file('rows.json', json.dumps([{key: path}]))
            code, _ = self.cli('product show', ['--input', rows, '--out', path], options=[key])
            self.assertEqual(code, 2)
            self.assertEqual(Path(path).read_text(), '{}')
        self.assertFalse(self.calls)
