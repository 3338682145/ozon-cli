"""Real collect entry point with a synthetic read gateway; never network."""
import copy
import sys
import types
import unittest
from unittest.mock import Mock, patch

from finance_reads import collect
from finance_reads.accrual_cursor import context, decode, encode
from datetime import date


class CursorReadTests(unittest.TestCase):
    def setUp(self):
        self.opts = {'live': 'seller', 'store': 'demo', 'from': '2026-12-01',
                     'to': '2026-12-02', 'limit': '1', 'max_pages': '5'}
        self.pages = {
            ('2026-12-01', ''): {'accruals': [self.item('A'), self.item('B')], 'last_id': 'p2'},
            ('2026-12-01', 'p2'): {'accruals': [self.item('C')], 'last_id': ''},
            ('2026-12-02', ''): {'accruals': [self.item('D', '2026-12-02'),
                                            self.item('E', '2026-12-02')], 'last_id': ''}}
        self.read = Mock(side_effect=lambda store, op, params: copy.deepcopy(
            self.pages[(params['date'], params.get('last_id', ''))]))
        module = types.ModuleType('readonly_mcp')
        module.seller_read = self.read
        module.AdapterError = type('AdapterError', (Exception,), {})
        patcher = patch.dict(sys.modules, {'readonly_mcp': module})
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def item(identity, day='2026-12-01'):
        return {'accrual_id': identity, 'date': day, 'accrued_category': 'commission',
                'total_amount': {'amount': '-1.2300', 'currency': 'RUB'}}

    def run_collect(self, command='finance accruals', **updates):
        data, meta = collect(command, {**self.opts, **updates}, {})
        key = 'accruals' if command == 'finance accruals' else 'transactions'
        return data['finance'][key], meta

    def test_continuous_small_pages_all_commands_and_terminal_no_stale_token(self):
        for command in ('finance accruals', 'finance transactions', 'finance export'):
            with self.subTest(command=command):
                self.read.reset_mock()
                token = None
                identities = []
                for i in range(5):
                    env, meta = self.run_collect(command, **({'cursor': token} if token else {}))
                    identities.extend(row['accrual_id'] for row in env['rows'])
                    self.assertEqual(self.read.call_count, i + 1)  # no hidden same-page retry
                    if i < 4:
                        token = env['next_cursor']
                        self.assertIsInstance(token, str)
                        self.assertEqual(meta['next_cursor'], token)
                        self.assertEqual(meta['status'], 'partial')
                    else:
                        self.assertNotIn('next_cursor', env)
                        self.assertNotIn('next_cursor', meta)
                        self.assertEqual(meta['status'], 'partial')
                        self.assertIn('earlier_pages_not_requested', meta['missing_reasons'])
                self.assertEqual(identities, list('ABCDE'))
                self.assertEqual([c.args[2] for c in self.read.call_args_list], [
                    {'date': '2026-12-01'}, {'date': '2026-12-01'},
                    {'date': '2026-12-01', 'last_id': 'p2'},
                    {'date': '2026-12-02'}, {'date': '2026-12-02'}])

    def test_query_mismatch_and_invalid_tokens_make_zero_requests(self):
        env, _ = self.run_collect('finance export')
        token = env['next_cursor']
        for updates in ({'store': 'other'}, {'from': '2026-11-30'},
                        {'to': '2026-12-03'}, {'currency': 'CNY'},
                        {'limit': '2'}, {'max_pages': '4'}, {'include': 'types'}):
            self.read.reset_mock()
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                self.run_collect('finance export', cursor=token, **updates)
            self.read.assert_not_called()
        for invalid in ('p2', '1', 'ac1.bad.bad', token[:-1], token + 'x', 'x' * 65537):
            self.read.reset_mock()
            with self.subTest(token=invalid[:10]), self.assertRaises(ValueError):
                self.run_collect('finance export', cursor=invalid)
            self.read.assert_not_called()

    def test_same_page_drift_rejected_before_rows_no_retry(self):
        env, _ = self.run_collect()
        token = env['next_cursor']
        original = copy.deepcopy(self.pages[('2026-12-01', '')])
        for mutated in (
            {'accruals': list(reversed(original['accruals'])), 'last_id': 'p2'},
            {'accruals': original['accruals'][:1], 'last_id': 'p2'},
            {'accruals': original['accruals'], 'last_id': 'different'},
        ):
            self.pages[('2026-12-01', '')] = mutated
            self.read.reset_mock()
            with self.assertRaisesRegex(ValueError, 'drift|bounds'):
                self.run_collect(cursor=token)
            self.assertEqual(self.read.call_count, 1)

    def test_structurally_valid_but_out_of_bounds_token_rejected(self):
        env, _ = self.run_collect()
        first, last = date(2026, 12, 1), date(2026, 12, 2)
        binding = context(self.opts, 'demo', 1, 5)
        day, upstream, offset, summary = decode(env['next_cursor'], binding, first, last)
        self.assertEqual(offset, 1)
        for bad in (-1, True, 100001):
            self.read.reset_mock()
            with self.assertRaises(ValueError):
                self.run_collect(cursor=encode(binding, day.isoformat(), upstream, bad, summary))
            self.read.assert_not_called()
        self.read.reset_mock()
        with self.assertRaises(ValueError):
            self.run_collect(cursor=encode(binding, day.isoformat(), upstream, 2, summary))
        self.assertEqual(self.read.call_count, 1)
        self.read.reset_mock()
        with self.assertRaises(ValueError):
            self.run_collect(cursor=encode(binding, '2026-12-03'))
        self.read.assert_not_called()

    def test_max_pages_token_and_empty_terminal_resume(self):
        env, meta = self.run_collect(limit='10', max_pages='1')
        self.assertIn('max_pages_reached', meta['missing_reasons'])
        self.assertEqual([r['accrual_id'] for r in env['rows']], ['A', 'B'])
        next_env, _ = self.run_collect(limit='10', max_pages='1', cursor=env['next_cursor'])
        self.assertEqual([r['accrual_id'] for r in next_env['rows']], ['C'])
        self.pages[('2026-12-02', '')] = {'accruals': [], 'last_id': ''}
        final, final_meta = self.run_collect(limit='10', max_pages='1', cursor=next_env['next_cursor'])
        self.assertEqual(final['rows'], [])
        self.assertEqual(final_meta['status'], 'partial')
        self.assertNotIn('next_cursor', final)
        self.assertNotIn('next_cursor', final_meta)

    def test_interruption_preserves_safe_resume_diagnostic_and_token(self):
        self.read.side_effect = RuntimeError('PRIVATE')
        env, meta = self.run_collect()
        self.assertEqual(meta['resume_from'], {'date': '2026-12-01', 'last_id': ''})
        self.assertEqual(meta['next_cursor'], env['next_cursor'])
        self.assertEqual(self.read.call_count, 1)
        self.assertNotIn('PRIVATE', str(meta))


if __name__ == '__main__':
    unittest.main()
