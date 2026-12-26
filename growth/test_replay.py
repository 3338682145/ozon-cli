import json
from pathlib import Path
import tempfile
import unittest

from growth import handle


class ReplayBoundaryTests(unittest.TestCase):
    def test_cutoff_ten_days_two_visible_and_keyword_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = json.loads(Path(__file__).with_name('replay_sample.json').read_text(encoding='utf-8'))
            path = Path(tmp) / 'history.json'
            path.write_text(json.dumps(sample), encoding='utf-8')
            row = {'store': 'demo', 'sku': '001', 'from': '2026-12-12', 'to': '2026-12-21',
                   'as_of': '2026-12-21T10:00:00Z', 'tz': 'UTC', 'snapshot': str(path),
                   'include': 'history,keywords'}
            result = handle('ops daily', {}, row, {})
            history, words = result['sources']
            self.assertEqual(history['coverage']['visible_days'], 2)
            self.assertEqual(history['coverage']['expected_days'], 10)
            self.assertEqual(len(words['records']), 1)
            self.assertEqual(words['records'][0]['window_end'], '2026-12-13T00:00:00Z')
            self.assertEqual(result['status'], 'partial')
            self.assertEqual(result['requests_sent'], 0)

    def test_rules_file_is_descriptive_and_malformed_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'rules.json'
            path.write_text('{"stop": false}', encoding='utf-8')
            row = {'store': 'demo', 'campaign_id': 'c01', 'from': '2026-12-20', 'to': '2026-12-20',
                   'baseline_from': '2026-12-19', 'baseline_to': '2026-12-19', 'rules': str(path)}
            result = handle('ads health', {}, row, {})
            self.assertEqual(result['rules'], {'stop': False})
            self.assertEqual(result['requests_sent'], 0)
            path.write_text('[]', encoding='utf-8')
            with self.assertRaises(ValueError):
                handle('ads health', {}, row, {})

    def test_shared_history_array_is_not_claimed_complete(self):
        data = {'history': [{'store': 'demo', 'occurred_at': '2026-12-20T08:00:00Z',
                             'observed_at': '2026-12-20T09:00:00Z', 'fact': 'synthetic'}]}
        result = handle('ops history', {}, {'store': 'demo', 'as_of': '2026-12-21T10:00:00Z'}, data)
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(result['status'], 'partial')
        self.assertIn('source_incomplete', result['missing_reasons'])


if __name__ == '__main__':
    unittest.main()
