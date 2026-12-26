"""Synthetic CLI regressions; no credentials or real transport."""
import io
import json
import sys
import types
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from core.cli import load_registry, main


class InspectionLiveTests(unittest.TestCase):
    def response(self, failed=False):
        stamp = '2026-01-01T00:00:00Z'
        identity = {'store': 'demo', 'sku': '001', 'product_id': '91', 'offer_id': 'a'}
        source = lambda: {'source': 'mcp', 'status': 'ok', 'observed_at': stamp,
                          'pages': 1, 'completeness': 'requested_objects_only'}
        sources = {n: source() for n in ('base', 'prices', 'stocks')}
        reasons = []
        if failed:
            sources['stocks'] = {'source': 'mcp', 'status': 'partial', 'missing_reason': 'denied'}
            reasons = ['stocks:denied']
        data = {'products': [{**identity, 'title': 'Synthetic', 'raw': {'name': 'Synthetic'}}],
                'prices': [{**identity, 'raw': {'price': {'price': '19.90', 'currency_code': 'RUB'}}}],
                'stocks': [] if failed else [{**identity, 'raw': {'stocks': [{'present': 2, 'reserved': 1}]}}],
                'sources': sources, 'observed_at': stamp, 'missing_reasons': reasons}
        return data, {'source': 'mcp', 'status': 'partial' if failed else 'ok',
                      'observed_at': stamp, 'missing_reasons': reasons}

    def invoke(self, extra=(), response=None, include='products,prices,stocks'):
        registry, _ = load_registry(('finance',))
        collector = Mock(return_value=response or self.response())
        module = types.ModuleType('readonly_mcp')
        module.collect = collector
        stdout, stderr = io.StringIO(), io.StringIO()
        args = ['inspect', 'sku', '--live', 'seller', '--store', 'demo', '--sku', '001',
                '--include', include, *extra]
        with patch.dict(sys.modules, {'readonly_mcp': module}):
            code = main(args, registry=registry, stdout=stdout, stderr=stderr)
        return code, json.loads(stdout.getvalue()), collector

    def test_cli_composition_preserves_raw_and_scope(self):
        code, output, collector = self.invoke()
        self.assertEqual(code, 0)
        collector.assert_called_once_with('product show',
            {'live': 'seller', 'store': 'demo', 'sku': '001', 'fields': 'base,prices,stocks'},
            {'live': 'seller', 'store': 'demo', 'sku': '001', 'fields': 'base,prices,stocks'})
        item = output['items'][0]
        self.assertEqual(item['sources']['prices']['rows'][0]['raw']['price']['price'], '19.90')
        self.assertEqual(item['sources']['stocks']['rows'][0]['sku'], '001')
        self.assertEqual(item['sources']['products']['freshness']['observed_at'], '2026-01-01T00:00:00Z')
        self.assertFalse(item['sources']['stocks']['coverage']['proves_warehouse_sellability'])
        self.assertEqual(item['writes_performed'], 0)

    def test_one_failure_retains_other_sources(self):
        code, output, collector = self.invoke(response=self.response(True))
        self.assertEqual(code, 4)
        self.assertEqual(output['status'], 'partial')
        item = output['items'][0]
        self.assertTrue(item['sources']['products']['rows'])
        self.assertTrue(item['sources']['prices']['rows'])
        self.assertEqual(item['sources']['stocks']['rows'], [])
        collector.assert_called_once()

    def test_only_selected_dependencies(self):
        code, output, collector = self.invoke(include='prices')
        self.assertEqual(code, 0)
        self.assertEqual(collector.call_args.args[1]['fields'], 'base,prices')
        self.assertEqual(set(output['items'][0]['sources']), {'prices'})

    def test_unhandled_options_rejected_before_collection(self):
        for extra in (['--limit', '1'], ['--cursor', 'x'], ['--tz', 'UTC'],
                      ['--offer-id', 'a'], ['--from', '2026-01-01', '--to', '2026-01-01'],
                      ['--sku', '002'], ['--store', 'other'], ['--apply'], ['--simulate']):
            with self.subTest(extra=extra):
                code, output, collector = self.invoke(extra)
                self.assertNotEqual(code, 0)
                collector.assert_not_called()
        for include in ('history', 'products,keywords', 'products,', 'orders'):
            with self.subTest(include=include):
                code, _, collector = self.invoke(include=include)
                self.assertNotEqual(code, 0)
                collector.assert_not_called()

    def test_wrong_store_and_unassociated_rows_never_exposed(self):
        for field, value in (('store', 'other'), ('sku', '002'), ('product_id', '92')):
            response = deepcopy(self.response())
            response[0]['prices'][0][field] = value
            code, output, collector = self.invoke(response=response)
            self.assertEqual(code, 4)
            self.assertEqual(output['items'][0]['sources']['prices']['rows'], [])
            self.assertTrue(output['items'][0]['sources']['products']['rows'])
            collector.assert_called_once()

    def test_adapter_exception_sanitized_no_retry(self):
        registry, _ = load_registry(('finance',))
        module = types.ModuleType('readonly_mcp')
        module.collect = Mock(side_effect=RuntimeError('SECRET'))
        out = io.StringIO()
        with patch.dict(sys.modules, {'readonly_mcp': module}):
            code = main(['inspect', 'sku', '--live', 'seller', '--store', 'demo',
                         '--sku', '001', '--include', 'products'], registry=registry, stdout=out)
        self.assertEqual(code, 6)
        self.assertNotIn('SECRET', out.getvalue())
        module.collect.assert_called_once()


if __name__ == '__main__':
    unittest.main()
