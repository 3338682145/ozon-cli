"""Offline machine adapter tests, including the real CLI dispatcher."""
import io
import json
import subprocess
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

import cli
import cli_args
import history
import machine


class Terminal(io.StringIO):
    def isatty(self):
        return True


class MachineTest(unittest.TestCase):
    def invoke(self, data=None, *, code=0, args=(), text=None, diagnostic='', entry=None, stdin=None):
        out, err = Terminal(), io.StringIO()

        def emit(argv, **streams):
            self.called_args = argv
            self.called_stdin = streams['stdin']
            streams['stdout'].write(json.dumps(data) if text is None else text)
            streams['stderr'].write(diagnostic)
            return code

        result = machine.run(entry or emit, list(args), stdin or io.StringIO(), out, err, {})
        self.assertEqual(err.getvalue(), '')
        envelope = json.loads(out.getvalue())
        self.assertEqual(result, envelope['exit_code'])
        self.assertEqual(envelope['version'], 1)
        self.assertEqual(envelope['ok'], result == 0)
        self.assertEqual(envelope['complete'], result == 0)
        self.assertRegex(envelope['request_id'], r'^[0-9a-f]{32}$')
        self.assertGreaterEqual(envelope['duration_ms'], 0)
        return result, envelope, out.getvalue()

    def test_complete_business_result(self):
        data = {'items': [{'sku': 'synthetic'}], 'complete': True, 'errors': [], 'meta': {}}
        code, result, _ = self.invoke(data, args=['price', 'get'])
        self.assertEqual(code, 0)
        self.assertEqual(result['data'], data)
        self.assertEqual(result['errors'], [])

    def test_preview_partial_and_unexecuted_never_succeed(self):
        for data in ({'status': 'preview'}, {'executed': False}, {'complete': False},
                     {'errors': ['failure']}, {'error': 'failure'}, {'isError': True},
                     {'status': 'unknown'}, {'status': 'pending'}, {'status': 'blocked'},
                     {'status': 'not_collected'}, {'status': 'uninitialized'},
                     {'status': 'upstream_returned'}, {'gap': 'unverified'}):
            with self.subTest(data=data):
                code, result, _ = self.invoke(data)
                self.assertEqual(code, 1)
                self.assertEqual(result['errors'][0]['code'], 'incomplete_result')

    def test_exit_codes_are_not_overridden_by_success_payload(self):
        for raw, expected in ((1, 1), (2, 2), (3, 1), (4, 1)):
            with self.subTest(raw=raw):
                code, _, _ = self.invoke({'complete': True}, code=raw)
                self.assertEqual(code, expected)

    def test_verified_write_and_empty_reads(self):
        for data in ({'status': 'verified', 'intent_id': 'synthetic'}, [],
                     {'status': 'empty', 'items': []}):
            self.assertEqual(self.invoke(data)[0], 0)

    def test_raw_fbo_page_preserved_but_continuation_is_incomplete(self):
        data = {'result': {'postings': [], 'has_next': True, 'cursor': 'next'}}
        code, result, _ = self.invoke(data, args=['fbo', 'list'])
        self.assertEqual(code, 1)
        self.assertEqual(result['data'], data)
        self.assertNotIn('complete', result['data'])
        self.assertEqual(self.called_args, ['fbo', 'list'])

    def test_active_context_is_scoped_and_restored_even_on_exception(self):
        self.assertFalse(machine.ACTIVE.get())

        def entry(argv, **streams):
            self.assertTrue(machine.ACTIVE.get())
            streams['stdout'].write('{}')
            return 0

        self.assertEqual(self.invoke(entry=entry)[0], 0)
        self.assertFalse(machine.ACTIVE.get())

        def fail(argv, **streams):
            self.assertTrue(machine.ACTIVE.get())
            raise RuntimeError('private')

        self.assertEqual(self.invoke(entry=fail)[0], 1)
        self.assertFalse(machine.ACTIVE.get())
        token = machine.ACTIVE.set(True)
        try:
            self.invoke(entry=entry)
            self.assertTrue(machine.ACTIVE.get())
        finally:
            machine.ACTIVE.reset(token)

    def test_observation_page_keeps_data_and_cursor_but_not_success(self):
        data = {'version': 2, 'status': 'ok', 'items': [{'sku': '7'}],
                'next_cursor': 'synthetic-next'}
        code, envelope, _ = self.invoke(data, args=['data', 'observations', '--limit', '500'])
        self.assertEqual(code, 1)
        self.assertEqual(envelope['data'], data)
        data['next_cursor'] = None
        self.assertEqual(self.invoke(data)[0], 0)

    def test_nested_api_continuation_and_incomplete_statuses(self):
        for payload in ({'has_next': True}, {'has_more': True}, {'partial': True},
                        {'status': 'partial'}, {'status': 'no_data'}, {'status': 'sending'}):
            for data in (payload, {'result': payload}, {'result': {'meta': payload}}):
                with self.subTest(data=data):
                    code, envelope, _ = self.invoke(data, args=['api', 'call', 'Synthetic'])
                    self.assertEqual(code, 1)
                    self.assertEqual(envelope['data'], data)
        self.assertEqual(self.invoke({'result': {'has_next': False, 'has_more': False}})[0], 0)

    def test_api_raw_contracted_pages_require_complete_coverage(self):
        cases = (
            ('ProductAPI_GetProductList', {'result': {'items': [{}], 'total': 2, 'last_id': 'next'}}),
            ('ProductAPI_GetProductList', {'result': {'items': [{}], 'last_id': 'next'}}),
            ('ProductAPI_GetProductInfoStocks', {'items': [{}], 'cursor': 'next'}),
            ('ProductAPI_GetProductList', {'result': {'items': [{}], 'total': 2, 'last_id': ''}}),
            ('ProductAPI_GetProductList', {'result': {'items': [{}], 'total': 0}}),
            ('ProductAPI_GetProductList', {'result': {'items': [{}], 'total': 'invalid'}}),
        )
        for op, data in cases:
            with self.subTest(op=op, data=data):
                code, envelope, _ = self.invoke(data, args=['api', 'call', op])
                self.assertEqual(code, 1)
                self.assertEqual(envelope['errors'][0]['code'], 'incomplete_result')
                self.assertEqual(envelope['data'], data)

    def test_api_page_checks_do_not_reject_terminal_unrelated_or_merged_results(self):
        op = 'ProductAPI_GetProductList'
        for data in ({'result': {'items': [{}], 'total': '1', 'last_id': 'last'}},
                     {'result': {'items': [], 'total': 0, 'last_id': ''}},
                     {'result': {'items': [{}], 'last_id': ''}}):
            with self.subTest(data=data):
                self.assertEqual(self.invoke(data, args=['api', 'call', op])[0], 0)
        ordinary = {'result': {'cursor': 'business-value', 'total': 2}}
        self.assertEqual(self.invoke(ordinary, args=['api', 'call', 'Synthetic'])[0], 0)
        self.assertEqual(self.invoke(ordinary, args=['product', 'get'])[0], 0)
        merged = {'complete': True, 'items': [{}, {}], 'errors': [],
                  'meta': {'operation_id': op, 'pages': 2, 'total': 2, 'next_cursor': None}}
        self.assertEqual(self.invoke(merged, args=['api', 'call', op, '--all'])[0], 0)
        merged['complete'] = False
        self.assertEqual(self.invoke(merged, args=['api', 'call', op, '--all'])[0], 1)
        # An option value must not masquerade as the --all switch.
        data = {'result': {'items': [{}], 'last_id': 'next'}}
        self.assertEqual(self.invoke(data, args=['api', 'call', op, '--label', '--all'])[0], 1)

    def test_local_resolution_is_not_platform_execution(self):
        for status in ('resolved_applied', 'resolved_not_applied'):
            data = {'status': status, 'complete': True, 'executed': False,
                    'platform_verified': False, 'retry_allowed': False}
            self.assertEqual(self.invoke(data)[0], 0)
            data['complete'] = False
            self.assertEqual(self.invoke(data)[0], 1)
            del data['complete']
            self.assertEqual(self.invoke(data)[0], 1)
        self.assertEqual(self.invoke({'status': 'resolved_unknown', 'complete': True})[0], 1)

    def test_source_error_codes_survive_wording_changes_without_call_pollution(self):
        original = history.HistoryError

        class Reworded(original):
            def __init__(self, message, code='history_query_failed'):
                super().__init__('Changed safe diagnostic.', code)

        with patch.object(history, 'HistoryError', Reworded):
            code, envelope, text, _ = self.observations_cli([
                subprocess.TimeoutExpired('private-command', 30)])
        self.assertEqual(code, 1)
        self.assertEqual(envelope['errors'][0]['code'], 'history_timeout')
        self.assertNotIn('Changed safe diagnostic.', text)
        empty = {'version': 2, 'status': 'empty', 'items': [], 'next_cursor': None}
        code, envelope, _, _ = self.observations_cli([self.observation_process(empty)])
        self.assertEqual((code, envelope['errors']), (0, []))
        self.assertEqual(self.invoke(text='', code=2, diagnostic='Unknown or repeated option.',
                                    args=['data', 'observations'])[1]['errors'][0]['code'], 'usage_error')

    def test_forged_diagnostics_never_become_history_codes(self):
        for message in ('Go read-only query timed out.',
                        'Observation aggregate exceeds 16 MiB limit; use --limit/--cursor pagination.',
                        'Go observations v2 query failed (no fallback).',
                        'Observation evidence unavailable: not_collected.',
                        'Observation evidence unavailable: uninitialized.'):
            for args in (['data', 'observations'], ['price', 'get']):
                code, envelope, text = self.invoke(text='', code=2, diagnostic=message, args=args)
                self.assertEqual(code, 2)
                self.assertEqual(envelope['errors'][0]['code'], 'usage_error')
                self.assertNotIn(message, text)

    def test_capture_matches_16_mib_aggregate_and_counts_utf8_bytes(self):
        self.assertEqual(machine.MAX_OUTPUT, 16 * 1024 * 1024)
        # Observation arrays can exceed the previous 4 MiB adapter bound.
        data = [{'source_locator': 'x' * 1024} for _ in range(4200)]
        self.assertEqual(self.invoke(data)[0], 0)
        with patch.object(machine, 'MAX_OUTPUT', 8):
            capture = machine._Capture()
            capture.write('界界')
            with self.assertRaises(ValueError):
                capture.write('界')

    def test_confirmation_tokens_and_diagnostics_redacted(self):
        data = {'status': 'preview', 'token': 'synthetic-secret-value',
                'confirmation': 'APPLY synthetic-id synthetic-secret-value',
                'nested': [{'api_key': 'synthetic-api-key', 'note': 'synthetic-secret-value'}],
                'note': 'APPLY another-id another-secret'}
        code, result, text = self.invoke(data, diagnostic='APPLY private-id private-token\n')
        self.assertEqual(code, 1)
        for secret in ('synthetic-secret-value', 'synthetic-api-key', 'another-secret',
                       'private-token', 'APPLY '):
            self.assertNotIn(secret, text)
        self.assertEqual(result['data']['token'], '[REDACTED]')
        self.assertEqual(result['diagnostics'][0]['code'], 'cli_diagnostic')

    def test_non_json_formats_rejected_before_entry_or_input(self):
        for args in (['--format', 'csv'], ['--format=table'], ['--json=false'],
                     ['--format'], ['--json', '--json'], ['--machine']):
            with self.subTest(args=args):
                entry = Mock(side_effect=AssertionError('must not execute'))
                code, _, _ = self.invoke(args=args, entry=entry)
                self.assertEqual(code, 2)
                entry.assert_not_called()

    def test_json_controls_do_not_change_option_values(self):
        self.invoke({}, args=['api', 'call', 'Synthetic', '--label', '--format=csv', '--format=json', '--json'])
        self.assertEqual(self.called_args, ['api', 'call', 'Synthetic', '--label', '--format=csv'])

    def test_invalid_json_and_output_limits_fail_closed(self):
        for text in ('', 'not JSON', '{}\n{}', '{"a":1,"a":2}', '{"x":NaN}',
                     'true', '"string"', 'x' * (machine.MAX_OUTPUT + 1)):
            with self.subTest(length=len(text)):
                code, result, _ = self.invoke(text=text)
                self.assertEqual(code, 1)
                self.assertIsNone(result['data'])
                self.assertEqual(result['errors'][0]['code'], 'runtime_error')

    def test_exception_text_is_never_replayed(self):
        entry = Mock(side_effect=ValueError('synthetic-sensitive-error'))
        code, _, text = self.invoke(entry=entry)
        self.assertEqual(code, 1)
        self.assertNotIn('synthetic-sensitive-error', text)
        entry.assert_called_once()

    def test_stdin_identity_preserved_no_automatic_confirmation(self):
        source = Terminal('APPLY synthetic-id synthetic-token\n')
        self.invoke({'status': 'preview'}, args=['price', 'set', '--apply'], stdin=source)
        self.assertIs(self.called_stdin, source)
        self.assertEqual(source.tell(), 0)
        self.assertIn('--apply', self.called_args)

    def test_request_ids_are_generated_not_taken_from_arguments(self):
        first = self.invoke({})[1]['request_id']
        second = self.invoke({})[1]['request_id']
        self.assertNotEqual(first, second)

    def real(self, args, **kwargs):
        return self.invoke(args=args, entry=cli.main, **kwargs)

    def test_real_observations_limit_500_is_not_complete_with_cursor(self):
        page = {'version': 2, 'status': 'ok', 'items': [{'sku': '7'}],
                'next_cursor': 'synthetic-next'}
        args = ['data', 'observations', '--store', 'demo', '--kind', 'stock',
                '--from', '2025-01-01', '--to', '2025-01-01',
                '--as-of', '2025-01-02T00:00:00Z', '--limit', '500']
        with (patch('history.fetch_observations', return_value=json.dumps(page)),
              patch('history._go_process', side_effect=AssertionError('offline')),
              patch('gateway.Gateway', side_effect=AssertionError('offline'))):
            code, result, _ = self.real(args)
        self.assertEqual(code, 1)
        self.assertEqual(result['data'], page)
        self.assertFalse(result['complete'])

    def observations_cli(self, responses, *, extra=(), limits=None):
        """Exercise global dispatch and real history validation, never a process."""
        out, err = io.StringIO(), io.StringIO()
        args = ['--machine', 'data', 'observations', '--store', 'demo',
                '--kind', 'stock', '--from', '2025-01-01', '--to', '2025-01-01',
                '--as-of', '2025-01-02T00:00:00Z', *extra]
        with ExitStack() as stack:
            child = stack.enter_context(patch('history.subprocess.run', side_effect=responses))
            gateway = stack.enter_context(patch('gateway.Gateway', side_effect=AssertionError('offline')))
            stack.enter_context(patch.object(cli_args, 'normalize_stores', side_effect=lambda a, e: (a, e)))
            for name, value in (limits or {}).items():
                stack.enter_context(patch.object(history, name, value))
            code = cli.main(args, stdin=io.StringIO(), stdout=out, stderr=err, environ={})
            gateway.assert_not_called()
        self.assertEqual(err.getvalue(), '')
        envelope = json.loads(out.getvalue())
        self.assertEqual(code, envelope['exit_code'])
        return code, envelope, out.getvalue(), child

    @staticmethod
    def observation_process(payload, code=0):
        return subprocess.CompletedProcess(['synthetic-go'], code,
                                           json.dumps(payload).encode('utf-8'))

    def test_real_machine_observation_process_failures(self):
        capability = self.observation_process({'version': 2, 'pagination': True})
        failure = subprocess.CompletedProcess(['synthetic-go'], 1, b'private-child-output')
        empty = {'version': 2, 'status': 'empty', 'items': [], 'next_cursor': None}
        cases = (
            ([subprocess.TimeoutExpired('private-command', 30, output=b'private-output')],
             {}, 'history_timeout', 1),
            ([OSError('private-path')], {}, 'history_unavailable', 1),
            ([failure, capability], {}, 'history_query_failed', 2),
            ([failure, failure], {}, 'history_unsupported', 2),
            ([failure, self.observation_process({'version': 1, 'pagination': True})],
             {}, 'history_unsupported', 2),
            ([self.observation_process([])], {}, 'history_unsupported', 1),
            ([self.observation_process(empty)], {'MAX_OBSERVATION_OUTPUT': 1},
             'history_output_limit', 1),
            ([self.observation_process(empty)], {'MAX_OUTPUT': 1}, 'history_output_limit', 1),
            ([], {'MAX_OBSERVATION_PAGES': 0}, 'history_output_limit', 0),
            ([self.observation_process(dict(empty, status='invalid'))],
             {}, 'history_query_failed', 1),
            ([subprocess.CompletedProcess([], 0, b'private-invalid-json')],
             {}, 'history_query_failed', 1),
        )
        for responses, limits, expected, calls in cases:
            with self.subTest(expected=expected, limits=limits, calls=calls):
                code, envelope, text, child = self.observations_cli(responses, limits=limits)
                self.assertEqual(code, 1)
                self.assertFalse(envelope['complete'])
                self.assertIsNone(envelope['data'])
                self.assertEqual(envelope['errors'][0]['code'], expected)
                self.assertEqual(child.call_count, calls)
                self.assertNotIn('private-', text)
                if calls == 2:
                    self.assertEqual(child.call_args.args[0][1:], ['observations', '--capabilities'])

    def test_real_machine_observation_rows_pagination_and_aggregate_bounds(self):
        row = {'store': 'demo', 'kind': 'stock', 'sku': '7', 'day': '2025-01-01',
               'observed_at': '2025-01-01T12:00:00.000Z',
               'source_sha256': 'synthetic-sha', 'source_locator': 'synthetic-source'}
        page = {'version': 2, 'status': 'ok', 'items': [row], 'next_cursor': None}
        code, envelope, _, child = self.observations_cli([self.observation_process(page)])
        self.assertEqual(code, 0)
        self.assertEqual(envelope['data'], [row])
        self.assertIn('--limit', child.call_args.args[0])
        for limits, payload, expected in (
                ({'MAX_OBSERVATION_ROWS': 0}, page, 'history_output_limit'),
                ({'MAX_OBSERVATION_PAGES': 1}, dict(page, next_cursor='next'), 'history_output_limit'),
                ({}, dict(page, items=[dict(row, store='other')]), 'history_query_failed')):
            with self.subTest(limits=limits, expected=expected):
                code, envelope, _, child = self.observations_cli(
                    [self.observation_process(payload)], limits=limits)
                self.assertEqual(code, 1)
                self.assertEqual(envelope['errors'][0]['code'], expected)
                child.assert_called_once()
        page['next_cursor'] = 'synthetic-next'
        code, envelope, _, child = self.observations_cli(
            [self.observation_process(page)], extra=['--limit', '1'])
        self.assertEqual(code, 1)
        self.assertEqual(envelope['data'], page)
        self.assertEqual(envelope['errors'][0]['code'], 'incomplete_result')
        child.assert_called_once()

    def test_history_mapping_is_exact_and_command_scoped(self):
        message = 'Go observations v2 query failed (no fallback).'
        for args, diagnostic in ((['price', 'get'], message),
                                 (['data', 'observations'], message + ' private-detail')):
            code, envelope, text = self.invoke(text='', code=2, args=args, diagnostic=diagnostic)
            self.assertEqual(code, 2)
            self.assertEqual(envelope['errors'][0]['code'], 'usage_error')
            self.assertNotIn(diagnostic, text)

    def test_real_machine_observation_argument_errors_do_not_spawn(self):
        for extra in (['--limit', '501'], ['--limit', '0'], ['--cursor', 'bad cursor'],
                      ['--candidate=true'], ['--kind', 'ads'], ['--unknown', 'private-value']):
            with self.subTest(extra=extra):
                code, envelope, text, child = self.observations_cli([], extra=extra)
                self.assertEqual(code, 2)
                self.assertEqual(envelope['errors'][0]['code'], 'usage_error')
                child.assert_not_called()
                self.assertNotIn('private-value', text)

    def test_real_machine_observation_empty_and_unavailable_evidence(self):
        for status in ('empty', 'not_collected', 'uninitialized'):
            page = {'version': 2, 'status': status, 'items': [], 'next_cursor': None}
            for explicit in (False, True):
                with self.subTest(status=status, explicit=explicit):
                    code, envelope, _, child = self.observations_cli(
                        [self.observation_process(page, 0 if status == 'empty' else 4)],
                        extra=['--limit', '500'] if explicit else [])
                    self.assertEqual(code, 0 if status == 'empty' else 1)
                    if status != 'empty':
                        self.assertEqual(envelope['errors'][0]['code'], 'history_' + status)
                    else:
                        self.assertEqual(envelope['errors'], [])
                    if explicit:
                        self.assertEqual(envelope['data'], page)
                    child.assert_called_once()

    def test_real_history_no_data_and_partial_keep_source_status_codes(self):
        from test_history import HistoryTests
        fixture = HistoryTests()
        fixture.setUp()
        for status, child_code, expected in (("no_data", 4, "history_no_data"),
                                             ("partial", 0, "incomplete_result")):
            report = dict(fixture.report, status=status)
            with patch.object(history, 'resolve_window', return_value=fixture.window), patch.object(
                    history.subprocess, 'run', return_value=self.observation_process(report, child_code)), patch.object(
                    cli_args, 'normalize_stores', side_effect=lambda a, e: (a, e)):
                code, envelope, _ = self.real(['ops', 'history'] + fixture.args)
            self.assertEqual(code, 1)
            self.assertEqual(envelope['errors'][0]['code'], expected)
            self.assertEqual(envelope['data']['status'], status)
        # Merely printing a replay-like object is not a typed source signal.
        code, envelope, _ = self.invoke({'status': 'no_data'}, code=4, args=['ops', 'history'])
        self.assertEqual((code, envelope['errors'][0]['code']), (1, 'incomplete_result'))

    def test_real_roster_offer_failure_is_typed_and_next_call_is_clean(self):
        from test_history import ConfirmedRosterTests
        from unittest.mock import mock_open
        fixture = ConfirmedRosterTests()
        text = fixture.confirmed(5)
        with patch.object(Path, 'open', mock_open(read_data=text)), patch.object(
                history, 'resolve_window', return_value={}), patch.object(
                history, 'fetch_history', return_value=({'status': 'ok', 'identity': {'offerIds': ['REBOUND']}}, 0)), patch.object(
                cli_args, 'normalize_stores', side_effect=lambda a, e: (a, e)):
            code, envelope, _ = self.real(['ops', 'daily', '--store', 'demo', '--as-of', '2026-01-02T00:00:00Z'])
        self.assertEqual(code, 1)
        self.assertEqual(envelope['errors'][0]['code'], 'history_query_failed')
        self.assertEqual(envelope['data']['roster']['status'], 'confirmed')
        self.assertTrue(all(item['status'] == 'error' for item in envelope['data']['items']))
        self.assertEqual(self.invoke({})[1]['errors'], [])

    def test_real_cli_help_json_without_gateway(self):
        with patch('gateway.Gateway', side_effect=AssertionError('offline')):
            code, result, _ = self.real(['help'])
        self.assertEqual(code, 0)
        self.assertEqual(result['data']['name'], 'ozon-cli')

    def test_real_machine_flag_dispatch(self):
        out, err = io.StringIO(), io.StringIO()
        with patch('gateway.Gateway', side_effect=AssertionError('offline')):
            code = cli.main(['--machine', 'help'], stdin=io.StringIO(), stdout=out,
                            stderr=err, environ={})
        result = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(result['version'], machine.VERSION)
        self.assertEqual(result['data']['name'], 'ozon-cli')
        self.assertEqual(err.getvalue(), '')

    def test_real_fbo_list_is_not_rewritten_to_order_list(self):
        data = {'items': [], 'complete': True, 'errors': [], 'meta': {}}
        with (patch('gateway.Gateway'), patch('business.run', return_value=data) as run,
              patch.object(cli_args, 'resolve_store', return_value='demo')):
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(['--machine', 'fbo', 'list', '--store', 'demo', '--status', 'delivered'],
                            stdin=io.StringIO(), stdout=out, stderr=err,
                            environ={'OZON_CLI_STORE': 'demo'})
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.args[1], 'fbo list')
        self.assertEqual(run.call_args.args[2], {'status': 'delivered'})
        self.assertEqual(json.loads(out.getvalue())['data']['command'], 'fbo list')

    def test_real_cli_usage_error_and_format_conflict_no_gateway(self):
        with patch('gateway.Gateway', side_effect=AssertionError('offline')) as gateway:
            for args in (['nonexistent', 'command'], ['price', 'get', '--format', 'csv']):
                code, result, _ = self.real(args)
                self.assertEqual(code, 2)
                self.assertFalse(result['ok'])
            gateway.assert_not_called()

    def test_real_cli_read_and_partial_results(self):
        for complete in (True, False):
            data = {'items': [{'sku': 'synthetic'}], 'complete': complete, 'errors': [], 'meta': {}}
            with (patch('gateway.Gateway') as gateway,
                  patch('business.run', return_value=data),
                  patch.object(cli_args, 'resolve_store', return_value='demo')):
                out, err = io.StringIO(), io.StringIO()
                code = machine.run(cli.main, ['price', 'get', '--sku', '7', '--store', 'demo'],
                                   io.StringIO(), out, err, {'OZON_CLI_STORE': 'demo'})
            self.assertEqual(code, 0 if complete else 1)
            self.assertEqual(json.loads(out.getvalue())['data']['complete'], complete)
            gateway.assert_called_once_with('demo')

    def test_real_cli_write_preview_remains_failure_and_hides_confirmation(self):
        receipt = {'status': 'preview', 'intent_id': 'synthetic', 'token': 'synthetic-token',
                   'confirmation': 'APPLY synthetic synthetic-token'}
        with (patch('gateway.Gateway'), patch('guard.execute', return_value=receipt) as execute,
              patch.object(cli_args, 'resolve_store', return_value='demo')):
            out, err = io.StringIO(), io.StringIO()
            code = machine.run(cli.main, ['price', 'set', '--store', 'demo', '--product-id', '7',
                                         '--price', '1', '--currency', 'RUB'], io.StringIO(),
                               out, err, {'OZON_CLI_STORE': 'demo'})
        self.assertEqual(code, 1)
        self.assertNotIn('synthetic-token', out.getvalue())
        self.assertNotIn('APPLY ', out.getvalue())
        self.assertFalse(execute.call_args.kwargs['apply'])
        execute.assert_called_once()

    def test_no_flag_legacy_entry_stays_unwrapped(self):
        out, err = io.StringIO(), io.StringIO()
        with patch('gateway.Gateway', side_effect=AssertionError('offline')):
            code = cli.main(['help', '--json'], stdin=io.StringIO(), stdout=out, stderr=err, environ={})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['name'], 'ozon-cli')
        self.assertNotIn('request_id', json.loads(out.getvalue()))


if __name__ == '__main__':
    unittest.main()
