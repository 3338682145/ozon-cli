"""Synthetic regressions; no transport, real environment or business calls."""
import io
import json
import sys
import types
import unittest
from unittest.mock import patch

from . import launcher
from .doctor_reports import LIMITATIONS, OPERATIONS, REASONS
from . import test_launcher as legacy_tests


class ContractProjectionTests(unittest.TestCase):
    def report(self):
        return {'status': 'partial', 'checked': 1,
                'checks': [{'operation_id': 'PostingAPI_GetFboPostingList',
                            'status': 'partial', 'lifecycle': 'deprecated',
                            'request_body_check': 'top_level_only',
                            'reasons': ['operation_deprecated'], 'path': '/private/token'}],
                'issues': [{'operation_id': 'PostingAPI_GetFboPostingList',
                            'reason': 'operation_deprecated', 'secret': '/private/token'}],
                'limitations': ['/private/token'], 'root': '/private/token'}

    def test_fixed_details_survive_without_external_prose(self):
        result = launcher._contract_summary(self.report())
        self.assertEqual(result['checked'], 1)
        self.assertEqual(result['checks'][0], {
            'operation_id': 'PostingAPI_GetFboPostingList', 'status': 'partial',
            'lifecycle': 'deprecated', 'request_body_check': 'top_level_only',
            'reasons': ['operation_deprecated']})
        self.assertEqual(result['issues'], [{'operation_id': 'PostingAPI_GetFboPostingList',
                                            'reason': 'operation_deprecated'}])
        self.assertEqual(result['limitations'], list(LIMITATIONS))
        self.assertNotIn('private', json.dumps(result))

    def test_unknown_and_compound_values_never_escape(self):
        report = self.report()
        report['checks'][0].update(status=['private'], lifecycle={'private': 'token'},
                                   request_body_check='/private/token',
                                   reasons=[['private'], '/private/token'])
        report['issues'] += [{'operation_id': '/private/token', 'reason': 'operation_missing'},
                             {'operation_id': 'SellerAPI_SellerInfo', 'reason': {'private': 'token'}}]
        result = launcher._contract_summary(report)
        self.assertEqual(result['checks'][0]['status'], 'blocked')
        self.assertEqual(result['checks'][0]['lifecycle'], 'unverified')
        self.assertEqual(result['checks'][0]['reasons'], ['contract_issue'])
        self.assertNotIn('private', json.dumps(result))

    def test_legacy_unknown_checks_keep_original_count_only_shape(self):
        for checks in (None, [], ['private'], [{'operation_id': '/private/token'}]):
            report = {'status': 'partial', 'checked': ['private'],
                      'issues': [{'path': '/private/token'}], 'checks': checks}
            self.assertEqual(launcher._contract_summary(report),
                             {'status': 'partial', 'checked': 1, 'issues': ['contract_issue']})

    def test_full_fixed_vocabulary_and_method_failures(self):
        checks = [{'operation_id': op, 'status': 'partial', 'lifecycle': 'current',
                   'request_body_check': 'unverified', 'reasons': sorted(REASONS)}
                  for op in sorted(OPERATIONS)]
        report = {'status': 'ok', 'checked': len(checks), 'checks': checks, 'issues': []}
        result = launcher._contract_summary(report)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(len(result['checks']), len(OPERATIONS))
        self.assertEqual(result['checks'][0]['reasons'], sorted(REASONS))

    def test_invalid_status_is_closed(self):
        self.assertEqual(launcher._contract_summary(
            {'status': [], 'checked': 1, 'issues': []})['status'], 'blocked')


class ToolsEntryTests(unittest.TestCase):
    def test_inventory_only_and_status_exit_codes(self):
        for status, code in (('ok', 0), ('partial', 4), ('blocked', 3)):
            module = types.ModuleType('readonly_mcp.tools_catalog')
            calls = []
            expected = {'status': status, 'tools': ['ozon_describe_method'],
                        'count': 1, 'pages': 1, 'missing_reasons': [], 'source': 'mcp_tools_list'}
            def inventory(store):
                calls.append(store)
                return expected
            module.inventory = inventory
            for flags in (['--tools', '--store', 'synthetic'],
                          ['--store=synthetic', '--tools']):
                out = io.StringIO()
                with patch.dict(sys.modules, {'readonly_mcp.tools_catalog': module}), patch.object(
                        launcher, 'expand', side_effect=AssertionError('business delegated')), patch.object(
                        launcher.importlib.util, 'find_spec', side_effect=AssertionError('offline doctor ran')):
                    self.assertEqual(launcher.main(['doctor'] + flags, stdout=out), code)
                self.assertEqual(json.loads(out.getvalue()), expected)
            self.assertEqual(calls, ['synthetic', 'synthetic'])

    def test_strict_flags_fail_before_inventory(self):
        module = types.ModuleType('readonly_mcp.tools_catalog')
        def forbidden(store):
            self.fail('inventory called with invalid arguments')
        module.inventory = forbidden
        flags = [[], ['--store='], ['--store', '  '], ['--store', 's\x00'],
                 ['--store'], ['--store=s', '--store=s'], ['--tools', '--store=s'],
                 ['--store=s', '--contracts'], ['--store=s', '--mcp-root=x'],
                 ['--store=s', '--live=seller'], ['--store=s', '--input=x.json'],
                 ['--store=s', '--apply'], ['--store=s', '--help'],
                 ['--store=s', 'extra'], ['--store=s', '--days=1']]
        with patch.dict(sys.modules, {'readonly_mcp.tools_catalog': module}):
            for extra in flags:
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    launcher.doctor(['doctor', '--tools'] + extra)
            with self.assertRaises(ValueError):
                launcher.doctor(['doctor', '--tools=true', '--store=s'])

    def test_inventory_failure_is_redacted(self):
        module = types.ModuleType('readonly_mcp.tools_catalog')
        def fail(store):
            raise RuntimeError('/private/credentials')
        module.inventory = fail
        out = io.StringIO()
        with patch.dict(sys.modules, {'readonly_mcp.tools_catalog': module}):
            self.assertEqual(launcher.main(['doctor', '--tools', '--store=s'], stdout=out), 3)
        self.assertNotIn('private', out.getvalue())


class CredentialHintsTests(unittest.TestCase):
    def test_hints_are_boolean_and_do_not_change_legacy_success(self):
        import tempfile
        from pathlib import Path
        for hints in ({}, {'OZON_CLI_STORE': 'private-store',
                           'OZON_PERFORMANCE_CLIENT_ID': 'private-id',
                           'OZON_PERFORMANCE_CLIENT_SECRET': 'private-secret'}):
            with tempfile.TemporaryDirectory() as temporary:
                modules = legacy_tests.DoctorTests()._modules(Path(temporary))
                env = {'OZON_CLIENT_ID': 'private-client', 'OZON_API_KEY': 'private-key', **hints}
                with patch.dict(sys.modules, modules), patch.object(
                        launcher.importlib.util, 'find_spec', return_value=object()), patch.dict(
                        launcher.os.environ, env, clear=True):
                    out = io.StringIO()
                    self.assertEqual(launcher.main(['doctor'], stdout=out), 0)
                credentials = json.loads(out.getvalue())['credentials']
                self.assertIs(credentials['store_binding_configured'], bool(hints))
                self.assertIs(credentials['performance_configured'], bool(hints))
                self.assertNotIn('private-', out.getvalue())


class AliasBoundaryTests(unittest.TestCase):
    def test_unknown_fbo_actions_and_date_row_overrides_never_reach_core(self):
        fake = types.ModuleType('core.cli')
        fake.read_rows = lambda path: [{'as_of': '2020-01-01T00:00:00Z'}]
        def forbidden(*args, **kwargs):
            self.fail('business main called')
        fake.main = forbidden
        with patch.dict(sys.modules, {'core.cli': fake}):
            for args in (['fbo', 'unknown'], ['fbo', 'show', '--days=1'],
                         ['order', 'unknown', '--days=1'],
                         ['fbo', 'list', '--days=1', '--input=x.json']):
                with self.subTest(args=args):
                    self.assertEqual(launcher.main(args, stdout=io.StringIO(), stderr=io.StringIO()), 2)


if __name__ == '__main__':
    unittest.main()
