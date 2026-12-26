"""Synthetic archive regressions; no transport or real business data."""
import json
from pathlib import Path
import tempfile
import unittest

from market_archive import adapt


class SeerfarPlatformTests(unittest.TestCase):
    def archive(self, platform):
        item = {'query': 'toy', 'evidence': [{
            'row_index': 0, 'queried_at_utc': '2026-12-20T10:00:00Z',
            'source_file': '/NOT/READ',
            'raw_fields': {'query': 'toy', 'platform': platform,
                           'searchVolume': 120, 'competingProducts': 70,
                           'count30GrowthRate': 0.125, 'absoluteRelevancy': None,
                           'natural_rank': 1, 'token': 'DO_NOT_EXPORT'}}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / 'archive.json'
            path.write_text(json.dumps([item]), encoding='utf-8')
            return adapt('market search', dict(
                archive_kind='seerfar', source='seerfar', store='demo',
                query='toy', snapshot=str(path)))['growth']['market_search']

    def test_integer_codes_are_preserved_not_ranked(self):
        for code in (0, 1, 2, -1):
            with self.subTest(code=code):
                env = self.archive(code)
                record = env['records'][0]
                raw = record['evidence'][0]['raw_fields']
                self.assertEqual(raw['platform'], code)
                self.assertIs(type(raw['platform']), int)
                self.assertEqual(raw['searchVolume'], 120)
                self.assertEqual(raw['competingProducts'], 70)
                # JSON fractional metrics retain their original decimal text.
                self.assertEqual(raw['count30GrowthRate'], '0.125')
                self.assertIsNone(raw['absoluteRelevancy'])
                self.assertEqual(set(raw), {'query', 'platform', 'searchVolume',
                                           'competingProducts', 'count30GrowthRate',
                                           'absoluteRelevancy'})
                self.assertEqual(record['rank_type'], 'unknown')
                self.assertEqual(record['placement'], 'unknown')
                self.assertFalse(record['own_store'])
                self.assertFalse(env['complete'])
                self.assertIn('metric_missing', env['missing_reasons'])
                self.assertNotIn('DO_NOT_EXPORT', json.dumps(env))
                self.assertNotIn('/NOT/READ', json.dumps(env))

    def test_legacy_string_and_null_platforms(self):
        for value in ('ozon', '001', None):
            with self.subTest(value=value):
                raw = self.archive(value)['records'][0]['evidence'][0]['raw_fields']
                self.assertEqual(raw['platform'], value)

    def test_non_integer_codes_and_unsafe_text_rejected(self):
        for value in (True, False, 1.0, 1.5, {}, [], 'https://private.invalid',
                      '/private/path', 'bad\nlabel'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.archive(value)


if __name__ == '__main__':
    unittest.main()
