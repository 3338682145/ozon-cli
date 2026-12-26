"""Synthetic projection provenance regression; no network or business calls."""
import copy
import unittest

from finance import handle


class TransactionProjectionTests(unittest.TestCase):
    def snapshot(self):
        return {
            'source_basis': 'seller_accrual_projection',
            'complete': True,
            'observed_at': '2026-12-03T01:00:00Z',
            'pages_fetched': 2,
            'total_basis': 'retrieved_unique_accrual_ids_only',
            'rows': [
                {'store': 'demo', 'row_id': '0001', 'accrual_id': '0001',
                 'date': '2026-12-01', 'type': 'commission',
                 'amount': '-10.2500', 'currency': 'RUB',
                 'products': [{'sku': '001', 'quantity': 2}]},
                {'store': 'demo', 'row_id': '0002', 'accrual_id': '0002',
                 'date': '2026-12-02', 'type': 'sale',
                 'amount': '+20.5000', 'currency': 'RUB'},
                {'store': 'demo', 'row_id': '0003', 'accrual_id': '0003',
                 'date': '2026-12-02', 'type': 'sale',
                 'amount': '1.0001', 'currency': 'CNY'},
            ],
        }

    def run_read(self, verb, env, **opts):
        return handle('finance ' + verb, {'store': 'demo', **opts}, {},
                      {'finance': {'transactions': env}})

    def test_projection_transactions_and_export_preserve_source_rows(self):
        for verb in ('transactions', 'export'):
            with self.subTest(verb=verb):
                env = self.snapshot()
                original = copy.deepcopy(env)
                out = self.run_read(verb, env)
                self.assertEqual(out['status'], 'ok')
                self.assertEqual(out['source_basis'], 'seller_accrual_projection')
                self.assertEqual(out['source']['source_basis'], out['source_basis'])
                self.assertEqual(out['measure'], 'accrual_flow')
                self.assertIs(out['legacy_transaction_equivalent'], False)
                self.assertFalse(out['source']['platform_verified'])
                self.assertEqual(out['known_row_totals'], {'RUB': '10.2500', 'CNY': '1.0001'})
                for source, row in zip(env['rows'], out['rows']):
                    self.assertEqual({k: row[k] for k in source}, source)
                    self.assertNotIn('transaction_id', row)
                    self.assertNotIn('occurred_at', row)
                for term in ('not native transactions', 'settlement', 'balance', 'net profit'):
                    self.assertIn(term, out['qualification'])
                if verb == 'export':
                    self.assertEqual(out['export_rows'], out['rows'])
                    self.assertIn('accrual_id', out['traceability'])
                    out['export_rows'][0]['products'][0]['quantity'] = 99
                    self.assertEqual(out['rows'][0]['products'][0]['quantity'], 2)
                self.assertEqual(env, original)

    def test_date_only_business_day_filter(self):
        for verb in ('transactions', 'export'):
            out = self.run_read(verb, self.snapshot(), **{
                'from': '2026-12-02', 'to': '2026-12-02', 'tz': 'Europe/Moscow'})
            self.assertEqual([r['accrual_id'] for r in out['rows']], ['0002', '0003'])
            self.assertEqual(out['window']['from_inclusive'], '2026-12-01T21:00:00+00:00')
            self.assertEqual(out['measure'], 'accrual_flow')

    def test_missing_pages_retained_and_projection_not_promoted(self):
        env = self.snapshot()
        env.update(complete=False, next_cursor={'date': '2026-12-02', 'last_id': '0003'},
                   error='max_pages_reached')
        for verb in ('transactions', 'export'):
            out = self.run_read(verb, env, limit='2')
            self.assertEqual(out['status'], 'partial')
            self.assertEqual(out['pagination']['pages_fetched'], 2)
            self.assertEqual(out['pagination']['next_cursor'], env['next_cursor'])
            self.assertTrue(out['pagination']['truncated'])
            for reason in ('max_pages_reached', 'source_incomplete', 'more_source_pages', 'limit'):
                self.assertIn(reason, out['missing_reasons'])
            self.assertIs(out['legacy_transaction_equivalent'], False)

    def test_legacy_and_unrecognized_envelopes_ignore_injected_options(self):
        for basis in (None, 'seller_read', 'seller_accrual_projection_typo'):
            for verb in ('transactions', 'export'):
                with self.subTest(basis=basis, verb=verb):
                    env = self.snapshot()
                    env.pop('source_basis')
                    if basis is not None:
                        env['source_basis'] = basis
                    env['rows'][0]['source_basis'] = 'seller_accrual_projection'
                    out = handle('finance ' + verb,
                                 {'store': 'demo', 'source_basis': 'seller_accrual_projection'},
                                 {'source_basis': 'seller_accrual_projection'},
                                 {'finance': {'transactions': env}})
                    self.assertEqual(out['measure'], 'transaction_flow')
                    self.assertNotIn('legacy_transaction_equivalent', out)
                    self.assertNotIn('source_basis', out)
                    self.assertNotIn('source_basis', out['source'])

    def test_projection_tag_does_not_reclassify_other_finance_sources(self):
        for verb, measure in (('accruals', 'accrual_flow'), ('settlement', 'settlement_net'),
                              ('cashflow', 'cash_flow'), ('balance', 'closing_balance')):
            out = handle('finance ' + verb, {'store': 'demo'}, {},
                         {'finance': {verb: self.snapshot()}})
            self.assertEqual(out['measure'], measure)
            self.assertNotIn('legacy_transaction_equivalent', out)
            self.assertNotIn('source_basis', out)

    def test_empty_projection_keeps_semantic_label(self):
        env = self.snapshot()
        env['rows'] = []
        for verb in ('transactions', 'export'):
            out = self.run_read(verb, env)
            self.assertEqual(out['rows'], [])
            self.assertEqual(out['measure'], 'accrual_flow')
            self.assertIs(out['legacy_transaction_equivalent'], False)


if __name__ == '__main__':
    unittest.main()
