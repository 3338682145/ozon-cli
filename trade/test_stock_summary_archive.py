"""Synthetic regressions for legacy summary read-only replacement."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trade import COMMANDS, handle
from trade.stock_summary_archive import MAX_BYTES


class StockSummaryArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'summary.json'
        self.data = {'store_name': 'archive-demo', 'legal_name': 'PRIVATE COMPANY',
                     'total_lingerie_skus': 3,
                     'items': [self.item('Z-style-L', 3), self.item('A-style-S', 1),
                               self.item('plain', 2)]}
        self.options = {'store': 'demo', 'archive_kind': 'stock-summary',
                        'archive_store': 'archive-demo', 'snapshot': str(self.path)}
        self.save()

    @staticmethod
    def item(offer, product):
        return {'offer_id': offer, 'product_id': product, 'fbs_present': 3,
                'fbo_present': 5, 'fbs_reserved': 1, 'fbo_reserved': 2,
                'price': 12.50, 'currency': 'RUB', 'person_name': 'PRIVATE PERSON'}

    def save(self):
        self.path.write_text(json.dumps(self.data), encoding='utf-8')

    def read(self, **extra):
        return handle('stock show', {**self.options, **extra}, {}, {})

    def test_registry(self):
        self.assertEqual(COMMANDS['stock show']['mode'], 'R')
        for key in ('archive-kind', 'archive-store', 'snapshot'):
            self.assertIn(key, COMMANDS['stock show']['options'])

    def test_summary_sort_style_and_privacy(self):
        result = self.read()
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(result['complete'])
        self.assertEqual([x['offer_id'] for x in result['records']],
                         ['A-style-S', 'Z-style-L', 'plain'])
        self.assertEqual(result['totals'], {'fbs_present': 9, 'fbo_present': 15,
                                          'fbs_reserved': 3, 'fbo_reserved': 6})
        self.assertEqual(result['by_style']['style']['variants'], 2)
        self.assertEqual(result['by_style']['style']['fbo_present'], 10)
        self.assertEqual(result['by_style']['other']['variants'], 1)
        self.assertEqual(result['records'][0]['currency'], 'RUB')
        text = json.dumps(result)
        for token in ('PRIVATE', 'legal_name', 'person_name', 'sellable', 'archive-demo'):
            self.assertNotIn(token, text)

    def test_source_and_unused_options_rejected(self):
        for key, value in {'live': 'seller', 'fixture': '', 'sku': '001',
                           'warehouse_id': 'w', 'scheme': 'fbo', 'as_of': 'now',
                           'limit': '1', 'cursor': '0', 'include': 'all',
                           'from': '2026-01-01', 'tz': 'UTC', 'apply': False,
                           'input': 'rows.json'}.items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.read(**{key: value})
        with self.assertRaises(ValueError):
            handle('stock show', self.options, {}, {'products': []})

    def test_exact_store_declaration_and_cli_authority(self):
        with self.assertRaises(ValueError):
            self.read(archive_store='Archive-demo')
        with self.assertRaises(ValueError):
            handle('stock show', self.options, {'store': 'another'}, {})
        options = {k: v for k, v in self.options.items() if k != 'archive_store'}
        with self.assertRaises(ValueError):
            handle('stock show', options, {'archive_store': 'archive-demo'}, {})
        with self.assertRaises(ValueError):
            handle('stock history', self.options, {}, {})

    def test_bad_counts_identity_price_and_shape(self):
        original = json.loads(json.dumps(self.data))
        mutations = [lambda d: d['items'][0].pop('fbo_present'),
                     lambda d: d['items'][0].update(fbs_reserved=-1),
                     lambda d: d['items'][0].update(fbs_present=True),
                     lambda d: d['items'][0].update(fbs_present=1.5),
                     lambda d: d['items'][0].update(price=-1),
                     lambda d: d['items'][0].update(product_id=0),
                     lambda d: d['items'][0].update(product_id=1),
                     lambda d: d['items'][0].update(offer_id='plain'),
                     lambda d: d['items'].__setitem__(0, []),
                     lambda d: d.update(items={})]
        for mutation in mutations:
            self.data = json.loads(json.dumps(original))
            mutation(self.data)
            self.save()
            with self.subTest(data=self.data), self.assertRaises(ValueError):
                self.read()

    def test_declared_count_is_not_completeness(self):
        self.data['total_lingerie_skus'] = 9
        self.save()
        self.assertIn('declared_variant_count_mismatch', self.read()['missing_reasons'])
        self.data['items'] = []
        self.data['total_lingerie_skus'] = 0
        self.save()
        self.assertEqual(self.read()['status'], 'partial')

    def test_duplicate_keys_and_nonfinite(self):
        for text in ('{"items":[],"items":[]}', '{"price":NaN}',
                     '{"price":Infinity}', '{"items":[{"x":1,"x":2}]}'):
            self.path.write_text(text, encoding='utf-8')
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.read()

    def test_files_links_size_and_directory(self):
        link = Path(self.temp.name) / 'link.json'
        link.symlink_to(self.path)
        with self.assertRaises(ValueError):
            self.read(snapshot=str(link))
        hard = Path(self.temp.name) / 'hard.json'
        os.link(self.path, hard)
        with self.assertRaises(ValueError):
            self.read(snapshot=str(hard))
        hard.unlink()
        parent_link = Path(self.temp.name) / 'parent-link'
        parent_link.symlink_to(self.temp.name, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.read(snapshot=str(parent_link / 'summary.json'))
        with self.assertRaises(ValueError):
            self.read(snapshot=self.temp.name)
        with self.path.open('wb') as stream:
            stream.truncate(MAX_BYTES + 1)
        with self.assertRaises(ValueError):
            self.read()

    def test_no_product_lookup_or_write_preview(self):
        with patch('trade._product', side_effect=AssertionError('must not resolve live product')):
            result = self.read()
        self.assertNotIn('request', result)
        self.assertNotIn('after', result)


if __name__ == '__main__':
    unittest.main()
