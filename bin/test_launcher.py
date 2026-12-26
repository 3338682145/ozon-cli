"""Synthetic launcher regressions; no real adapters or credentials are used."""
import hashlib
import io
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from . import launcher


class LauncherTests(unittest.TestCase):
    def test_plain_command_is_unchanged_and_preserves_core_code(self):
        argv = ['product', 'show', '--sku', '001', '--fixture', 'demo.json']
        fake = types.ModuleType('core.cli')
        calls = []
        def main(args, **streams):
            calls.append(args)
            streams['stdout'].write('core-output\n')
            return 6
        fake.main = main
        out = io.StringIO()
        with patch.dict(sys.modules, {'core.cli': fake}):
            self.assertEqual(launcher.main(argv, stdout=out), 6)
        self.assertEqual(calls, [argv])
        self.assertEqual(out.getvalue(), 'core-output\n')
        self.assertTrue(sys.dont_write_bytecode)

    def test_help_appends_without_changing_core_help(self):
        fake = types.ModuleType('core.cli')
        fake.main = lambda args, **kw: kw['stdout'].write('core-help\n') and 0
        out = io.StringIO()
        with patch.dict(sys.modules, {'core.cli': fake}):
            self.assertEqual(launcher.main(['--help'], stdout=out), 0)
        self.assertTrue(out.getvalue().startswith('core-help\n'))
        self.assertIn('ozon doctor', out.getvalue())

    def test_alias_only_adds_scheme_no_network(self):
        for action in ('list', 'show', 'export'):
            self.assertEqual(launcher.expand(['fbo', action, '--store', 'demo']),
                             ['order', action, '--store', 'demo', '--scheme', 'fbo'])
        self.assertEqual(launcher.expand(['fbo', 'show', '--scheme=fbo']),
                         ['order', 'show', '--scheme=fbo'])
        self.assertEqual(launcher.expand(['fbo', '--help']), ['order', '--help'])
        for argv in (['fbo', 'delete'], ['fbo', 'list', '--scheme', 'fbs'],
                     ['fbo', 'list', '--scheme=fbo', '--scheme=fbo']):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                launcher.expand(argv)

    def test_days_timezone_and_inclusive_cutoff(self):
        now = datetime(2024, 3, 20, tzinfo=timezone.utc)
        argv = ['order', 'list', '--days', '3', '--as-of', '2024-03-10T23:30:00Z']
        result = launcher.expand(argv, now=now)
        self.assertNotIn('--days', result)
        self.assertEqual(result[-6:], ['--tz', 'Europe/Moscow', '--from',
                                       '2024-03-09', '--to', '2024-03-11'])
        result = launcher.expand(['fbo', 'export', '--days=1', '--tz=UTC'], now=now)
        self.assertEqual(result[-4:], ['--from', '2024-03-20', '--to', '2024-03-20'])
        self.assertIn('fbo', result)
        self.assertNotIn('--live', result)

    def test_days_all_supported_commands_and_no_default_changes(self):
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        for command in launcher.DAYS_COMMANDS:
            args = command.split()
            self.assertEqual(launcher.expand(args), args)
            result = launcher.expand(args + ['--days=2'], now=now)
            self.assertEqual(result[-4:], ['--from', '2023-12-31', '--to', '2024-01-01'])

    def test_days_invalid_cases_fail_before_core(self):
        cases = [
            ['--days=0'], ['--days=-1'], ['--days=1.5'], ['--days=１'],
            ['--days'], ['--days=1', '--days=2'], ['--days=9999999'],
            ['--days=1', '--from=2024-01-01'], ['--days=1', '--to=2024-01-01'],
            ['--days=1', '--tz=UTC', '--tz=UTC'], ['--days=1', '--tz=missing/zone'],
            ['--days=1', '--as-of=2999-01-01T00:00:00Z'],
            ['--days=1', '--as-of=2020-01-01T00:00:00'],
            ['--days=1', '--as-of=2020-01-01'],
            ['--days=1', '--as-of=2020-01-01T00:00:00Z', '--as-of=2020-01-01T00:00:00Z'],
        ]
        for flags in cases:
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                launcher.expand(['order', 'list'] + flags)
        with self.assertRaises(ValueError):
            launcher.expand(['product', 'show', '--days=1'])
        with self.assertRaises(ValueError):
            launcher.expand(['fbo', 'show', '--days=1'])

    def test_batch_overrides_refused_including_identical_values(self):
        fake = types.ModuleType('core.cli')
        for key in ('days', 'from', 'to', 'tz', 'as-of', 'as_of'):
            fake.read_rows = lambda path, k=key: [{k: 'same'}]
            with patch.dict(sys.modules, {'core.cli': fake}), self.subTest(key=key):
                with self.assertRaises(ValueError):
                    launcher.expand(['order', 'list', '--days=1', '--input=synthetic.json'])
        fake.read_rows = lambda path: [{'scheme': 'fbo'}]
        with patch.dict(sys.modules, {'core.cli': fake}):
            with self.assertRaises(ValueError):
                launcher.expand(['fbo', 'list', '--input=synthetic.csv'])
        fake.read_rows = lambda path: [{'store': 'demo', 'row_id': '1'}]
        with patch.dict(sys.modules, {'core.cli': fake}):
            self.assertIn('--from', launcher.expand(
                ['fbo', 'list', '--days=1', '--input=synthetic.jsonl']))

    def test_error_is_redacted_and_never_delegated(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(launcher, 'expand', side_effect=ValueError('/secret/store-key')):
            self.assertEqual(launcher.main(['fbo', 'list'], stdout=out, stderr=err), 2)
        self.assertNotIn('secret', out.getvalue() + err.getvalue())


class DoctorTests(unittest.TestCase):
    def _modules(self, root, *, bad_pin=False, audit=None):
        content = b'# synthetic, never executed\n'
        script = root / 'reader.py'
        script.write_bytes(content)
        profit = root / 'profit.py'
        profit.write_bytes(content)
        (root / 'engine').mkdir()
        (root / 'engine' / 'quote.py').write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        paths = {'OZON_DATA_SCRIPT': str(script), 'OZON_DATA_HOME': str(root),
                 'OZON_CLI_MCP_BIN': str(script), 'OZON_FINANCE_PROFIT_FILE': str(profit),
                 'OZON_AGENT_ROOT': str(root)}
        runtime = types.ModuleType('ozon_runtime')
        runtime.get_path = lambda key, default=None: paths.get(key, default)
        history = types.ModuleType('history_reads.reader')
        history.SCRIPT, history.SCRIPT_SHA256 = script, digest
        local_profit = types.ModuleType('finance.local_profit')
        local_profit.ENGINE_SHA256 = '0' * 64 if bad_pin else digest
        quote = types.ModuleType('finance.local_quote')
        quote.PINS = {'engine/quote.py': digest}
        contract = types.ModuleType('readonly_mcp.contract')
        contract.audit = audit or (lambda root: {'status': 'ok', 'checked': 2, 'issues': []})
        return {'ozon_runtime': runtime, 'history_reads.reader': history,
                'finance.local_profit': local_profit, 'finance.local_quote': quote,
                'readonly_mcp.contract': contract}

    def test_offline_pins_and_credentials_report_no_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            modules = self._modules(Path(temporary))
            out = io.StringIO()
            with patch.dict(sys.modules, modules), patch.object(
                    launcher.importlib.util, 'find_spec', return_value=object()), patch.dict(
                    launcher.os.environ, {'OZON_CLIENT_ID': 'private-client',
                                          'OZON_API_KEY': 'private-key'}, clear=True):
                self.assertEqual(launcher.main(['doctor'], stdout=out), 0)
            result = json.loads(out.getvalue())
            self.assertTrue(result['checks']['data_script']['pin_compatible'])
            self.assertEqual(result['network_requests'], 0)
            self.assertFalse(result['engines_executed'])
            self.assertNotIn(temporary, out.getvalue())
            self.assertNotIn('private-', out.getvalue())

    def test_pin_mismatch_and_missing_credentials_are_partial(self):
        with tempfile.TemporaryDirectory() as temporary:
            modules = self._modules(Path(temporary), bad_pin=True)
            with patch.dict(sys.modules, modules), patch.object(
                    launcher.importlib.util, 'find_spec', return_value=object()), patch.dict(
                    launcher.os.environ, {}, clear=True):
                out = io.StringIO()
                self.assertEqual(launcher.main(['doctor'], stdout=out), 4)
            result = json.loads(out.getvalue())
            self.assertFalse(result['checks']['profit_engine']['pin_compatible'])
            self.assertFalse(result['credentials']['seller_configured'])

    def test_runtime_value_error_is_refused_not_echoed(self):
        runtime = types.ModuleType('ozon_runtime')
        def invalid(*args, **kwargs):
            raise ValueError('/secret/config')
        runtime.get_path = invalid
        with patch.dict(sys.modules, {'ozon_runtime': runtime}), patch.object(
                launcher.importlib.util, 'find_spec', return_value=object()):
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(launcher.main(['doctor'], stdout=out, stderr=err), 2)
        self.assertNotIn('/secret', out.getvalue() + err.getvalue())

    def test_contract_root_priority_and_private_detail_redaction(self):
        calls = []
        def audit(root):
            calls.append(root)
            return {'status': 'partial', 'checked': ['private/store'],
                    'issues': [{'path': '/private/credential'}]}
        with tempfile.TemporaryDirectory() as temporary:
            modules = self._modules(Path(temporary), audit=audit)
            out = io.StringIO()
            with patch.dict(sys.modules, modules), patch.object(
                    launcher.importlib.util, 'find_spec', return_value=object()):
                self.assertEqual(launcher.main(
                    ['doctor', '--contracts', '--mcp-root=/synthetic/root'], stdout=out), 4)
            self.assertEqual(calls, ['/synthetic/root'])
            self.assertEqual(json.loads(out.getvalue())['contracts'],
                             {'status': 'partial', 'checked': 1, 'issues': ['contract_issue']})
            self.assertNotIn('private', out.getvalue())
            self.assertNotIn('/synthetic/root', out.getvalue())

    def test_contract_invalid_shape_is_blocked(self):
        for value in ({}, {'status': 'ok', 'checked': True, 'issues': []},
                      {'status': 'ok', 'checked': -1, 'issues': []}):
            self.assertEqual(launcher._contract_summary(value)['status'], 'blocked')

    def test_doctor_strict_options(self):
        for argv in (['doctor', '--live=seller'], ['doctor', '--mcp-root=x'],
                     ['doctor', '--contracts', '--contracts'],
                     ['doctor', '--contracts', '--mcp-root=x', '--mcp-root=y']):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                launcher.doctor(argv)


if __name__ == '__main__':
    unittest.main()
