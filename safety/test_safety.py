"""Synthetic-only safety acceptance tests; no platform, credentials or network."""
import copy
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch

from safety import inspect_state, issue_confirmation, recover, review_plan, run
from safety.guard import InjectedCrash, WRITE_COMMANDS, _state
from safety.__main__ import main


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'
        self.command = 'price set'
        self.rows = [{'row_id': 'row-1', 'store': 'demo', 'sku': '001'}]
        self.plans = [self.plan('001')]

    def plan(self, sku, price='12.00'):
        return {'status': 'preview', 'before': {'price': '10.00'},
                'after': {'price': price}, 'impact': {'members': [sku], 'unit': 'RUB'},
                'request': {'store': 'demo', 'sku': sku, 'price': price, 'currency': 'RUB'},
                'source': 'synthetic_fixture', 'dependencies': {'status': 'ok'}}

    def preview(self, rows=None, plans=None, options=None):
        return run(self.command, options or {}, self.rows if rows is None else rows,
                   self.plans if plans is None else plans, self.root)

    def approve(self, preview=None):
        preview = preview or self.preview()
        stream = io.StringIO()
        result = issue_confirmation(preview['plan_file'], self.root,
                    reviewed_digest=preview['plan_digest'], reviewer='synthetic-human',
                    credential_stream=stream)
        self.assertEqual(result['status'], 'ok')
        token = stream.getvalue()
        self.assertEqual(len(token), 44)
        self.assertNotIn(token.strip(), json.dumps(result))
        return preview, token

    def apply(self, preview, token, rows=None, plans=None, **extra):
        options = dict(apply=True, simulate=True, confirm_stdin=True, plan=preview['plan_file'])
        options.update(extra)
        with patch('sys.stdin', io.StringIO(token)):
            return run(self.command, options, self.rows if rows is None else rows,
                       self.plans if plans is None else plans, self.root)

    def count(self):
        return inspect_state(self.root)['send_count']

    def test_preview_review_private_redacted_plan(self):
        result = self.preview()
        self.assertEqual(result['status'], 'preview')
        self.assertEqual(self.count(), 0)
        text = Path(result['plan_file']).read_text()
        self.assertNotIn('12.00', text)
        self.assertNotIn('sku', json.loads(text)['safety_plan']['members'][0])
        self.assertEqual(review_plan(result['plan_file'], self.root)['plan_digest'], result['plan_digest'])
        for path, mode in ((self.root, 0o700), (self.root / 'safety.sqlite3', 0o600),
                           (Path(result['plan_file']), 0o600)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

    def test_single_use_receipt_and_recovery_do_not_resend(self):
        preview, token = self.approve()
        first = self.apply(preview, token)
        self.assertEqual((first['status'], first['send_count']), ('ok', 1))
        self.assertEqual(first['items'][0]['state'], 'effective')
        self.assertEqual(self.apply(preview, token)['status'], 'blocked')
        self.assertEqual(recover(self.root, first['batch_id'])['send_count'], 1)
        self.assertEqual(recover(self.root)['send_count'], 1)
        self.assertEqual(self.count(), 1)

    def test_real_transport_old_yes_missing_gates_and_non_w_zero(self):
        preview = self.preview()
        for options in (dict(apply=True), dict(apply=True, simulate=True),
                        dict(apply=True, simulate=True, plan=preview['plan_file']),
                        dict(yes=True), dict(simulate_enabled=False)):
            with self.subTest(options=options):
                self.assertEqual(self.preview(options=options)['status'], 'blocked')
        for command in ('supply preview', 'case draft', 'product rename-offer',
                        'product show', 'api call', 'unknown write'):
            self.assertEqual(run(command, {'apply': True, 'simulate': True}, self.rows, self.plans, self.root)['status'], 'blocked')
        self.assertEqual(self.count(), 0)

    def test_invalid_expired_and_backward_clock_confirmation_zero(self):
        preview, token = self.approve()
        for invalid in ('', 'bad\n', token.rstrip('\n'), 'A' * 43 + '\n'):
            self.assertEqual(self.apply(preview, invalid)['status'], 'blocked')
        with sqlite3.connect(self.root / 'safety.sqlite3') as db:
            db.execute('UPDATE approvals SET issued=issued+3600')
        self.assertEqual(self.apply(preview, token)['reason'], 'confirmation_expired')
        with sqlite3.connect(self.root / 'safety.sqlite3') as db:
            db.execute('UPDATE approvals SET issued=0,expires=0')
        self.assertEqual(self.apply(preview, token)['reason'], 'confirmation_expired')
        self.assertEqual(self.count(), 0)

    def test_expiry_after_intent_leaves_unsent_not_retried(self):
        preview, token = self.approve()
        with patch('safety.guard.time.monotonic', side_effect=[0, 0, 1801]):
            result = self.apply(preview, token)
        self.assertEqual((result['status'], result['send_count']), ('blocked', 0))
        self.assertEqual(result['items'][0]['state'], 'unsent')
        self.assertEqual(self.apply(preview, token)['status'], 'blocked')
        self.assertEqual(recover(self.root)['send_count'], 0)

    def test_plan_drift_targets_values_and_permissions_zero(self):
        preview, token = self.approve()
        for update in ({'before': {'price': '9.00'}}, {'after': {'price': '13.00'}},
                       {'dependencies': {'status': 'ok', 'permission_version': 'changed'}}):
            plans = [dict(self.plans[0], **update)]
            self.assertEqual(self.apply(preview, token, plans=plans)['reason'], 'plan_drift_repreview_required')
        self.assertEqual(self.count(), 0)

    def test_validation_conflicts_store_impact_units_and_identifiers(self):
        for row in (dict(store=['demo'], sku='001'), dict(store='', sku='001'), dict(store='demo', sku=1)):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.preview(rows=[row])
        with self.assertRaises(ValueError):
            self.preview(rows=self.rows + [dict(store='other', sku='002')], plans=self.plans + [self.plan('002')])
        with self.assertRaises(ValueError):
            self.preview(rows=self.rows * 2, plans=[self.plan('001'), self.plan('001', '13.00')])
        for update in ({'impact': []}, {'request': []}, {'status': 'partial'},
                       {'dependencies': {'status': 'pending'}}, {'after': {'price': '10.00'}}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.preview(plans=[dict(self.plans[0], **update)])
        for plans in ([], [{'status': 'preview'}]):
            with self.assertRaises(ValueError):
                self.preview(plans=plans)
        self.assertEqual(self.count(), 0)

    def test_secret_keys_and_regular_file_tokens_rejected_audit_redacted(self):
        plan = copy.deepcopy(self.plans[0])
        plan['request']['nested'] = {'authorization': 'must-not-persist'}
        with self.assertRaises(ValueError):
            self.preview(plans=[plan])
        preview, token = self.approve()
        with tempfile.TemporaryFile(mode='w+') as file, self.assertRaises(ValueError):
            issue_confirmation(preview['plan_file'], self.root, reviewed_digest=preview['plan_digest'],
                               reviewer='human', credential_stream=file)
        self.apply(preview, token)
        encoded = json.dumps(inspect_state(self.root))
        for secret in (token.strip(), 'synthetic-human', '12.00', '10.00'):
            self.assertNotIn(secret, encoded)

    def test_duplicate_request_groups_record_every_member(self):
        rows = [dict(self.rows[0], row_id='one'), dict(self.rows[0], row_id='two')]
        plans = self.plans * 2
        preview, token = self.approve(self.preview(rows=rows, plans=plans))
        self.assertEqual(len(preview['safety_plan']['groups']), 1)
        result = self.apply(preview, token, rows=rows, plans=plans)
        self.assertEqual(result['send_count'], 1)
        self.assertEqual([x['row_index'] for x in result['items']], [0, 1])

    def test_no_change_rows_skipped_and_mixed_rows_ordered(self):
        skipped = {'status': 'skipped', 'reason': 'unchanged'}
        self.assertEqual(self.preview(plans=[skipped])['status'], 'skipped')
        rows = [dict(store='demo', sku='000')] + self.rows
        plans = [skipped] + self.plans
        preview, token = self.approve(self.preview(rows=rows, plans=plans))
        result = self.apply(preview, token, rows=rows, plans=plans)
        self.assertEqual([x['status'] for x in result['items']], ['skipped', 'ok'])
        self.assertEqual(result['items'][1]['row_index'], 1)
        self.assertEqual(result['send_count'], 1)

    def test_every_transient_and_readback_outcome_never_retries(self):
        for fault in ('429', '5xx', 'timeout', 'disconnect', 'response_lost', 'accepted',
                      'reviewing', 'rejected', 'normalized', 'pending', 'difference', 'unknown'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temp:
                old, self.root = self.root, Path(temp) / 'state'
                try:
                    preview, token = self.approve()
                    result = self.apply(preview, token, simulate_fault=fault)
                    self.assertEqual(result['send_count'], 1)
                    after = recover(self.root, result['batch_id'])
                    self.assertEqual(after['send_count'], 1)
                    if fault == 'response_lost':
                        self.assertEqual(result['status'], 'pending')
                        self.assertEqual(after['status'], 'ok')
                    else:
                        self.assertEqual(after['status'], 'failed' if fault in ('429', '5xx', 'rejected') else 'pending')
                finally:
                    self.root = old

    def test_crash_after_intent_and_before_receipt(self):
        for fault, count, status in (('after_intent', 0, 'pending'), ('before_receipt', 1, 'ok')):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temp:
                old, self.root = self.root, Path(temp) / 'state'
                try:
                    preview, token = self.approve()
                    with self.assertRaises(InjectedCrash):
                        self.apply(preview, token, simulate_fault=fault)
                    result = recover(self.root)
                    self.assertEqual((result['status'], result['send_count']), (status, count))
                    self.assertEqual(self.apply(preview, token)['status'], 'blocked')
                    self.assertEqual(recover(self.root)['send_count'], count)
                finally:
                    self.root = old

    def test_mixed_batch_and_independent_remaining_plan(self):
        rows = [dict(store='demo', sku=f'{n:03}') for n in range(5)]
        plans = [self.plan(row['sku']) for row in rows]
        preview, token = self.approve(self.preview(rows=rows, plans=plans))
        with self.assertRaises(InjectedCrash):
            self.apply(preview, token, rows=rows, plans=plans, simulate_fault='ok,5xx,timeout,after_intent,ok')
        result = recover(self.root)['items'][0]
        self.assertEqual(result['send_count'], 3)
        self.assertEqual([x['state'] for x in result['items']], ['effective', 'failed', 'pending', 'pending', 'unsent'])
        self.assertEqual(result['status'], 'blocked')
        blocked = issue_confirmation(preview['plan_file'], self.root, reviewed_digest=preview['plan_digest'],
                                     reviewer='human', credential_stream=io.StringIO())
        self.assertEqual(blocked['status'], 'blocked')
        self.assertEqual(self.apply(preview, token, rows=rows, plans=plans)['status'], 'blocked')
        tail, fresh = self.approve(self.preview(rows=rows[-1:], plans=plans[-1:]))
        self.assertEqual(self.apply(tail, fresh, rows=rows[-1:], plans=plans[-1:])['send_count'], 1)
        self.assertEqual(self.count(), 4)

    def test_reissue_revokes_old_token_and_wrong_review_digest(self):
        preview, old = self.approve()
        self.assertEqual(issue_confirmation(preview['plan_file'], self.root, reviewed_digest='bad',
                         reviewer='human', credential_stream=io.StringIO())['status'], 'blocked')
        _, fresh = self.approve(preview)
        self.assertEqual(self.apply(preview, old)['status'], 'blocked')
        self.assertEqual(self.apply(preview, fresh)['status'], 'ok')
        self.assertEqual(self.count(), 1)

    def test_exclusive_lock_and_concurrent_consumption(self):
        preview, token = self.approve()
        with _state(self.root):
            self.assertEqual(self.apply(preview, token)['reason'], 'executor_busy')
        self.assertEqual(self.count(), 0)
        barrier, results, failures = threading.Barrier(2), [], []
        options = dict(apply=True, simulate=True, confirm_stdin=True, plan=preview['plan_file'])
        def worker():
            try:
                barrier.wait(timeout=5)
                results.append(run(self.command, options, self.rows, self.plans, self.root))
            except BaseException as exc:
                failures.append(exc)
        with patch('sys.stdin', io.StringIO(token + token)):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertTrue(all(not t.is_alive() for t in threads))
        self.assertFalse(failures)
        self.assertEqual(sum(x['status'] == 'ok' for x in results), 1)
        self.assertEqual(self.count(), 1)

    def test_tampered_unknown_and_symlink_plans_refused(self):
        preview = self.preview()
        value = json.loads(Path(preview['plan_file']).read_text())
        value['safety_plan']['command'] = 'stock set'
        tamper = Path(self.tmp.name) / 'tamper.json'
        tamper.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            review_plan(tamper, self.root)
        self.assertEqual(review_plan(preview['plan_file'], Path(self.tmp.name) / 'unknown')['status'], 'blocked')
        link = Path(self.tmp.name) / 'link'
        link.symlink_to(preview['plan_file'])
        with self.assertRaises(ValueError):
            review_plan(link, self.root)
        dirlink = Path(self.tmp.name) / 'dirlink'
        dirlink.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            run(self.command, {}, self.rows, self.plans, dirlink)

    def test_each_explicit_w_verb_preview_counts_zero(self):
        for command in sorted(WRITE_COMMANDS):
            with self.subTest(command=command):
                self.assertEqual(run(command, {}, self.rows, self.plans, self.root)['status'], 'preview')
        self.assertEqual(self.count(), 0)

    def test_cli_review_inspect_recover_and_private_pipe_issue(self):
        preview = self.preview()
        for tail in (['review', '--plan', preview['plan_file']], ['inspect'], ['recover']):
            with self.subTest(tail=tail), patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(main(['--state-dir', str(self.root)] + tail), 0)
                self.assertEqual(json.loads(output.getvalue())['status'], 'ok')
        readfd, writefd = os.pipe()
        args = ['--state-dir', str(self.root), 'issue', '--plan', preview['plan_file'],
                '--reviewed-digest', preview['plan_digest'], '--reviewer', 'human', '--credential-fd', str(writefd)]
        try:
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(main(args), 0)
                public = output.getvalue()
            token = os.read(readfd, 256).decode('ascii')
            self.assertNotIn(token.strip(), public)
            self.assertEqual(self.apply(preview, token)['status'], 'ok')
        finally:
            os.close(readfd)
            os.close(writefd)
        with tempfile.TemporaryFile() as file:
            args[-1] = str(file.fileno())
            with patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(main(args), 2)

    def test_bad_flags_fault_names_nonfinite_json_and_poll_limits(self):
        with self.assertRaises(ValueError):
            self.preview(options={'apply': 'true'})
        preview, token = self.approve()
        with self.assertRaises(ValueError):
            self.apply(preview, token, simulate_fault='retry')
        bad = copy.deepcopy(self.plans)
        bad[0]['request']['price'] = float('nan')
        with self.assertRaises(ValueError):
            self.preview(plans=bad)
        for timeout, interval in ((-1, 1), (3601, 1), (0, 0), (True, 1), ('nan', 1)):
            with self.assertRaises(ValueError):
                recover(self.root, timeout=timeout, interval=interval)
        self.assertEqual(self.count(), 0)
        pending = self.apply(preview, token, simulate_fault='timeout')
        result = recover(self.root, pending['batch_id'], timeout=0)
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(result['reason'], 'readback_timeout_not_failure')
        self.assertEqual(result['polling']['attempts'], 1)

    def test_bounded_backoff_without_real_wait(self):
        preview, token = self.approve()
        pending = self.apply(preview, token, simulate_fault='timeout')
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        with patch('safety.recovery.time.monotonic', side_effect=lambda: clock[0]), \
             patch('safety.recovery.time.sleep', side_effect=sleep) as wait:
            result = recover(self.root, pending['batch_id'], timeout=4, interval=1)
        self.assertEqual(result['status'], 'pending')
        self.assertEqual([call.args[0] for call in wait.call_args_list], [1.0, 2.0, 1.0])
        self.assertEqual(result['polling']['attempts'], 4)
        self.assertEqual(result['send_count'], 1)


if __name__ == '__main__':
    unittest.main()
