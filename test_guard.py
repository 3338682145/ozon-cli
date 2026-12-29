"""Offline gate tests. Every transport is injected; HOME is always temporary."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

import guard


class FakeGateway:
    def __init__(self):
        self.store = 'shop'
        self._env = {'OZON_CLI_STORE': 'shop', 'OZON_CLIENT_ID': 'synthetic-account',
                     'OZON_API_KEY': 'synthetic-secret-not-a-real-key'}
        self.calls = 0
        self.reads = 0
        self.error = None
        self.crash = False
        self.lock = threading.Lock()
        self.before_send = None
        self.receipt = {'result': {'task_id': '12345'}, 'campaignId': '678',
                        'private_payload': 'do-not-store-receipt'}

    def describe(self, op):
        return {'operation_id': op, 'api': 'seller', 'method': 'POST',
                'path': '/synthetic/set', 'safety': 'write'}

    def submit(self, op, params):
        with self.lock:
            self.calls += 1
        if self.before_send:
            self.before_send()
        if self.crash:
            raise KeyboardInterrupt()
        if self.error:
            raise self.error
        return copy.deepcopy(self.receipt)


class FakeModule:
    WRITES = {'price set', 'price reset'}

    def __init__(self):
        self.current = '10'
        self.verified = True
        self.verify_error = False
        self.barrier = None
        self.prepares = 0
        self.extra = {}

    def prepare(self, g, command, opts):
        self.prepares += 1
        g.reads += 1
        if self.barrier:
            self.barrier.wait(timeout=5)
        return {'op': 'SyntheticSet', 'params': {'price': opts.get('price', '11')},
                'target': opts.get('target', 'product:123'),
                'before': {'price': self.current}, **self.extra}

    def verify(self, g, plan, receipt):
        g.reads += 1
        if self.verify_error:
            raise OSError('sensitive-read-error')
        return self.verified


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.env = patch.dict(os.environ, {'HOME': self.home.name,
                                          'OZON_LITE_ENABLE_WRITES': '1'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.contract_calls = []
        def require(op, description):
            self.contract_calls.append((op, description))
            if description.get('operation_id') != op:
                raise ValueError('sensitive-contract-error')
        self.contract = types.ModuleType('contracts')
        self.contract.require = require
        self.modules = patch.dict(sys.modules, {'contracts': self.contract})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.g = FakeGateway()
        self.module = FakeModule()
        self.opts = {'price': '11'}

    def execute(self, **kwargs):
        return guard.execute(self.g, self.module, 'price set', self.opts,
                             store='shop', **kwargs)

    def preview(self):
        result = self.execute()
        self.assertEqual(result['status'], 'preview', result)
        return result

    def apply(self, preview, **kwargs):
        return self.execute(apply=True, stdin=io.StringIO(preview['confirmation'] + '\n'), **kwargs)

    def database(self):
        return Path(self.home.name) / guard._DIRECTORY / guard._DATABASE

    def rows(self, table):
        with closing(sqlite3.connect(self.database())) as db:
            return db.execute('SELECT * FROM ' + table).fetchall()

    def test_normal_preview_apply_and_read_only_status(self):
        preview = self.preview()
        self.assertEqual(preview['plan']['before'], {'price': '10'})
        self.assertEqual(preview['plan']['params'], {'price': '11'})
        self.assertEqual(len(preview['token']), 43)
        self.assertEqual(self.g.calls, 0)
        self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'pending')
        self.assertEqual(self.apply(preview)['status'], 'verified')
        self.assertEqual(self.g.calls, 1)
        self.assertEqual(self.module.prepares, 2)
        self.assertEqual(len(self.contract_calls), 2)
        self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'verified')
        self.assertEqual([row[2] for row in self.rows('audit')], ['pending', 'sending', 'verified'])
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 1)

    def test_machine_preview_is_redacted_and_never_opens_storage(self):
        with patch.object(guard, '_connect', side_effect=AssertionError('storage opened')):
            first = self.execute(preview_only=True)
            second = self.execute(preview_only=True)
        self.assertEqual(first, second)
        self.assertEqual(first['status'], 'preview')
        self.assertTrue(first['preview_only'])
        self.assertEqual(first['plan']['op'], 'SyntheticSet')
        self.assertEqual(first['plan']['target_hash'], guard._digest('product:123'))
        self.assertEqual(first['plan']['plan_hash'], guard._digest({
            'op': 'SyntheticSet', 'params': {'price': '11'},
            'target': 'product:123', 'before': {'price': '10'}}))
        self.assertNotIn('product:123', json.dumps(first))
        for key in ('intent_id', 'token', 'confirmation', 'expires_at'):
            self.assertNotIn(key, first)
        self.assertFalse(self.database().parent.exists())
        self.assertEqual(self.g.calls, 0)
        self.preview()

    def test_machine_preview_does_not_mutate_or_reserve_existing_intents(self):
        preview = self.preview()
        before = self.database().read_bytes()
        result = self.execute(preview_only=True)
        self.assertTrue(result['preview_only'])
        self.assertEqual(self.database().read_bytes(), before)
        self.assertEqual(self.apply(preview)['status'], 'verified')
        self.assertEqual(self.g.calls, 1)

    def test_machine_preview_rejects_apply_and_invalid_flag_before_reads(self):
        for flags in ({'preview_only': True, 'apply': True},
                      {'preview_only': 1}, {'preview_only': 'true'}):
            self.assertEqual(self.execute(**flags), {'status': 'rejected'})
        self.assertEqual(self.module.prepares, 0)
        self.assertFalse(self.database().parent.exists())
        self.module.extra = {'before': {'token': 'sensitive'}}
        self.assertEqual(self.execute(preview_only=True), {'status': 'rejected'})
        self.assertFalse(self.database().parent.exists())
        self.assertEqual(self.g.calls, 0)

    def test_switch_only_gates_apply_and_does_not_consume_preview(self):
        with patch.dict(os.environ, {}, clear=True):
            os.environ['HOME'] = self.home.name
            preview = self.preview()
        prepares = self.module.prepares
        for value in ('', 'true', '01', ' 1', '0'):
            with self.subTest(value=value), patch.dict(os.environ, {'OZON_LITE_ENABLE_WRITES': value}):
                self.assertEqual(self.apply(preview)['status'], 'rejected')
                self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'pending')
                self.assertEqual(self.execute()['status'], 'pending')
        self.assertEqual(self.module.prepares, prepares + 5)
        self.assertEqual(self.g.calls, 0)
        self.assertEqual(self.apply(preview)['status'], 'verified')

    def test_switch_disabled_during_prepare_keeps_preview_pending(self):
        preview = self.preview()
        prepare = self.module.prepare
        def disable(*args):
            plan = prepare(*args)
            os.environ['OZON_LITE_ENABLE_WRITES'] = '0'
            return plan
        with patch.object(self.module, 'prepare', side_effect=disable):
            self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'pending')
        os.environ['OZON_LITE_ENABLE_WRITES'] = '1'
        self.assertEqual(self.apply(preview)['status'], 'verified')

    def test_binding_before_any_read(self):
        for env in ({}, {'OZON_CLI_STORE': 'other'},
                    {'OZON_CLI_STORE': 'shop', 'OZON_CLIENT_ID': 'x', 'OZON_API_KEY': ' '}):
            self.g._env = env
            self.assertEqual(self.execute()['status'], 'rejected')
        self.assertEqual(self.module.prepares, 0)
        self.assertEqual(guard.execute(self.g, self.module, 'price set', {}, store=None)['status'], 'rejected')

    def test_gateway_snapshot_not_global_credentials(self):
        with patch.dict(os.environ, {'OZON_CLI_STORE': 'elsewhere', 'OZON_API_KEY': 'unrelated'}):
            self.preview()

    def test_api_specific_credentials_required(self):
        self.g.describe = lambda op: {'operation_id': op, 'api': 'performance'}
        self.assertEqual(self.execute()['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_contract_failure_is_redacted(self):
        def fail(*args):
            raise ValueError('sensitive-contract-error')
        self.contract.require = fail
        result = self.execute()
        self.assertEqual(result, {'status': 'rejected'})
        self.assertNotIn('sensitive', json.dumps(result))
        self.assertFalse(self.database().exists())

    def test_full_plan_current_state_and_optional_fields_are_bound(self):
        preview = self.preview()
        self.module.current = '12'
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)
        preview = self.preview()
        self.module.extra = {'warehouse': 'new-warehouse'}
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_parameters_are_bound(self):
        preview = self.preview()
        self.opts['price'] = '99'
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_operation_and_command_are_bound(self):
        preview = self.preview()
        result = guard.execute(self.g, self.module, 'price reset', self.opts, store='shop',
                               apply=True, stdin=io.StringIO(preview['confirmation'] + '\n'))
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_secret_rotation_invalidates_approval(self):
        preview = self.preview()
        self.g._env['OZON_API_KEY'] = 'different-synthetic-secret'
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_store_mismatch_and_status_isolation(self):
        preview = self.preview()
        self.assertEqual(guard.status('different', preview['intent_id'])['status'], 'rejected')
        self.g.store = 'different'
        self.g._env['OZON_CLI_STORE'] = 'different'
        result = guard.execute(self.g, self.module, 'price set', self.opts, store='different',
                               apply=True, stdin=io.StringIO(preview['confirmation'] + '\n'))
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_expiry_boundary_and_clock_rollback(self):
        with patch.object(guard.time, 'time', return_value=10000):
            preview = self.preview()
        with patch.object(guard.time, 'time', return_value=10000 + guard.TTL):
            self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'rejected')
            self.assertEqual(self.apply(preview)['status'], 'rejected')
            newer = self.preview()
        with patch.object(guard.time, 'time', return_value=9999):
            self.assertEqual(self.apply(newer)['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_stdin_phrase_is_required_and_exact(self):
        preview = self.preview()
        for line in ('yes\n', preview['token'] + '\n', ' ' + preview['confirmation'] + '\n',
                     preview['confirmation'] + ' trailing\n', 'x' * 300):
            self.assertEqual(self.execute(apply=True, stdin=io.StringIO(line))['status'], 'rejected')
        self.assertEqual(self.execute(apply=True)['status'], 'rejected')
        self.assertEqual(self.apply(preview)['status'], 'verified')

    def test_reads_only_one_stdin_line(self):
        preview = self.preview()
        stream = io.StringIO(preview['confirmation'] + '\nsecond-line\n')
        self.assertEqual(self.execute(apply=True, stdin=stream)['status'], 'verified')
        self.assertEqual(stream.read(), 'second-line\n')

    def test_forged_token_does_not_consume_correct_one(self):
        preview = self.preview()
        fake = copy.deepcopy(preview)
        fake['confirmation'] = 'APPLY ' + preview['intent_id'] + ' ' + 'A' * 43
        self.assertEqual(self.apply(fake)['status'], 'rejected')
        self.assertEqual(self.apply(preview)['status'], 'verified')
        self.assertEqual(self.g.calls, 1)

    def test_pending_blocks_same_target_but_not_different_target(self):
        preview = self.preview()
        result = self.execute()
        self.assertEqual(result, {'status': 'pending', 'intent_id': preview['intent_id']})
        self.assertNotIn('token', result)
        self.opts['target'] = 'product:other'
        self.preview()
        self.assertEqual(self.g.calls, 0)

    def alias_gateway(self, store='alias', client_id=None):
        g = FakeGateway()
        g.store = store
        g._env['OZON_CLI_STORE'] = store
        if client_id is not None:
            g._env['OZON_CLIENT_ID'] = client_id
        return g

    def execute_gateway(self, g, preview=None):
        return guard.execute(g, self.module, 'price set', self.opts, store=g.store,
                             apply=preview is not None,
                             stdin=io.StringIO(preview['confirmation'] + '\n') if preview else None)

    def test_alias_pending_blocks_preview_and_cannot_use_original_confirmation(self):
        preview = self.preview()
        alias = self.alias_gateway()
        self.assertEqual(self.execute_gateway(alias),
                         {'status': 'pending', 'intent_id': preview['intent_id']})
        self.assertEqual(self.execute_gateway(alias, preview)['status'], 'rejected')
        self.assertEqual(guard.status('alias', preview['intent_id'])['status'], 'rejected')
        self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'pending')
        self.assertEqual(self.apply(preview)['status'], 'verified')
        self.assertEqual((self.g.calls, alias.calls), (1, 0))

    def test_alias_rotation_and_extra_credentials_do_not_change_identity_lock(self):
        preview = self.preview()
        alias = self.alias_gateway()
        alias._env.update(OZON_API_KEY='rotated-synthetic-key',
                          OZON_PERFORMANCE_CLIENT_ID='extra-synthetic-account',
                          OZON_PERFORMANCE_CLIENT_SECRET='extra-synthetic-secret')
        self.assertEqual(self.execute_gateway(alias)['status'], 'pending')
        self.assertEqual(len(self.rows('intents')), 1)
        self.assertEqual(self.execute_gateway(alias, preview)['status'], 'rejected')
        # Complete credential binding is still required for old approval.
        self.g._env.update(alias._env, OZON_CLI_STORE='shop')
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual((self.g.calls, alias.calls), (0, 0))
        self.assertEqual(self.execute_gateway(alias)['status'], 'preview')

    def test_unrelated_credential_rotation_invalidates_old_confirmation(self):
        self.g._env.update(OZON_PERFORMANCE_CLIENT_ID='extra-synthetic-account',
                           OZON_PERFORMANCE_CLIENT_SECRET='extra-synthetic-secret')
        preview = self.preview()
        identity = self.rows('intent_accounts')[0][1]
        self.g._env['OZON_PERFORMANCE_CLIENT_SECRET'] = 'rotated-extra-secret'
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.preview()
        self.assertEqual({row[1] for row in self.rows('intent_accounts')}, {identity})
        self.assertEqual(self.g.calls, 0)

    def test_unknown_blocks_alias_after_key_and_extra_account_rotation(self):
        preview = self.preview()
        self.g.error = TimeoutError('synthetic-disconnect')
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        alias = self.alias_gateway()
        alias._env.update(OZON_API_KEY='rotated-synthetic-key',
                          OZON_PERFORMANCE_CLIENT_ID='another-extra-account',
                          OZON_PERFORMANCE_CLIENT_SECRET='another-extra-secret')
        with patch.object(guard.time, 'time', return_value=preview['expires_at'] + 100000):
            self.assertEqual(self.execute_gateway(alias)['status'], 'unknown')
        self.assertEqual(self.execute_gateway(alias, preview)['status'], 'rejected')
        self.assertEqual((self.g.calls, alias.calls), (1, 0))
        self.assertEqual(len(self.rows('intents')), 1)

    def test_sending_blocks_alias_before_transport_completes(self):
        preview = self.preview()
        alias = self.alias_gateway()
        # A second connection cannot acquire the lock while transport runs.
        def while_sending():
            self.assertEqual(guard.inspect_intent('shop', preview['intent_id']),
                             {'status': 'rejected', 'complete': False})
            with self.assertRaises(BlockingIOError):
                guard._connect(nonblocking=True)
        self.g.before_send = while_sending
        self.assertEqual(self.apply(preview)['status'], 'verified')
        self.assertEqual((self.g.calls, alias.calls), (1, 0))

    def test_different_accounts_are_independent_but_same_store_still_blocks(self):
        preview = self.preview()
        other = self.alias_gateway(client_id='different-synthetic-account')
        independent = self.execute_gateway(other)
        self.assertEqual(independent['status'], 'preview')
        same_store = self.alias_gateway(store='shop', client_id='third-synthetic-account')
        self.assertEqual(self.execute_gateway(same_store)['status'], 'pending')
        self.g.error = TimeoutError('synthetic-disconnect')
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.execute_gateway(other, independent)['status'], 'verified')
        self.assertEqual(self.execute_gateway(same_store)['status'], 'unknown')
        self.assertEqual((self.g.calls, other.calls, same_store.calls), (1, 1, 0))

    def test_identity_is_namespaced_by_actual_write_api(self):
        self.preview()
        performance = self.alias_gateway()
        performance._env.update(OZON_PERFORMANCE_CLIENT_ID=performance._env['OZON_CLIENT_ID'],
                                OZON_PERFORMANCE_CLIENT_SECRET='synthetic-performance-secret')
        describe = performance.describe
        performance.describe = lambda op: {**describe(op), 'api': 'performance'}
        result = self.execute_gateway(performance)
        self.assertEqual(result['status'], 'preview')
        self.assertEqual(len({row[1] for row in self.rows('intent_accounts')}), 2)
        self.assertEqual(self.execute_gateway(performance, result)['status'], 'verified')
        self.assertEqual(self.g.calls, 0)

    def test_stable_identity_persists_only_digest_of_selected_api_and_client(self):
        self.g._env.update(OZON_PERFORMANCE_CLIENT_ID='unrelated-synthetic-account',
                           OZON_PERFORMANCE_CLIENT_SECRET='unrelated-synthetic-secret')
        preview = self.preview()
        rows = self.rows('intent_accounts')
        self.assertEqual(rows, [(preview['intent_id'], guard._digest(
            {'api': 'seller', 'client_id': self.g._env['OZON_CLIENT_ID']}))])
        self.assertEqual(len(rows[0][1]), 64)
        raw = self.database().read_bytes()
        for key in ('OZON_CLIENT_ID', 'OZON_API_KEY', 'OZON_PERFORMANCE_CLIENT_ID',
                    'OZON_PERFORMANCE_CLIENT_SECRET'):
            self.assertNotIn(self.g._env[key].encode(), raw)

    def test_api_change_cannot_reuse_confirmation_with_same_credentials(self):
        self.g._env.update(OZON_PERFORMANCE_CLIENT_ID=self.g._env['OZON_CLIENT_ID'],
                           OZON_PERFORMANCE_CLIENT_SECRET='synthetic-performance-secret')
        preview = self.preview()
        describe = self.g.describe
        self.g.describe = lambda op: {**describe(op), 'api': 'performance'}
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_apply_also_checks_other_alias_account_locks(self):
        preview = self.preview()
        other = self.alias_gateway(client_id='different-synthetic-account')
        second = self.execute_gateway(other)
        self.assertEqual(second['status'], 'preview')
        # Simulate conflicting pre-existing data: valid confirmation is not enough.
        with closing(sqlite3.connect(self.database())) as db:
            db.execute('UPDATE intent_accounts SET identity=(SELECT identity FROM '
                       'intent_accounts WHERE intent_id=?) WHERE intent_id=?',
                       (preview['intent_id'], second['intent_id']))
            db.commit()
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)
        self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'pending')

    def test_legacy_active_intents_fail_closed_after_schema_upgrade(self):
        preview = self.preview()
        self.g.error = TimeoutError('synthetic-disconnect')
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        with closing(sqlite3.connect(self.database())) as db:
            db.execute('DROP TABLE intent_accounts')
            db.commit()
        alias = self.alias_gateway(client_id='different-synthetic-account')
        self.assertEqual(self.execute_gateway(alias)['status'], 'unknown')
        self.assertEqual(self.rows('intent_accounts'), [])
        self.assertEqual((self.g.calls, alias.calls), (1, 0))
        self.opts['target'] = 'another-target'
        self.assertEqual(self.execute_gateway(alias)['status'], 'preview')

    def test_concurrent_alias_previews_create_one_account_lock(self):
        alias = self.alias_gateway()
        alias._env['OZON_API_KEY'] = 'rotated-synthetic-key'
        self.module.barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.execute), pool.submit(self.execute_gateway, alias)]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual(sorted(result['status'] for result in results), ['pending', 'preview'])
        self.assertEqual(results[0]['intent_id'], results[1]['intent_id'])
        self.assertEqual(len(self.rows('intents')), 1)
        self.assertEqual(len(self.rows('intent_accounts')), 1)
        self.assertEqual((self.g.calls, alias.calls), (0, 0))

    def test_disconnect_is_unknown_no_retry_and_blocks_new_action(self):
        preview = self.preview()
        self.g.error = TimeoutError('sensitive-transport-error')
        result = self.apply(preview)
        self.assertEqual(result['status'], 'unknown')
        self.assertNotIn('sensitive', json.dumps(result))
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.opts['price'] = 'different-price'
        self.assertEqual(self.execute()['status'], 'unknown')
        self.assertEqual(self.g.calls, 1)
        with patch.object(guard.time, 'time', return_value=preview['expires_at'] + 100000):
            self.assertEqual(self.execute()['status'], 'unknown')

    def test_failed_or_uncertain_readback_is_not_success(self):
        self.module.verified = False
        preview = self.preview()
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.g.calls, 1)
        self.opts['target'] = 'another-target'
        self.module.verify_error = True
        preview = self.preview()
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.g.calls, 2)

    def test_receipt_identifiers_survive_failed_readback_and_status_never_resends(self):
        for receipt in ({'result': {'task_id': '12345'}, 'campaignId': 678},
                        {'task_id': 12345, 'campaignId': '678'}):
            with self.subTest(receipt=receipt):
                self.opts['target'] = 'product:' + str(self.g.calls)
                self.g.receipt = {**receipt, 'private_payload': 'do-not-store-receipt'}
                self.module.verify_error = True
                preview = self.preview()
                result = self.apply(preview)
                self.assertEqual(result['status'], 'unknown')
                self.assertEqual(result['task_id'], 12345)
                self.assertEqual(result['campaignId'], 678)
                calls = self.g.calls
                for _ in range(3):
                    saved = guard.status('shop', preview['intent_id'])
                    self.assertEqual(saved['task_id'], 12345)
                    self.assertEqual(saved['campaignId'], 678)
                    self.assertNotIn('private_payload', saved)
                self.assertEqual(self.g.calls, calls)
                self.assertNotIn(b'do-not-store-receipt', self.database().read_bytes())

    def test_invalid_receipt_ids_are_not_exposed(self):
        for value in (True, 0, -1, 'synthetic-task', '12.3', 'secret', None):
            self.assertEqual(guard._receipt_ids({'task_id': value, 'campaignId': value},
                                              {'params': {}}), {})
        self.assertEqual(guard._receipt_ids({'result': {'task_id': 'bad'}, 'task_id': '12'},
                                          {'params': {'campaignId': '34'}}),
                         {'task_id': 12, 'campaignId': 34})

    def test_binding_changed_during_confirmation_prevents_submit(self):
        preview = self.preview()
        gateway = self.g
        class ChangedInput:
            def readline(self, size):
                gateway._env['OZON_API_KEY'] = 'rotated-synthetic-key'
                return preview['confirmation'] + '\n'
        self.assertEqual(self.execute(apply=True, stdin=ChangedInput())['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_binding_changed_during_readback_is_not_verified(self):
        preview = self.preview()
        def verify(*args):
            self.g._env['OZON_API_KEY'] = 'rotated-synthetic-key'
            return True
        with patch.object(self.module, 'verify', side_effect=verify):
            result = self.apply(preview)
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(result['task_id'], 12345)

    def test_truthy_verification_is_not_success(self):
        self.module.verified = {'ok': True}
        self.assertEqual(self.apply(self.preview())['status'], 'unknown')

    def test_wait_keeps_lock_and_stops_before_another_read_if_account_changes(self):
        self.module.extra = {'op': 'ProductAPI_ImportProductsV3'}
        preview = self.preview()
        observed = []

        def change_account(_):
            observed.append((guard.status('shop', preview['intent_id'])['status'],
                             self.rows('intents')[0][-1], self.rows('audit')[-1][2],
                             self.rows('receipts')[0][1]))
            self.g._env['OZON_CLIENT_ID'] = 'different-account'

        def verify(*args, wait):
            wait(1)
            observed.append('read again')
            return True

        with patch.object(self.module, 'verify', side_effect=verify), patch(
                'guard.time.sleep', side_effect=change_account):
            result = self.apply(preview)
        self.assertEqual(observed, [('rejected', 'sending', 'waiting', '12345')])
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(self.g.calls, 1)

    def test_sending_is_committed_before_transport_and_crash_is_uncertain(self):
        preview = self.preview()
        def inspect():
            # Local inspection fails closed while a request owns the process lock.
            self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'rejected')
            self.assertEqual(self.rows('intents')[0][-1], 'sending')
            self.assertEqual(self.rows('audit')[-1][2], 'sending')
        self.g.before_send = inspect
        self.g.crash = True
        with self.assertRaises(KeyboardInterrupt):
            self.apply(preview)
        self.assertEqual(guard.status('shop', preview['intent_id'])['status'], 'unknown')
        self.g.crash = False
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.g.calls, 1)

    def test_concurrent_apply_consumes_once(self):
        preview = self.preview()
        self.module.barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.apply, preview) for _ in range(2)]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual(self.g.calls, 1)
        self.assertEqual(sum(result['status'] == 'verified' for result in results), 1)
        self.assertTrue(all(result['status'] in ('verified', 'unknown', 'rejected') for result in results))

    def test_connect_serializes_before_mkdir_and_releases_after_initialization(self):
        mkdir = Path.mkdir
        open_file = os.open
        observed = []

        def checked_mkdir(path, *args, **kwargs):
            self.assertTrue(guard._CONNECT_LOCK.locked())
            observed.append('mkdir')
            return mkdir(path, *args, **kwargs)

        def checked_open(path, *args, **kwargs):
            if path == 'guard.lock':
                self.assertTrue(guard._CONNECT_LOCK.locked())
                observed.append('lock')
            return open_file(path, *args, **kwargs)

        with patch.object(Path, 'mkdir', new=checked_mkdir), \
                patch.object(guard.os, 'open', side_effect=checked_open):
            with closing(guard._connect()) as db:
                self.assertEqual(observed, ['mkdir', 'lock'])
                # Initialization lock is released, but the process lock remains
                # owned by this connection until close.
                self.assertFalse(guard._CONNECT_LOCK.locked())
                self.assertIsNotNone(db._lock_fd)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM intents').fetchone()[0], 0)
            self.assertIsNone(db._lock_fd)

    def test_lock_open_failure_releases_initialization_lock_without_retry(self):
        open_file = os.open
        attempts = []

        def failed_open(path, *args, **kwargs):
            if path == 'guard.lock':
                attempts.append(path)
                raise FileNotFoundError(2, 'synthetic-lock-open-failure')
            return open_file(path, *args, **kwargs)

        with patch.object(guard.os, 'open', side_effect=failed_open):
            self.assertEqual(self.execute(), {'status': 'rejected'})
        self.assertEqual(attempts, ['guard.lock'])
        self.assertFalse(guard._CONNECT_LOCK.locked())
        self.assertEqual(self.g.calls, 0)
        self.preview()

    def test_concurrent_previews_create_one_pending_intent(self):
        self.module.barrier = threading.Barrier(2)
        connect = guard._connect
        diagnostics = []
        diagnostic_lock = threading.Lock()

        def diagnosed_connect(*args, **kwargs):
            try:
                return connect(*args, **kwargs)
            except Exception as exc:
                # Test-only metadata: never expose exception text, paths or locals.
                frames = []
                tb = exc.__traceback__
                while tb is not None:
                    frames.append((tb.tb_frame.f_code.co_name, tb.tb_lineno))
                    tb = tb.tb_next
                with diagnostic_lock:
                    diagnostics.append({'type': type(exc).__name__,
                                        'errno': getattr(exc, 'errno', None),
                                        'frames': frames})
                raise

        with patch.object(guard, '_connect', side_effect=diagnosed_connect):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(self.execute) for _ in range(2)]
                results = [future.result(timeout=10) for future in futures]
        detail = {'statuses': [result['status'] for result in results],
                  'connect_errors': diagnostics}
        self.assertEqual(sorted(result['status'] for result in results),
                         ['pending', 'preview'], detail)
        self.assertEqual(diagnostics, [], detail)
        self.assertEqual(len(self.rows('intents')), 1)
        self.assertEqual(self.g.calls, 0)

    def test_database_and_audit_do_not_contain_tokens_credentials_or_receipts(self):
        preview = self.preview()
        self.apply(preview)
        raw = self.database().read_bytes()
        for value in (preview['token'], preview['confirmation'], self.g._env['OZON_API_KEY'],
                      self.g._env['OZON_CLIENT_ID'], 'do-not-store-receipt', 'product:123'):
            self.assertNotIn(value.encode(), raw)
        self.assertEqual(self.database().stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.database().parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn(preview['token'], json.dumps(guard.status('shop', preview['intent_id'])))

    def test_private_directory_and_database_symlinks_rejected(self):
        root = Path(self.home.name) / guard._DIRECTORY
        other = Path(self.home.name) / 'other'
        other.mkdir(mode=0o700)
        root.symlink_to(other, target_is_directory=True)
        self.assertEqual(self.execute()['status'], 'rejected')
        root.unlink()
        root.mkdir(mode=0o700)
        (root / guard._DATABASE).symlink_to(other / 'missing')
        self.assertEqual(self.execute()['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_lock_symlinks_and_insecure_modes_rejected(self):
        root = Path(self.home.name) / guard._DIRECTORY
        root.mkdir(mode=0o700)
        other = Path(self.home.name) / 'other-lock'
        other.touch(mode=0o600)
        lock = root / 'guard.lock'
        lock.symlink_to(other)
        self.assertEqual(self.execute()['status'], 'rejected')
        lock.unlink()
        lock.touch(mode=0o600)
        lock.chmod(0o644)
        self.assertEqual(self.execute()['status'], 'rejected')
        self.assertEqual(self.g.calls, 0)

    def test_receipt_persistence_failure_still_returns_identifiers(self):
        preview = self.preview()
        with patch.object(guard, '_save_receipt', side_effect=OSError('sensitive-disk-error')):
            result = self.apply(preview)
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(result['task_id'], 12345)
        self.assertEqual(result['campaignId'], 678)
        self.assertNotIn('sensitive', json.dumps(result))
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.g.calls, 1)

    def test_insecure_directory_or_database_rejected(self):
        root = Path(self.home.name) / guard._DIRECTORY
        root.mkdir(mode=0o700)
        root.chmod(0o755)
        self.assertEqual(self.execute()['status'], 'rejected')
        root.chmod(0o700)
        self.preview()
        self.database().chmod(0o644)
        self.assertEqual(self.execute()['status'], 'rejected')

    def test_status_never_creates_storage(self):
        self.assertEqual(guard.status('shop', '0' * 32)['status'], 'rejected')
        self.assertFalse((Path(self.home.name) / guard._DIRECTORY).exists())
        self.assertEqual(guard.status('../unsafe', '../unsafe')['status'], 'rejected')

    def test_invalid_plan_or_credential_material_never_previewed(self):
        for extra in ({'target': ''}, {'before': float('nan')}, {'token': 'secret'},
                      {'before': {'nested': self.g._env['OZON_API_KEY']}},
                      {'params': []}, {'before': {'Api-Key': 'bad'}}):
            self.module.extra = extra
            self.assertEqual(self.execute()['status'], 'rejected')
        self.assertFalse(self.database().exists())

    def test_storage_failure_after_send_keeps_sending_and_blocks_retry(self):
        preview = self.preview()
        with patch.object(guard, '_finish', side_effect=OSError('sensitive-disk-error')):
            self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.rows('intents')[0][-1], 'sending')
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.g.calls, 1)


class ReconciliationTests(unittest.TestCase):
    setUp = GuardTests.setUp
    execute = GuardTests.execute
    preview = GuardTests.preview
    apply = GuardTests.apply
    database = GuardTests.database
    rows = GuardTests.rows

    def uncertain(self, crash=False):
        preview = self.preview()
        if crash:
            self.g.crash = True
            with self.assertRaises(KeyboardInterrupt):
                self.apply(preview)
        else:
            self.module.verify_error = True
            self.assertEqual(self.apply(preview)['status'], 'unknown')
        return preview

    def tty(self, text):
        class TTY(io.StringIO):
            def isatty(self):
                return True

            def fileno(self):
                return 123
        return TTY(text)

    def phrase(self, preview, conclusion='applied', evidence_hash='a' * 64):
        report = guard.inspect_intent('shop', preview['intent_id'])
        return (f'RESOLVE shop {preview["intent_id"]} {conclusion} '
                f'{evidence_hash} {report["evidence_snapshot"]}\n')

    def test_inspect_unknown_is_read_only_redacted_and_has_receipts(self):
        preview = self.uncertain()
        before = self.database().read_bytes()
        report = guard.inspect_intent('shop', preview['intent_id'])
        self.assertFalse(report['complete'])
        self.assertFalse(report['retry_allowed'])
        self.assertEqual(report['receipts'], {'task_id': 12345, 'campaignId': 678})
        self.assertEqual([r['state'] for r in report['audit']],
                         ['pending', 'sending', 'unknown'])
        self.assertIn('Independently', report['manual_check'])
        self.assertEqual(before, self.database().read_bytes())
        for private in (preview['token'], 'product:123', self.g._env['OZON_API_KEY']):
            self.assertNotIn(private, json.dumps(report))
        self.assertEqual(guard.inspect_intent('other', preview['intent_id']),
                         {'status': 'rejected', 'complete': False})
        self.assertEqual(self.g.calls, 1)

    def test_tty_evidence_closes_original_intent_and_requires_fresh_confirmation(self):
        preview = self.uncertain()
        phrase = self.phrase(preview)
        with patch.object(guard.os, 'isatty', return_value=True):
            result = guard.resolve_intent('shop', preview['intent_id'], self.tty(phrase))
        self.assertTrue(result['complete'])
        self.assertEqual(result['resolution']['conclusion'], 'applied')
        self.assertEqual(result['resolution']['evidence_hash'], 'a' * 64)
        self.assertEqual(self.rows('audit')[-1][2], 'resolved_applied')
        self.assertEqual(result['status'], 'resolved_applied')
        self.assertFalse(result['platform_verified'])
        self.assertEqual(result['resolution']['uid'], os.getuid())
        self.assertEqual(result['resolution']['at'], self.rows('audit')[-1][3])
        self.assertEqual(self.rows('intents')[0][-1], 'resolved_applied')
        self.assertEqual(guard.status('shop', preview['intent_id'])['status'],
                         'resolved_applied')
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        newer = self.preview()
        self.assertNotEqual(newer['intent_id'], preview['intent_id'])
        self.assertNotEqual(newer['token'], preview['token'])
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 1)
        self.module.verify_error = False
        self.assertEqual(self.apply(newer)['status'], 'verified')
        self.assertEqual(self.g.calls, 2)

    def test_crashed_sending_can_be_audit_closed_not_applied(self):
        preview = self.uncertain(crash=True)
        phrase = self.phrase(preview, conclusion='not_applied')
        with patch.object(guard.os, 'isatty', return_value=True):
            result = guard.resolve_intent('shop', preview['intent_id'], self.tty(phrase))
        self.assertTrue(result['complete'])
        self.assertEqual(result['status'], 'resolved_not_applied')
        self.assertEqual(result['receipts'], {})
        self.assertFalse(result['retry_allowed'])
        self.assertFalse(result['platform_verified'])
        self.assertEqual(self.apply(preview)['status'], 'rejected')
        self.assertEqual(self.g.calls, 1)
        self.preview()
        self.assertEqual(self.g.calls, 1)

    def test_repeated_resolution_is_not_success_and_does_not_write(self):
        preview = self.uncertain()
        phrase = self.phrase(preview)
        with patch.object(guard.os, 'isatty', return_value=True):
            self.assertTrue(guard.resolve_intent(
                'shop', preview['intent_id'], self.tty(phrase))['complete'])
            before = self.database().read_bytes()
            for line in (phrase, self.phrase(preview, conclusion='not_applied')):
                self.assertEqual(guard.resolve_intent(
                    'shop', preview['intent_id'], self.tty(line)),
                    {'status': 'rejected', 'complete': False})
            self.assertEqual(self.database().read_bytes(), before)
        self.assertTrue(guard.inspect_intent('shop', preview['intent_id'])['complete'])
        self.assertEqual(self.g.calls, 1)

    def test_failed_evidence_audit_keeps_original_target_locked(self):
        preview = self.uncertain()
        phrase = self.phrase(preview)
        with patch.object(guard.os, 'isatty', return_value=True), \
                patch.object(guard, '_event', side_effect=OSError('synthetic failure')):
            self.assertEqual(guard.resolve_intent(
                'shop', preview['intent_id'], self.tty(phrase)),
                {'status': 'rejected', 'complete': False})
        report = guard.inspect_intent('shop', preview['intent_id'])
        self.assertEqual(report['status'], 'unknown')
        self.assertIsNone(report['resolution'])
        self.assertEqual(self.execute()['status'], 'unknown')
        self.assertEqual(self.apply(preview)['status'], 'unknown')
        self.assertEqual(self.g.calls, 1)

    def test_legacy_audit_only_resolution_needs_fresh_human_confirmation(self):
        preview = self.uncertain()
        with closing(sqlite3.connect(self.database())) as db:
            db.execute('CREATE TABLE resolutions (intent_id TEXT PRIMARY KEY, '
                       'conclusion TEXT, evidence_hash TEXT, at REAL)')
            db.execute('INSERT INTO resolutions VALUES (?,?,?,?)',
                       (preview['intent_id'], 'applied', 'b' * 64, 123))
            db.execute('INSERT INTO audit(intent_id,state,at) VALUES (?,?,?)',
                       (preview['intent_id'], 'resolved_applied', 123))
            db.commit()
        report = guard.inspect_intent('shop', preview['intent_id'])
        self.assertFalse(report['complete'])
        self.assertIsNone(report['resolution']['uid'])
        self.assertEqual(self.execute()['status'], 'unknown')
        phrase = self.phrase(preview, conclusion='not_applied')
        with patch.object(guard.os, 'isatty', return_value=True):
            result = guard.resolve_intent('shop', preview['intent_id'], self.tty(phrase))
        self.assertTrue(result['complete'])
        self.assertEqual(result['status'], 'resolved_not_applied')
        self.assertEqual(result['resolution']['uid'], os.getuid())
        self.assertIn('resolved_applied', [r[2] for r in self.rows('audit')])
        self.assertEqual(self.apply(preview)['status'], 'rejected')

    def test_non_tty_bad_evidence_wrong_store_and_stale_snapshot_rejected(self):
        preview = self.uncertain()
        phrase = self.phrase(preview)
        self.assertFalse(guard.resolve_intent('shop', preview['intent_id'],
                                            io.StringIO(phrase))['complete'])
        with patch.object(guard.os, 'isatty', return_value=False):
            self.assertFalse(guard.resolve_intent('shop', preview['intent_id'],
                                                self.tty(phrase))['complete'])
        with patch.object(guard.os, 'isatty', return_value=True):
            for invalid in (phrase.replace('applied', 'maybe'),
                            phrase.replace('a' * 64, 'raw evidence'),
                            phrase.replace('RESOLVE shop ', 'RESOLVE other '),
                            phrase.replace(phrase.split()[-1], '0' * 64)):
                self.assertFalse(guard.resolve_intent('shop', preview['intent_id'],
                                                    self.tty(invalid))['complete'])
            with closing(sqlite3.connect(self.database())) as db:
                db.execute('INSERT INTO audit(intent_id,state,at) VALUES (?,?,?)',
                           (preview['intent_id'], 'unknown', 123))
                db.commit()
            self.assertFalse(guard.resolve_intent('shop', preview['intent_id'],
                                                self.tty(phrase))['complete'])
        self.assertNotIn('resolved_applied', [r[2] for r in self.rows('audit')])
        self.assertEqual(self.g.calls, 1)

    def test_active_send_and_readback_cannot_be_resolved(self):
        preview = self.preview()
        def blocked(*args):
            with patch.object(guard.os, 'isatty', return_value=True):
                result = guard.resolve_intent('shop', preview['intent_id'], self.tty(''))
            self.assertEqual(result, {'status': 'rejected', 'complete': False})
            with self.assertRaises(BlockingIOError):
                guard._connect(nonblocking=True)
            return True
        self.g.before_send = blocked
        with patch.object(self.module, 'verify', side_effect=blocked):
            self.assertEqual(self.apply(preview)['status'], 'verified')
        self.assertEqual(self.g.calls, 1)

    def test_resolution_rechecks_snapshot_after_confirmation(self):
        preview = self.uncertain()
        phrase = self.phrase(preview)
        database = self.database()
        class ChangedTTY(io.StringIO):
            def isatty(self):
                return True

            def fileno(self):
                return 123

            def readline(self, size):
                with closing(sqlite3.connect(database)) as db:
                    db.execute('INSERT INTO audit(intent_id,state,at) VALUES (?,?,?)',
                               (preview['intent_id'], 'unknown', 321))
                    db.commit()
                return phrase
        with patch.object(guard.os, 'isatty', return_value=True):
            result = guard.resolve_intent('shop', preview['intent_id'], ChangedTTY())
        self.assertEqual(result, {'status': 'rejected', 'complete': False})
        self.assertNotIn('resolved_applied', [r[2] for r in self.rows('audit')])

    def test_inspect_and_resolve_missing_storage_never_create_it(self):
        ident = '0' * 32
        self.assertFalse(guard.inspect_intent('shop', ident)['complete'])
        with patch.object(guard.os, 'isatty', return_value=True):
            self.assertFalse(guard.resolve_intent('shop', ident, self.tty(''))['complete'])
        self.assertFalse(self.database().parent.exists())

    def test_legacy_inspect_missing_optional_tables_does_not_migrate(self):
        preview = self.uncertain(crash=True)
        with closing(sqlite3.connect(self.database())) as db:
            db.execute('DROP TABLE receipts')
            db.execute('DROP TABLE intent_accounts')
            db.commit()
        before = self.database().read_bytes()
        report = guard.inspect_intent('shop', preview['intent_id'])
        self.assertEqual(report['receipts'], {})
        self.assertEqual(report['status'], 'sending')
        self.assertEqual(self.database().read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
