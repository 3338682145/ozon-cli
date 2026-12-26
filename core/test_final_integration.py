"""CLI integration with synthetic adapters; no network or production credentials."""
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli import main


class FinalIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def cli(self, args, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        code = main(args, stdout=out, stderr=err, **kwargs)
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def api_args(self):
        # An explicitly selected temporary Swagger, not the user's installed MCP.
        swagger = self.root / 'data' / 'seller_swagger.json'
        swagger.parent.mkdir(exist_ok=True)
        operations = {
            'ProductAPI_GetProductInfoList': '/v3/product/info/list',
            'ProductAPI_GetProductAttributesV4': '/v4/product/info/attributes',
            'ProductAPI_GetProductInfoStocks': '/v4/product/info/stocks',
            'ProductAPI_GetProductInfoPrices': '/v5/product/info/prices',
            'SellerInfo': '/v1/seller/info',
            'WriteProduct': '/v1/product/import',
        }
        swagger.write_text(json.dumps({'paths': {
            path: {'post': {'operationId': op}} for op, path in operations.items()
        }}), encoding='utf-8')
        return ['api', 'call', '--source', 'mcp', '--store', 'demo',
                '--mcp-root', str(self.root), '--api', 'seller', '--params', '{}']

    def test_api_call_delegates_four_exact_readonly_pairs_without_collect(self):
        calls = []
        def call(store, method, params):
            calls.append((store, method, params))
            return {'items': []}
        adapter = types.SimpleNamespace(call=call, AdapterError=RuntimeError,
            collect=lambda *a: self.fail('api call must never collect product data'))
        args = self.api_args()
        with patch.dict(sys.modules, {'readonly_mcp': adapter}):
            for op in ('ProductAPI_GetProductInfoList', 'ProductAPI_GetProductAttributesV4',
                       'ProductAPI_GetProductInfoStocks', 'ProductAPI_GetProductInfoPrices'):
                code, result = self.cli(args + ['--method', op])
                self.assertEqual(code, 0, result)
                self.assertEqual(result['items'][0]['source'], 'mcp')
                self.assertEqual(calls[-1], ('demo', op, {}))
            self.assertEqual(len(calls), 4)
            for extra in (['--method', 'SellerInfo'], ['--method', 'WriteProduct'],
                          ['--method', 'ProductAPI_GetProductInfoList', '--apply'],
                          ['--method', 'ProductAPI_GetProductInfoList', '--query-params', '{"x":"y"}']):
                code, _ = self.cli(args + extra)
                self.assertIn(code, (2, 3))
            self.assertEqual(len(calls), 4)
            # A safe path with a different reviewed operation ID is not a safe pair.
            swagger = self.root / 'data' / 'seller_swagger.json'
            document = json.loads(swagger.read_text(encoding='utf-8'))
            document['paths']['/v3/product/info/list']['post']['operationId'] = 'ProductAPI_GetProductInfoStocks'
            swagger.write_text(json.dumps(document), encoding='utf-8')
            code, _ = self.cli(args + ['--method', 'POST', '--path', '/v3/product/info/list'])
            self.assertEqual(code, 2)
            self.assertEqual(len(calls), 4)

    def test_api_core_preflight_and_row_options_agree(self):
        args = self.api_args() + ['--method', 'ProductAPI_GetProductInfoList']
        calls = []
        def handle(command, options, row, data):
            self.assertEqual(options['method'], row['method'])
            self.assertEqual(options['store'], row['store'])
            self.assertEqual(options['source'], row['source'])
            calls.append(row)
            return {'status': 'ok'}
        registry = {'api call': {'id': 'A02', 'mode': 'R', 'help': '测试',
                                'options': ['source', 'method', 'params', 'api', 'mcp-root'],
                                'handle': handle}}
        rows = self.root / 'rows.json'
        rows.write_text('[{"method":"row-method"}]', encoding='utf-8')
        code, result = self.cli(args + ['--input', str(rows)], registry=registry)
        self.assertEqual(code, 0, result)
        self.assertEqual(calls[0]['method'], 'row-method')
        calls.clear()
        fixture = self.root / 'fixture.json'
        fixture.write_text('{}', encoding='utf-8')
        for extra in (['--fixture', str(fixture)], ['--as-of', '2026-12-21T10:00:00Z'],
                      ['--include', 'history'], ['--source', 'offline'], ['--store', 'other']):
            code, _ = self.cli(args + extra, registry=registry)
            self.assertEqual(code, 3)
        # A store present only in input is not an explicit CLI authorization.
        rows.write_text('[{"store":"demo"}]', encoding='utf-8')
        no_store = args[:]
        pos = no_store.index('--store')
        del no_store[pos:pos + 2]
        code, _ = self.cli(no_store + ['--input', str(rows)], registry=registry)
        self.assertEqual(code, 3)
        rows.write_text('[{"source":"mcp","store":"demo"}]', encoding='utf-8')
        no_source = args[:]
        pos = no_source.index('--source')
        del no_source[pos:pos + 2]
        code, _ = self.cli(no_source + ['--input', str(rows)], registry=registry)
        self.assertEqual(code, 3)
        self.assertFalse(calls)

    def test_catalog_fixture_preview_simulated_once_and_normalized_verify(self):
        # Real catalog fixture and handler; safety is an explicit test double.
        # This checks orchestration, NOT real safety's credential/journal protocol.
        project = Path(__file__).resolve().parent.parent
        fixture = project / 'catalog' / 'example_fixture.json'
        patch_file = project / 'catalog' / 'example_patch.json'
        self.assertTrue(fixture.is_file())
        self.assertTrue(patch_file.is_file())
        common = ['--store', 'demo', '--fixture', str(fixture)]
        code, detail = self.cli(['product', 'show', *common, '--sku', '001',
                                 '--fields', 'base,attrs,media,prices,stocks'])
        self.assertEqual(code, 4, detail)
        self.assertIn('stocks', json.dumps(detail))
        self.assertIn('Toy', json.dumps(detail))
        plan = self.root / 'preview.json'
        state = self.root / 'state'
        writes, consumed = [], []
        def simulate(command, options, rows, plans, state_dir):
            self.assertEqual(command, 'listing update')
            self.assertEqual(state_dir, state)
            if not options.get('apply'):
                return {'status': 'preview', 'items': plans}
            self.assertTrue(options.get('simulate'))
            self.assertTrue(options.get('confirm_stdin'))
            self.assertEqual(Path(options['plan']), plan)
            token = sys.stdin.readline().strip()
            if token != 'synthetic-approval' or consumed:
                return {'status': 'blocked', 'items': [], 'missing_reasons': ['invalid_or_consumed_test_approval']}
            consumed.append(token)
            writes.extend(p['request'] for p in plans)
            return {'status': 'pending', 'items': [{'status': 'pending', 'task_id': 'task-a'} for p in plans]}
        update = ['listing', 'update', *common, '--offer-id', 'demo-a', '--mode', 'attributes',
                  '--patch', str(patch_file), '--state-dir', str(state)]
        with patch.dict(sys.modules, {'safety': types.SimpleNamespace(run=simulate)}):
            code, _ = self.cli(update + ['--out', str(plan)])
            self.assertEqual(code, 0)
            saved = json.loads(plan.read_text(encoding='utf-8'))
            self.assertEqual(saved['status'], 'preview')
            for key in ('before', 'after', 'impact', 'request'):
                self.assertIn(key, saved['items'][0])
            self.assertFalse(writes)
            apply = update + ['--apply', '--simulate', '--plan', str(plan), '--confirm-stdin']
            with patch('sys.stdin', io.StringIO('synthetic-approval\n')):
                code, receipt = self.cli(apply)
            self.assertEqual(code, 5, receipt)
            self.assertEqual(len(writes), 1)
            with patch('sys.stdin', io.StringIO('synthetic-approval\n')):
                code, _ = self.cli(apply)
            self.assertEqual(code, 3)
            self.assertEqual(len(writes), 1)
            code, verified = self.cli(['listing', 'verify', *common, '--offer-id', 'demo-a',
                                      '--plan', str(plan), '--timeout', '60', '--interval', '10'])
            self.assertEqual(code, 0, verified)
            self.assertIn('normalized', json.dumps(verified))
            self.assertEqual(len(writes), 1)
        self.assertEqual(json.loads(plan.read_text(encoding='utf-8')), saved)


if __name__ == '__main__':
    unittest.main()
