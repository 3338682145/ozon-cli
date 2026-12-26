"""Synthetic real-shape regressions. Never invokes the source CLI or network."""
from copy import deepcopy
import os
import tempfile
import unittest
from unittest.mock import patch

from history_reads import collect
from history_reads import reader


class RealSchemaTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(store='demo', sku='001', **{
            'from': '2020-12-12', 'to': '2020-12-21', 'tz': 'UTC',
            'as_of': '2020-12-21T10:00:00Z', 'include': 'history,keywords'})
        self.obj = {
            'query': {'store': 'demo', 'sku': '001', 'from': '2020-12-12',
                      'to': '2020-12-21', 'format': 'json',
                      'asOf': {'value': self.row['as_of'], 'raw': self.row['as_of']}},
            'sources': [{'businessDate': '2020-12-20',
                         'observedAt': ['2020-12-21T01:00:00Z', '2020-12-24T01:00:00Z']}],
            'daily': [], 'coverage': {'complete': False},
            'keywords': {'present': True, 'window': {'from': '2020-12-06', 'to': '2020-12-12'},
                         'observedAt': '2020-12-13T01:00:00Z', 'rowCount': 1,
                         'rows': [{'query': 'demo word', 'position': 2.5, 'orders': '1.25',
                                   'viewConversion': '0.75%', 'gmv': '10.05'}]}}
        for day in ('2020-12-12', '2020-12-20'):
            self.obj['daily'].append({
                'date': day, 'businessDate': '2020-12-20', 'present': True,
                'businessWindow': {'from': '2020-12-12', 'to': '2020-12-20'},
                'source': {'observedAt': '2020-12-21T01:00:00Z', 'path': '/private/not-for-output'},
                'orders': '0', 'revenue': '123.45', 'currency': 'RUB'})
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'OZON_DATA_HOME': self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def read(self, obj=None, **changes):
        with patch.object(reader, '_execute', return_value=deepcopy(self.obj if obj is None else obj)) as execute:
            result = collect('ops history', {}, dict(self.row, **changes))
            execute.assert_called_once()
            return result

    def test_real_shape_two_days_same_batch_and_decimal_keyword(self):
        data, meta = self.read()
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['coverage']['presentDays'], 2)
        self.assertEqual(len(meta['coverage']['missingDays']), 8)
        records = data['growth']['history']['records']
        self.assertEqual([r['date'] for r in records], ['2020-12-12', '2020-12-20'])
        self.assertEqual(records[0]['businessDate'], '2020-12-20')
        self.assertEqual(records[0]['businessWindow'], self.obj['daily'][0]['businessWindow'])
        self.assertEqual(records[0]['window_end'], '2020-12-21T00:00:00+00:00')
        self.assertEqual(records[0]['revenue'], '123.45')
        self.assertNotIn('/private', str(data))
        word = data['growth']['keywords']['records'][0]
        self.assertEqual(word['position'], 2.5)
        self.assertEqual(word['orders'], '1.25')
        self.assertEqual(word['viewConversion'], '0.75%')
        self.assertEqual(meta['keyword_window']['to'], '2020-12-13T00:00:00+00:00')
        self.assertIn('keyword_window_mismatch', meta['missing_reasons'])

    def test_selected_history_observation_not_unselected_backfill(self):
        item = self.obj['daily'][0]
        item['source']['observedAt'] = '2020-12-24T01:00:00Z'
        item['orders'] = '99'
        item['history'] = [
            {'selected': False, 'orders': '99', 'source': item['source']},
            {'selected': True, 'orders': '2',
             'source': {'observedAt': '2020-12-21T02:00:00Z'}}]
        data, meta = self.read()
        record = data['growth']['history']['records'][0]
        self.assertEqual(record['orders'], '2')
        self.assertEqual(record['observed_at'], '2020-12-21T02:00:00+00:00')
        self.assertNotIn('history_events_schema_unavailable', meta['missing_reasons'])

    def test_selected_version_timestamp_overrides_inherited_source(self):
        self.obj['daily'][0]['source']['observedAt'] = '2020-12-24T00:00:00Z'
        self.obj['daily'][0]['history'] = [
            {'selected': True, 'observedAt': '2020-12-21T02:00:00Z'}]
        data, meta = self.read()
        self.assertEqual(meta['coverage']['presentDays'], 2)
        self.assertEqual(data['growth']['history']['records'][0]['observed_at'],
                         '2020-12-21T02:00:00+00:00')

    def test_selected_future_version_is_excluded_not_replaced_by_old(self):
        self.obj['daily'][0]['history'] = [
            {'selected': True, 'source': {'observedAt': '2020-12-24T00:00:00Z'}},
            {'selected': False, 'source': {'observedAt': '2020-12-13T00:00:00Z'}}]
        data, meta = self.read()
        self.assertEqual(meta['coverage']['presentDays'], 1)
        self.assertEqual(data['growth']['history']['records'][0]['date'], '2020-12-20')
        self.assertIn('future_or_backfilled_daily_excluded', meta['missing_reasons'])

    def test_array_fallback_uses_all_observations(self):
        for item in self.obj['daily']:
            item.pop('source')
        data, meta = self.read()
        self.assertEqual(meta['coverage']['presentDays'], 0)
        self.assertEqual(data['growth']['history']['records'], [])
        self.assertIn('future_or_backfilled_daily_excluded', meta['missing_reasons'])
        self.obj['sources'][0]['observedAt'].pop()
        _, meta = self.read()
        self.assertEqual(meta['coverage']['presentDays'], 2)

    def test_future_batch_and_noncontaining_window_are_excluded(self):
        self.obj['daily'][0]['businessWindow']['to'] = '2020-12-23'
        self.obj['daily'][1]['businessWindow']['from'] = '2020-12-21'
        self.obj['daily'][1]['businessWindow']['to'] = '2020-12-21'
        _, meta = self.read()
        self.assertEqual(meta['coverage']['presentDays'], 0)
        self.assertIn('future_or_backfilled_daily_excluded', meta['missing_reasons'])
        self.assertIn('business_window_mismatch', meta['missing_reasons'])

    def test_future_keywords_are_never_returned(self):
        self.obj['keywords']['window'] = {'from': '2020-12-23', 'to': '2020-12-23'}
        data, meta = self.read()
        self.assertEqual(data['growth']['keywords']['records'], [])
        self.assertIn('keyword_unavailable_or_future', meta['missing_reasons'])

    def test_conflicting_raw_cutoff_and_multiple_selected_fail_closed(self):
        self.obj['query']['asOf']['raw'] = '2020-12-22T00:00:00Z'
        data, meta = self.read()
        self.assertEqual(data, {})
        self.assertEqual(meta['status'], 'blocked')
        self.obj['query']['asOf']['raw'] = self.row['as_of']
        self.obj['daily'][0]['history'] = [{'selected': True}, {'selected': True}]
        data, meta = self.read()
        self.assertEqual(data, {})
        self.assertEqual(meta['status'], 'failed')

    def test_real_source_date_arrays_and_nested_selected_values(self):
        self.obj['sources'] = [
            {'businessDate': [], 'observedAt': ['2020-12-24T01:00:00Z']},
            {'businessDate': ['2020-12-20'],
             'observedAt': ['2020-12-24T01:00:00Z']}]
        item = self.obj['daily'][0]
        item['orders'] = '99'
        item['source']['observedAt'] = '2020-12-24T01:00:00Z'
        item['history'] = [
            {'selected': False, 'observedAt': '2020-12-24T01:00:00Z',
             'values': {'orders': '99'}},
            {'selected': True, 'observedAt': '2020-12-21T02:00:00Z',
             'values': {'carts': '1', 'orders': '0', 'pdp': '5',
                        'revenue': '0.00', 'views': '7',
                        'buyer': '/private/secret'}}]
        data, meta = self.read()
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['coverage']['presentDays'], 2)
        self.assertEqual(len(meta['coverage']['missingDays']), 8)
        record = data['growth']['history']['records'][0]
        for key, expected in [('carts', '1'), ('orders', '0'), ('pdp', '5'),
                              ('revenue', '0.00'), ('views', '7')]:
            self.assertEqual(record[key], expected)
        self.assertEqual(record['observed_at'], '2020-12-21T02:00:00+00:00')
        self.assertNotIn('secret', str((data, meta)))

    def test_singleton_date_array_supports_legacy_label_fallback(self):
        self.obj['sources'] = [
            {'businessDate': [], 'observedAt': []},
            {'businessDate': ['2020-12-20'],
             'observedAt': ['2020-12-21T01:00:00Z']}]
        for item in self.obj['daily']:
            item['source'] = 'synthetic legacy label'
        data, meta = self.read()
        self.assertEqual(meta['coverage']['presentDays'], 2)
        self.assertEqual(data['growth']['history']['records'][0]['orders'], '0')

    def test_multiday_summary_is_never_zipped_or_broadcast(self):
        for observations in (['2020-12-21T01:00:00Z'],
                             ['2020-12-13T01:00:00Z', '2020-12-21T01:00:00Z']):
            with self.subTest(observations=observations):
                self.obj['sources'] = [
                    {'businessDate': ['2020-12-12', '2020-12-20'],
                     'observedAt': observations}]
                for item in self.obj['daily']:
                    item.pop('source', None)
                data, meta = self.read()
                self.assertEqual(meta['status'], 'partial')  # keywords remain usable
                self.assertEqual(meta['coverage']['presentDays'], 0)
                self.assertEqual(data['growth']['history']['records'], [])
                self.assertIn('daily_observation_evidence_missing', meta['missing_reasons'])

    def test_multiday_summary_does_not_override_exact_daily_time(self):
        self.obj['sources'] = [
            {'businessDate': ['2020-12-12', '2020-12-20'],
             'observedAt': ['2020-12-24T01:00:00Z']}]
        _, meta = self.read()
        self.assertEqual(meta['coverage']['presentDays'], 2)

    def test_nested_values_missing_is_null_not_current_aggregate(self):
        self.obj['daily'][0]['history'] = [
            {'selected': True, 'observedAt': '2020-12-21T02:00:00Z',
             'values': {'orders': 0}}]
        data, _ = self.read()
        record = data['growth']['history']['records'][0]
        self.assertEqual(record['orders'], 0)
        self.assertIsNone(record['revenue'])
        self.assertIsNone(record['views'])
        self.obj['daily'][0]['history'][0]['values'] = []
        data, meta = self.read()
        self.assertEqual(data, {})
        self.assertEqual(meta['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
