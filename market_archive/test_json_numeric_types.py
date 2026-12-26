"""Synthetic raw-JSON regressions: preserve decimal lexemes and scalar types."""
import json
from pathlib import Path
import tempfile
import unittest

from market_archive import adapt


class JSONNumericTypeTests(unittest.TestCase):
    def read(self, content, kind='seerfar'):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / 'archive.json'
            path.write_text(content, encoding='utf-8')
            command = 'market product' if kind == 'wts' else 'market search'
            selector = {'target_sku': '001'} if kind == 'wts' else {'query': 'toy'}
            return adapt(command, dict(archive_kind=kind, source=kind, store='demo',
                                       snapshot=str(path), **selector))['growth'][command.replace(' ', '_')]

    def seer(self, platform, metric='0.125'):
        return self.read('[{"query":"toy","evidence":[{"raw_fields":'
                         '{"query":"toy","platform":' + platform +
                         ',"count30GrowthRate":' + metric + '}}]}]')

    def test_float_tokens_not_platform_codes(self):
        for token in ('1.0', '1.5', '1e0', '1E+0', '-0.0', '1e400'):
            with self.subTest(token=token), self.assertRaises(ValueError):
                self.seer(token)

    def test_native_strings_remain_labels(self):
        for value in ('001', '1.0', '1.5', '1e0', 'ozon'):
            with self.subTest(value=value):
                raw = self.seer(json.dumps(value))['records'][0]['evidence'][0]['raw_fields']
                self.assertEqual(raw['platform'], value)
                self.assertIs(type(raw['platform']), str)

    def test_metric_precision_and_lexeme_preserved(self):
        for token in ('0.123456789012345678901234567890', '12.300', '1E+30', '-0.0'):
            with self.subTest(token=token):
                env = self.seer('1', token)
                value = env['records'][0]['evidence'][0]['raw_fields']['count30GrowthRate']
                self.assertEqual(value, token)
                self.assertIs(type(value), str)
                json.dumps(env, allow_nan=False)

    def test_wts_amount_precision_and_identifiers(self):
        env = self.read('[{"sku":"001","avgPrice":12.300000000000000000001}]', 'wts')
        self.assertEqual(env['records'][0]['avgPrice'], '12.300000000000000000001')
        for field in ('variantId', 'category1'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.read('[{"sku":"001","' + field + '":1.0}]', 'wts')


if __name__ == '__main__':
    unittest.main()
