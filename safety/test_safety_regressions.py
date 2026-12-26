"""Second-round synthetic regressions; never contacts a platform."""
import io
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from safety import run, issue_confirmation, recover
from safety.guard import _private_dir, _open_private, InjectedCrash


class SafetyRegressions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'state'

    def plan(self, product, price='12', **scope):
        return {'status': 'preview', 'before': {'price': '10'},
                'after': {'price': price}, 'impact': [dict(product, **scope)],
                'request': {'operation': 'price set', 'store': 'demo',
                            'payload': {'product': product, 'price': price, **scope}}}

    def preview(self, command, rows, plans):
        return run(command, {}, rows, plans, self.root)

    def test_shared_directory_and_file_are_unchanged(self):
        self.root.mkdir(mode=0o755)
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            _private_dir(self.root)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o755)
        file = self.base / 'shared'
        file.write_bytes(b'untouched')
        file.chmod(0o644)
        with self.assertRaises(ValueError):
            _open_private(file)
        self.assertEqual(file.read_bytes(), b'untouched')
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o644)

    def test_private_files_not_truncated_links_rejected(self):
        file = self.base / 'private'
        file.write_bytes(b'preserve')
        file.chmod(0o600)
        os.close(_open_private(file))
        self.assertEqual(file.read_bytes(), b'preserve')
        hard = self.base / 'hard'
        os.link(file, hard)
        for path in (file, hard):
            with self.assertRaises(ValueError):
                _open_private(path)
        link = self.base / 'symbolic'
        link.symlink_to(file)
        with self.assertRaises(ValueError):
            _open_private(link)
        self.assertEqual(file.read_bytes(), b'preserve')
        directory = self.base / 'dir'
        directory.mkdir(mode=0o700)
        alias = self.base / 'dir-alias'
        alias.symlink_to(directory, target_is_directory=True)
        with self.assertRaises(ValueError):
            _private_dir(alias)

    def test_price_aliases_in_nested_trade_request_conflict(self):
        product = {'sku': '001', 'offer_id': 'offer-a', 'product_id': '0007'}
        rows = [{'store': 'demo', 'sku': '001'}, {'store': 'demo', 'offer_id': 'offer-a'}]
        with self.assertRaises(ValueError):
            self.preview('price set', rows, [self.plan(product), self.plan(product, '13')])
        self.assertFalse(self.root.exists())

    def test_before_alias_bridge_conflicts_independent_of_order(self):
        rows = [{'store': 'demo', 'sku': '001'}, {'store': 'demo', 'product_id': '7'}]
        first = self.plan({'sku': '001'})
        second = self.plan({'product_id': '7'}, '13')
        second['before'].update(sku='001', product_id='7')
        for ordered_rows, plans in ((rows, [first, second]), (rows[::-1], [second, first])):
            with self.assertRaises(ValueError):
                self.preview('price set', ordered_rows, plans)

    def test_stock_ads_and_promo_granularity(self):
        cases = [('stock set', 'warehouse_id', ['w1', 'w2'], ['001', '001']),
                 ('ads bid', 'campaign_id', ['c1', 'c1'], ['001', '002']),
                 ('promo join', 'action_id', ['a1', 'a2'], ['001', '001'])]
        for command, key, values, skus in cases:
            with self.subTest(command=command):
                rows = [dict(store='demo', sku=sku, **{key: value}) for sku, value in zip(skus, values)]
                plans = [self.plan({'sku': sku}, **{key: value}) for sku, value in zip(skus, values)]
                for plan in plans:
                    plan['request']['operation'] = command
                result = self.preview(command, rows, plans)
                self.assertEqual(result['status'], 'preview')
                self.assertEqual(len(result['safety_plan']['groups']), 2)

    def test_mixed_batch_success_failed_unknown_and_unsent(self):
        rows = [dict(store='demo', sku=str(i)) for i in range(5)]
        plans = [self.plan({'sku': str(i)}) for i in range(5)]
        preview = self.preview('price set', rows, plans)

        def issue(result):
            stream = io.StringIO()
            approval = issue_confirmation(result['plan_file'], self.root,
                reviewed_digest=result['plan_digest'], reviewer='synthetic-human', credential_stream=stream)
            return approval, stream.getvalue()

        approval, token = issue(preview)
        self.assertEqual(approval['status'], 'ok')
        options = dict(apply=True, simulate=True, confirm_stdin=True, plan=preview['plan_file'],
                       simulate_fault='ok,5xx,timeout,after_intent,ok')
        with patch('sys.stdin', io.StringIO(token)), self.assertRaises(InjectedCrash):
            run('price set', options, rows, plans, self.root)
        result = recover(self.root)['items'][0]
        self.assertEqual([item['state'] for item in result['items']],
                         ['effective', 'failed', 'pending', 'pending', 'unsent'])
        denied, empty = issue(preview)
        self.assertEqual(denied['status'], 'blocked')
        self.assertEqual(denied['reason'], 'plan_already_started_use_recover')
        self.assertEqual(empty, '')
        tail = self.preview('price set', rows[-1:], plans[-1:])
        fresh, token = issue(tail)
        self.assertEqual(fresh['status'], 'ok')
        options.update(plan=tail['plan_file'], simulate_fault='ok')
        with patch('sys.stdin', io.StringIO(token)):
            result = run('price set', options, rows[-1:], plans[-1:], self.root)
        self.assertEqual(result['send_count'], 1)


if __name__ == '__main__':
    unittest.main()
