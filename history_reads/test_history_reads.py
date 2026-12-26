"""All source calls are mocked; these tests never execute Ozondata or network."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from history_reads import COMMAND_SET, collect
from history_reads import reader


class HistoryReadTests(unittest.TestCase):
    def setUp(self):
        self.sample = json.loads(Path(__file__).with_name('example.json').read_text(encoding='utf-8'))
        self.row = {'store': 'demo', 'sku': '001', 'from': '2020-12-12',
                    'to': '2020-12-21', 'as_of': '2020-12-21T10:00:00Z', 'tz': 'UTC'}
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'OZON_DATA_HOME': self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def run_read(self, sample=None, command='ops daily', row=None):
        with patch.object(reader, '_execute', return_value=deepcopy(self.sample if sample is None else sample)) as execute:
            result = collect(command, {}, self.row if row is None else row)
            self.assertEqual(execute.call_count, 1)
            return result

    def test_cutoff_two_of_ten_keyword_window_and_privacy(self):
        row = dict(self.row, include='history,keywords')
        data, meta = self.run_read(row=row)
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(meta['coverage']['presentDays'], 2)
        self.assertEqual(meta['coverage']['requestedDays'], 10)
        self.assertEqual(len(meta['coverage']['missingDays']), 8)
        self.assertIn('keyword_window_mismatch', meta['missing_reasons'])
        self.assertEqual(meta['keyword_window']['to'], '2020-12-13T00:00:00+00:00')
        self.assertEqual([r['date'] for r in data['growth']['history']['records']], ['2020-12-12', '2020-12-20'])
        word = data['growth']['keywords']['records'][0]
        self.assertEqual(word['searchUsers'], '< 10')
        text = json.dumps((data, meta))
        self.assertNotIn('/private/', text)
        self.assertNotIn('locators', text)
        self.assertNotIn('not for output', text)
        self.assertEqual(meta['network_requests'], 0)

    def test_each_supported_ops_verb_and_leading_zero(self):
        for command in ('ops history', 'ops daily', 'ops weekly'):
            with self.subTest(command=command):
                data, meta = self.run_read(command=command)
                self.assertEqual(data['products'], [{'store': 'demo', 'sku': '001'}])
                self.assertEqual(meta['status'], 'partial')

    def test_no_source_evidence_never_uses_current_values(self):
        sample = deepcopy(self.sample)
        sample['sources'] = []
        data, meta = self.run_read(sample)
        self.assertEqual(data, {})
        self.assertEqual(meta['status'], 'blocked')
        self.assertIn('history_unavailable', meta['missing_reasons'])

    def test_latest_batch_blocks_backfill_even_with_older_evidence(self):
        sample = deepcopy(self.sample)
        sample['sources'].append({'businessDate': '2020-12-18', 'observedAt': '2020-12-19T01:00:00Z'})
        data, _ = self.run_read(sample)
        self.assertNotIn('2020-12-18', [r['date'] for r in data['growth']['ops_metrics']['records']])

    def test_future_keyword_window_is_excluded(self):
        sample = deepcopy(self.sample)
        sample['keywords']['window'] = {'from': '2020-12-23', 'to': '2020-12-23'}
        sample['keywords']['observedAt'] = '2020-12-24T00:00:00Z'
        data, meta = self.run_read(sample, row=dict(self.row, include='history,keywords'))
        self.assertEqual(data['growth']['keywords']['records'], [])
        self.assertIn('keyword_unavailable_or_future', meta['missing_reasons'])

    def test_single_complete_day_keeps_zero_not_missing(self):
        sample = deepcopy(self.sample)
        sample['query'].update({'from': '2020-12-12', 'to': '2020-12-12'})
        sample['coverage']['complete'] = True
        data, meta = self.run_read(sample, row=dict(self.row, to='2020-12-12'))
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['growth']['ops_metrics']['records'][0]['orders'], '0')
        self.assertIsNone(data['growth']['ops_metrics']['records'][0]['ordersSemantics'])

    def test_scope_and_schema_fail_closed(self):
        for mutate in ('store', 'sku', 'asOf', 'format'):
            sample = deepcopy(self.sample)
            sample['query'][mutate] = 'bad'
            data, meta = self.run_read(sample)
            self.assertEqual(data, {})
            self.assertIn(meta['status'], ('blocked', 'failed'))
        for bad in ({}, None, ['bad']):
            sample = deepcopy(self.sample)
            sample['daily'] = bad
            data, meta = self.run_read(sample)
            self.assertEqual(data, {})
            self.assertEqual(meta['status'], 'failed')

    def test_analytics_has_no_invented_shop_ownership(self):
        # Ozondata has no shop/account ownership evidence required by growth.
        self.assertNotIn('analytics keywords', COMMAND_SET)
        with patch.object(reader, '_execute') as execute:
            with self.assertRaises(ValueError):
                collect('analytics keywords', {}, dict(self.row, shop_id='shop-demo'))
            execute.assert_not_called()

    def test_validation_precedes_process(self):
        invalid = [dict(store=['demo', 'other']), dict(sku='--ingest'), dict(as_of='2035-01-01T00:00:00Z'),
                   dict(as_of='2020-12-21T10:00:00'), dict(to='2020-01-01'), dict(tz='not/a-zone'),
                   dict(apply=True), dict(simulate=True), dict(collect=True), dict(fixture='x'),
                   dict(source='x'), dict(snapshot='x'), dict(offer_id='x'), dict(live='seller'),
                   dict(include='ads_stats')]
        with patch.object(reader, '_execute') as execute:
            for update in invalid:
                with self.subTest(update=update), self.assertRaises(ValueError):
                    collect('ops daily', {}, dict(self.row, **update))
            with self.assertRaises(ValueError):
                collect('ops actions', {}, self.row)
            execute.assert_not_called()

    def test_home_missing_and_timeout_do_not_expose_details(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(reader, '_execute') as execute:
            data, meta = collect('ops daily', {}, self.row)
            execute.assert_not_called()
            self.assertEqual(meta['status'], 'blocked')
        with patch.object(reader, '_execute', side_effect=subprocess.TimeoutExpired('/private/secret', 30)):
            data, meta = collect('ops daily', {}, self.row)
            self.assertEqual(meta['status'], 'failed')
            self.assertNotIn('/private', json.dumps(meta))

    def test_pinned_command_environment_and_stderr_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'ozon_data.py'
            script.write_text('# synthetic pinned source, never executed\n', encoding='utf-8')
            digest = hashlib.sha256(script.read_bytes()).hexdigest()
            result = subprocess.CompletedProcess([], 0, json.dumps(self.sample).encode())
            with patch.object(reader, 'SCRIPT', script), patch.object(reader, 'SCRIPT_SHA256', digest), patch.object(reader.subprocess, 'run', return_value=result) as run:
                reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(tmp))
                args, kwargs = run.call_args
                self.assertEqual(args[0], [sys.executable, '-IB', '-', 'sku', '001', '--store', 'demo', '--from', '2020-12-12', '--to', '2020-12-21', '--as-of', self.row['as_of'], '--format', 'json'])
                self.assertEqual(kwargs['input'], script.read_bytes())
                self.assertEqual(hashlib.sha256(kwargs['input']).hexdigest(), digest)
                self.assertNotIn('stdin', kwargs)
                self.assertEqual(kwargs['timeout'], 30)
                self.assertFalse(kwargs['check'])
                self.assertEqual(kwargs['stdout'], subprocess.PIPE)
                self.assertEqual(kwargs['env'], {'OZON_DATA_HOME': tmp})
                self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
                self.assertNotIn('shell', kwargs)
            with patch.object(reader, 'SCRIPT', script), patch.object(reader.subprocess, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'hash_mismatch'):
                    reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(tmp))
                run.assert_not_called()

    def test_absent_tool_and_nonzero_exit_never_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'ozon_data.py'
            with patch.object(reader, 'SCRIPT', script), patch.object(reader.subprocess, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'tool_unavailable'):
                    reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(tmp))
                run.assert_not_called()
            script.write_text('# synthetic only\n', encoding='utf-8')
            digest = hashlib.sha256(script.read_bytes()).hexdigest()
            result = subprocess.CompletedProcess([], 1, b'/private/secret token=hidden')
            with patch.object(reader, 'SCRIPT', script), patch.object(reader, 'SCRIPT_SHA256', digest), patch.object(reader.subprocess, 'run', return_value=result) as run:
                with self.assertRaisesRegex(RuntimeError, '^ozondata_tool_failed$'):
                    reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(tmp))
                self.assertEqual(run.call_count, 1)

    def test_sensitive_keyword_and_arbitrary_payload_are_not_copied(self):
        sample = deepcopy(self.sample)
        sample['keywords']['rows'][0]['query'] = '/private/local/file'
        sample['daily'][0]['buyer'] = {'phone': 'secret', 'token': 'secret'}
        sample['daily'][0]['history'] = [{'buyer': 'secret'}]
        data, meta = self.run_read(sample, row=dict(self.row, include='history,keywords'))
        self.assertEqual(data['growth']['keywords']['records'], [])
        self.assertIn('keyword_sensitive_text_excluded', meta['missing_reasons'])
        self.assertIn('history_events_schema_unavailable', meta['missing_reasons'])
        self.assertNotIn('secret', json.dumps((data, meta)))

    def test_runtime_home_is_read_on_each_call(self):
        with tempfile.TemporaryDirectory() as other:
            for home in (self.tmp.name, other):
                with self.subTest(home=home), patch.object(reader, 'get_path', return_value=home) as config, patch.object(reader, '_execute', return_value=deepcopy(self.sample)) as execute:
                    data, meta = collect('ops daily', {}, self.row)
                    config.assert_called_once_with('OZON_DATA_HOME')
                    self.assertEqual(execute.call_args.args[-1], Path(home))
                    self.assertEqual(meta['status'], 'partial')
                    self.assertTrue(data)

    def test_runtime_configuration_errors_are_fixed_blocked(self):
        for key in ('OZON_DATA_HOME', 'OZON_DATA_SCRIPT'):
            def config(name, default=None):
                if name == key:
                    raise ValueError('/private/secret token=hidden')
                return self.tmp.name if name == 'OZON_DATA_HOME' else default
            with self.subTest(key=key), patch.object(reader, 'get_path', side_effect=config), patch.object(reader.subprocess, 'run') as run:
                data, meta = collect('ops daily', {}, self.row)
                self.assertEqual(data, {})
                self.assertEqual(meta['status'], 'blocked')
                self.assertEqual(meta['missing_reasons'], ['ozondata_config_invalid'])
                self.assertNotIn('secret', json.dumps(meta))
                run.assert_not_called()

    def test_runtime_script_is_read_each_time_and_default_is_compatible(self):
        result = subprocess.CompletedProcess([], 0, json.dumps(self.sample).encode())
        for name in ('one.py', 'two.py'):
            script = Path(self.tmp.name) / name
            script.write_text('# synthetic pinned source only\n', encoding='utf-8')
            digest = hashlib.sha256(script.read_bytes()).hexdigest()
            with self.subTest(name=name), patch.object(reader, 'get_path', return_value=str(script)) as config, patch.object(reader, 'SCRIPT_SHA256', digest), patch.object(reader.subprocess, 'run', return_value=result) as run:
                reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(self.tmp.name))
                config.assert_called_once_with('OZON_DATA_SCRIPT', default=str(reader.SCRIPT))
                self.assertEqual(run.call_args.args[0], [sys.executable, '-IB', '-', 'sku', '001', '--store', 'demo', '--from', '2020-12-12', '--to', '2020-12-21', '--as-of', self.row['as_of'], '--format', 'json'])
                self.assertEqual(run.call_args.kwargs['input'], script.read_bytes())
                self.assertEqual(hashlib.sha256(run.call_args.kwargs['input']).hexdigest(), digest)
                self.assertNotIn('stdin', run.call_args.kwargs)
                self.assertEqual(run.call_args.kwargs['cwd'], str(script.parent))
                self.assertEqual(run.call_args.kwargs['env'], {'OZON_DATA_HOME': self.tmp.name})

    def test_invalid_runtime_script_never_launches(self):
        target = Path(self.tmp.name) / 'target.py'
        target.write_text('# synthetic only\n', encoding='utf-8')
        link = Path(self.tmp.name) / 'link.py'
        link.symlink_to(target)
        for script in ('relative.py', str(link), self.tmp.name, str(target.with_name('missing.py')), None):
            def config(name, default=None):
                return self.tmp.name if name == 'OZON_DATA_HOME' else script
            with self.subTest(script=script), patch.object(reader, 'get_path', side_effect=config), patch.object(reader.subprocess, 'run') as run:
                data, meta = collect('ops daily', {}, self.row)
                self.assertEqual(data, {})
                self.assertEqual(meta['status'], 'blocked')
                self.assertNotIn(self.tmp.name, json.dumps(meta))
                run.assert_not_called()

    def test_runtime_script_cannot_override_pinned_hash(self):
        script = Path(self.tmp.name) / 'untrusted.py'
        script.write_text('# synthetic untrusted source\n', encoding='utf-8')
        def config(name, default=None):
            return self.tmp.name if name == 'OZON_DATA_HOME' else str(script)
        with patch.object(reader, 'get_path', side_effect=config), patch.object(reader.subprocess, 'run') as run:
            data, meta = collect('ops daily', {}, dict(self.row, script_sha256=hashlib.sha256(script.read_bytes()).hexdigest()))
            self.assertEqual(data, {})
            self.assertEqual(meta['status'], 'failed')
            self.assertEqual(meta['missing_reasons'], ['ozondata_tool_hash_mismatch'])
            run.assert_not_called()

    def test_replacement_after_hash_executes_only_verified_bytes(self):
        script = Path(self.tmp.name) / 'pinned.py'
        original = b'# synthetic verified bytes only\n'
        replacement = b'# synthetic replacement must never execute\n'
        script.write_bytes(original)
        sha256 = hashlib.sha256
        digest = sha256(original).hexdigest()
        result = subprocess.CompletedProcess([], 0, json.dumps(self.sample).encode())

        def hash_and_replace(payload):
            self.assertEqual(payload, original)
            hashed = sha256(payload)
            other = script.with_name('replacement.py')
            other.write_bytes(replacement)
            other.replace(script)
            return hashed

        with patch.object(reader, 'get_path', return_value=str(script)), patch.object(reader, 'SCRIPT_SHA256', digest), patch.object(reader.hashlib, 'sha256', side_effect=hash_and_replace) as hashed, patch.object(reader.subprocess, 'run', return_value=result) as run:
            self.assertEqual(reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(self.tmp.name)), self.sample)
            hashed.assert_called_once_with(original)
            self.assertEqual(script.read_bytes(), replacement)
            self.assertEqual(run.call_args.kwargs['input'], original)
            self.assertEqual(run.call_args.args[0][2:5], ['-', 'sku', '001'])
            self.assertNotIn(str(script), run.call_args.args[0])

    def test_script_read_is_single_and_bounded(self):
        script = Path(self.tmp.name) / 'bounded.py'
        payload = b'# synthetic bounded source\n'
        script.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        result = subprocess.CompletedProcess([], 0, b'{}')
        fdopen = os.fdopen
        reads = []

        class Source:
            def __init__(self, fd, mode):
                self.file = fdopen(fd, mode)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.file.close()

            def fileno(self):
                return self.file.fileno()

            def read(self, size):
                reads.append(size)
                return self.file.read(size)

        with patch.object(reader, 'get_path', return_value=str(script)), patch.object(reader, 'SCRIPT_SHA256', digest), patch.object(reader.os, 'fdopen', side_effect=Source), patch.object(reader.subprocess, 'run', return_value=result) as run:
            reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(self.tmp.name))
            self.assertEqual(reads, [reader.MAX_SCRIPT + 1])
            self.assertEqual(run.call_args.kwargs['input'], payload)
        with patch.object(reader, 'get_path', return_value=str(script)), patch.object(reader, 'MAX_SCRIPT', len(payload) - 1), patch.object(reader.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, '^ozondata_tool_too_large$'):
                reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(self.tmp.name))
            run.assert_not_called()

    def test_symlink_replacement_before_open_is_rejected(self):
        script = Path(self.tmp.name) / 'race.py'
        target = Path(self.tmp.name) / 'target-race.py'
        script.write_bytes(b'# synthetic original\n')
        target.write_bytes(b'# synthetic replacement\n')
        open_file = os.open

        def replace_before_open(path, flags):
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertTrue(flags & os.O_NONBLOCK)
            script.unlink()
            script.symlink_to(target)
            return open_file(path, flags)

        def config(name, default=None):
            return self.tmp.name if name == 'OZON_DATA_HOME' else str(script)

        with patch.object(reader, 'get_path', side_effect=config), patch.object(reader.os, 'open', side_effect=replace_before_open), patch.object(reader.subprocess, 'run') as run:
            data, meta = collect('ops daily', {}, self.row)
            self.assertEqual(data, {})
            self.assertEqual(meta['status'], 'blocked')
            self.assertEqual(meta['missing_reasons'], ['ozondata_local_io_unavailable'])
            run.assert_not_called()

    def test_fifo_source_is_rejected_without_launch(self):
        script = Path(self.tmp.name) / 'fifo.py'
        os.mkfifo(script)
        with patch.object(reader, 'get_path', return_value=str(script)), patch.object(reader.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, '^ozondata_tool_unavailable$'):
                reader._execute('demo', '001', '2020-12-12', '2020-12-21', self.row['as_of'], Path(self.tmp.name))
            run.assert_not_called()

    def test_optional_existing_growth_consumer(self):
        from growth import handle
        data, _ = self.run_read(command='ops history')
        result = handle('ops history', {}, self.row, data)
        self.assertEqual(len(result['records']), 2)
        self.assertEqual(result['status'], 'partial')


if __name__ == '__main__':
    unittest.main()
