"""Synthetic offline tests. Run from project root with unittest discovery."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from growth import COMMANDS, handle


class GrowthTests(unittest.TestCase):
    def setUp(self):
        # Each test uses a private temporary snapshot, no shared state or transport.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = json.loads(Path(__file__).with_name('example.json').read_text(encoding='utf-8'))
        self.path = Path(self.tmp.name) / 'snapshot.json'
        self.path.write_text(json.dumps(self.data), encoding='utf-8')
        self.base = {'store': 'demo'}
        self.window = {'from': '2026-12-20', 'to': '2026-12-20', 'tz': 'UTC'}

    def call(self, cmd, row=None, data=None):
        return handle(cmd, {}, {**self.base, **(row or {})}, self.data if data is None else data)

    def env(self, records, complete=True):
        return {'complete': complete, 'observed_at': '2026-12-21T09:00:00Z', 'pages': 1, 'records': records}

    def test_registry_and_each_verb_missing_store(self):
        self.assertEqual({m['id'] for m in COMMANDS.values()},
                         {'H01', 'H02', 'H03', 'H04', 'H05', 'H06', 'I01', 'I02', 'I03', 'I04', 'I05'})
        for cmd, meta in COMMANDS.items():
            with self.subTest(cmd=cmd):
                self.assertIn(meta['mode'], ('R', 'W'))
                self.assertTrue(meta['help'])
                self.assertTrue(all('_' not in v for v in meta['options']))
                with self.assertRaises(ValueError):
                    handle(cmd, {}, {}, {})

    def test_h01_each_verb(self):
        for verb in ('list', 'inspect', 'products', 'limits'):
            with self.subTest(verb=verb):
                result = self.call('ads ' + verb, {'campaign_id': 'c01'})
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(len(result['records']), 1)
                self.assertEqual(result['requests_sent'], 0)
        self.assertEqual(self.call('ads list', {'store': 'other'})['records'], [])

    def test_h02_each_verb_preserves_levels_and_missing(self):
        for verb in ('stats', 'expense', 'attribution'):
            result = self.call('ads ' + verb, {**self.window, 'campaign_id': 'c01', 'level': 'campaign'})
            self.assertIn(result['status'], ('ok', 'partial'))
            self.assertEqual(result['requests_sent'], 0)
        result = self.call('ads stats', {**self.window, 'level': 'sku'})
        self.assertEqual(result['records'][0]['orders'], '0')
        self.assertEqual(result['records'][0]['modelOrders'], '1')
        self.assertNotIn('total_orders', result)
        with self.assertRaises(ValueError):
            self.call('ads stats', {**self.window, 'level': 'all'})
        result = self.call('ads stats', {**self.window, 'level': 'phrase'})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['records'], [])

    def test_h03_each_verb_no_causal_invention(self):
        for verb in ('compare', 'increment', 'health'):
            with self.subTest(verb=verb):
                result = self.call('ads ' + verb, {**self.window, 'campaign_id': 'c01',
                    'baseline_from': '2026-12-19', 'baseline_to': '2026-12-19'})
                self.assertEqual(result['status'], 'partial')
                self.assertFalse(result['comparison']['causal_claim'])
                self.assertIsNone(result['comparison']['incremental_orders'])
                self.assertEqual(len(result['sources']), 4)
                self.assertEqual(result['requests_sent'], 0)

    def test_h04_create_only_inactive_and_deduplicated(self):
        row = {'title': 'new', 'strategy': 'manual', 'budget': '42.001', 'period': 'daily', 'currency': 'RUB'}
        result = self.call('ads create', row)
        self.assertEqual(result['status'], 'preview')
        self.assertEqual(result['after']['state'], 'inactive')
        self.assertEqual(result['after']['members'], [])
        self.assertEqual(result['after']['budget'], '42.001')
        self.assertEqual(result, self.call('ads create', row))
        self.assertEqual(self.call('ads create', dict(row, title='合成计划'))['status'], 'blocked')
        bad = deepcopy(self.data)
        bad['growth']['capabilities'] = {}
        self.assertEqual(self.call('ads create', row, bad)['status'], 'blocked')

    def test_h05_each_verb_and_units(self):
        cases = [('add', {'sku': '002', 'bid': '4.00', 'unit': 'RUB/click'}),
                 ('remove', {'sku': '001'}),
                 ('bid', {'sku': '001', 'bid': '4.00', 'unit': 'RUB/click'})]
        # Add SKU has its own explicit limit, never infer another member's minimum.
        self.data['growth']['ads_limits']['records'].append({'store': 'demo', 'campaign_id': 'c01',
            'sku': '002', 'unit': 'RUB/click', 'min_bid': '2.00'})
        for verb, row in cases:
            with self.subTest(verb=verb):
                result = self.call('ads ' + verb, {'campaign_id': 'c01', **row})
                self.assertEqual(result['status'], 'preview')
                self.assertEqual(result['impact']['members'], [row['sku']])
                self.assertEqual(result['request']['action'], 'ads ' + verb)
                self.assertEqual(result['requests_sent'], 0)
                for key in ('before', 'after', 'impact', 'request'):
                    self.assertIn(key, result)
        self.assertEqual(self.call('ads bid', {'campaign_id': 'c01', 'sku': '001', 'bid': '4', 'unit': 'USD/click'})['status'], 'blocked')
        with self.assertRaises(ValueError):
            self.call('ads bid', {'campaign_id': 'c01', 'sku': '001', 'bid': '1', 'unit': 'RUB/click'})

    def test_h05_shared_group_never_expands(self):
        self.data['growth']['campaigns']['records'][0]['control_granularity'] = 'campaign'
        for verb in ('add', 'remove', 'bid'):
            result = self.call('ads ' + verb, {'campaign_id': 'c01', 'sku': '001', 'bid': '4', 'unit': 'RUB/click'})
            self.assertEqual(result['status'], 'blocked')
            self.assertNotIn('request', result)
            self.assertEqual(result['requests_sent'], 0)

    def test_h06_each_verb(self):
        for verb, extras in [('budget', {'budget': '150.00', 'period': 'daily', 'currency': 'RUB'}),
                             ('activate', {}), ('deactivate', {})]:
            with self.subTest(verb=verb):
                if verb == 'deactivate':
                    self.data['growth']['campaigns']['records'][0]['state'] = 'active'
                result = self.call('ads ' + verb, {'campaign_id': 'c01', **extras})
                self.assertEqual(result['status'], 'preview')
                self.assertEqual(result['impact']['members'], ['001'])
        result = self.call('ads deactivate', {'campaign_id': 'c01', 'sku': '001'})
        self.assertEqual(result['status'], 'blocked')
        self.data['growth']['campaigns']['records'][0]['state'] = 'inactive'
        self.data['growth']['campaign_members']['records'][0]['sellable_stock'] = '0'
        self.assertEqual(self.call('ads activate', {'campaign_id': 'c01'})['status'], 'blocked')
        self.data['growth']['campaign_members']['complete'] = False
        self.assertEqual(self.call('ads budget', {'campaign_id': 'c01', 'budget': '200', 'period': 'daily', 'currency': 'RUB'})['status'], 'blocked')

    def test_w_parameter_errors_and_no_mutation(self):
        original = deepcopy(self.data)
        for bad in ('NaN', 'Infinity', '-1', '0', ''):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.call('ads budget', {'campaign_id': 'c01', 'budget': bad, 'period': 'daily', 'currency': 'RUB'})
        result = self.call('ads bid', {'campaign_id': 'c01', 'sku': '001', 'bid': '3.00', 'unit': 'RUB/click'})
        self.assertEqual(result['status'], 'skipped')
        self.assertEqual(self.data, original)

    def test_i01_funnel_permission_gate(self):
        row = {**self.window, 'shop_id': 'shop-demo'}
        self.assertEqual(self.call('analytics funnel', row)['status'], 'blocked')
        result = self.call('analytics funnel', dict(row, confirm_report_access=True))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['shop_totals'][0]['visitors'], '10')
        self.assertEqual(result['requests_sent'], 0)
        self.data['growth']['report_access']['records'][0]['allowed'] = False
        self.assertEqual(self.call('analytics funnel', dict(row, confirm_report_access=True))['status'], 'blocked')

    def test_i02_search_keywords_original_values(self):
        self.data['growth']['search'] = deepcopy(self.data['growth']['keywords'])
        for verb in ('search', 'keywords'):
            result = self.call('analytics ' + verb, {**self.window, 'shop_id': 'shop-demo', 'sku': '001'})
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['records'][0]['display_value'], '< 10')
            self.assertFalse(result['collection']['requested'])
        self.assertEqual(self.call('analytics keywords', {**self.window, 'shop_id': 'shop-demo', 'sku': '001', 'offer_id': 'wrong'})['status'], 'blocked')
        self.data['growth'].pop('keywords')
        result = self.call('analytics keywords', {**self.window, 'shop_id': 'shop-demo', 'sku': '001', 'collect': True})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['collection']['requests_sent'], 0)

    def test_i02_one_sided_words_null(self):
        env = self.data['growth']['keywords']
        rec = deepcopy(env['records'][0])
        rec.update(word='other', window_start='2026-12-19T00:00:00Z', window_end='2026-12-20T00:00:00Z')
        env['records'].append(rec)
        result = self.call('analytics keywords', {**self.window, 'shop_id': 'shop-demo', 'sku': '001',
                                                 'after_from': '2026-12-19', 'after_to': '2026-12-19'})
        comparisons = {r['word']: r for r in result['word_comparison']}
        self.assertIsNone(comparisons['other']['before'])
        self.assertIsNone(comparisons['игрушка']['after'])

    def test_i03_each_verb_source_separation(self):
        for verb in ('product', 'search', 'rank', 'reviews', 'questions'):
            with self.subTest(verb=verb):
                self.data['growth']['market_' + verb] = self.env([
                    {'store': 'demo', 'source': 'synthetic-front', 'target_sku': '001', 'query': 'toy',
                     'region': 'test-region', 'rank': '3', 'rank_type': 'statistical'}])
                result = self.call('market ' + verb, {'source': 'synthetic-front', 'target_sku': '001', 'query': 'toy'})
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(result['records'][0]['rank_type'], 'unknown')
                self.assertEqual(result['records'][0]['placement'], 'unknown')
                self.assertEqual(self.call('market ' + verb, {'source': 'other', 'target_sku': '001', 'query': 'toy'})['records'], [])

    def test_i04_each_verb_and_cutoff(self):
        for verb in ('ledger', 'actions', 'playbook'):
            self.data['growth'][verb] = self.env([{'store': 'demo', 'entity': '001', 'fact': verb,
                                                 'occurred_at': '2026-12-20T10:00:00Z'}])
            result = self.call('ops ' + verb)
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['records'][0]['fact'], verb)
        row = {'from': '2026-12-12', 'to': '2026-12-21', 'tz': 'UTC', 'as_of': '2026-12-21T10:00:00Z'}
        result = self.call('ops history', row)
        self.assertEqual(len(result['records']), 2)
        self.assertEqual(result['sources'][0]['coverage']['visible_days'], 2)
        self.assertEqual(result['sources'][0]['coverage']['expected_days'], 10)
        self.assertEqual(result['status'], 'partial')
        with self.assertRaises(ValueError):
            self.call('ops history')
        result = self.call('ops history', row, {})
        self.assertIn('history_unavailable', result['missing_reasons'])

    def test_i05_each_verb_and_selected_sources_only(self):
        self.data['growth']['ops_metrics'] = self.env([
            {'store': 'demo', 'date': '2026-12-20', 'batch': 'b1', 'cohort': 'new', 'scope': 'sku', 'orders': '1'},
            {'store': 'demo', 'date': '2026-12-20', 'batch': 'b1', 'cohort': 'existing', 'scope': 'card', 'visitors': '7'}])
        for verb in ('daily', 'weekly', 'batch', 'compare'):
            result = self.call('ops ' + verb, {**self.window, 'batch': 'b1', 'baseline_from': '2026-12-19', 'baseline_to': '2026-12-19'})
            self.assertIn(result['status'], ('ok', 'partial'))
            self.assertEqual(len(result['groups']['ops_metrics']['new']), 1)
            self.assertEqual(result['groups']['ops_metrics']['card_totals'][0]['visitors'], '7')
        result = self.call('ops daily', {**self.window, 'include': 'ops_metrics,stock'})
        self.assertEqual([s['source'] for s in result['sources']], ['ops_metrics', 'stock'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(len(result['sources'][0]['records']), 2)

    def test_snapshot_file_and_errors(self):
        result = self.call('ads list', {'snapshot': str(self.path)}, {})
        self.assertEqual(result['status'], 'ok')
        self.path.write_text('{bad', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.call('ads list', {'snapshot': str(self.path)})
        for row in ({'from': '2026-12-20'}, {'tz': 'invalid/zone'}, {'limit': '0'},
                    {'max_pages': '-1'}, {'cursor': 'remote-token'}, {'store': ['demo', 'other']},
                    {'as_of': '2026-12-21'}, {'apply': True}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.call('ads list', row)

    def test_pagination_and_source_failure(self):
        self.data['growth']['campaigns']['records'] *= 3
        result = self.call('ads list', {'limit': '1', 'max_pages': '1'})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['pagination']['next_cursor'], '1')
        self.assertEqual(len(result['records']), 1)
        self.data['growth']['campaigns']['truncated_reason'] = 'rate_limited'
        result = self.call('ads list')
        self.assertEqual(result['status'], 'partial')
        self.assertIn('source_truncated', result['missing_reasons'])
        self.assertEqual(result['requests_sent'], 0)

    def test_as_of_excludes_future_keyword_window(self):
        row = {**self.window, 'shop_id': 'shop-demo', 'sku': '001', 'as_of': '2026-12-20T10:00:00Z'}
        result = self.call('analytics keywords', row)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['records'], [])
        result = self.call('ads activate', {'campaign_id': 'c01', 'as_of': '2026-12-21T10:00:00Z'})
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('request', result)


if __name__ == '__main__':
    unittest.main()
