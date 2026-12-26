"""Red-team CLI regressions; synthetic local sources and no network access."""
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from core.cli import main


class Red4CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = Path(__file__).resolve().parent.parent

    def cli(self, args):
        out, err = io.StringIO(), io.StringIO()
        code = main(args, stdout=out, stderr=err)
        self.assertTrue(out.getvalue(), err.getvalue())
        result = json.loads(out.getvalue())
        self.assertIsInstance(result, dict)
        return code, result

    def write_json(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def assert_rejected(self, code, result):
        self.assertIn(code, (2, 3, 6), result)
        self.assertIn(result['status'], ('blocked', 'failed'), result)
        self.assertFalse(result.get('complete', False), result)
        self.assertTrue(result.get('error_type') == 'parameter_error'
                        or result.get('missing_reasons')
                        or any(item.get('missing_reasons')
                               for item in result.get('items', [])), result)

    def product_args(self, action):
        args = ['product', action, '--store', 'demo', '--sku', '001',
                '--fixture', str(self.project / 'core' / 'examples' / 'fixture.json')]
        if action == 'show':
            args += ['--fields', 'base']
        return args

    def test_r1_current_show_remains_available(self):
        code, result = self.cli(self.product_args('show'))
        self.assertEqual(code, 0, result)
        self.assertEqual(result['status'], 'ok', result)

    def test_r1_current_resolve_remains_available(self):
        code, result = self.cli(self.product_args('resolve'))
        self.assertEqual(code, 0, result)
        self.assertEqual(result['status'], 'ok', result)

    def test_r1_show_rejects_as_of(self):
        code, result = self.cli(self.product_args('show') +
                                ['--as-of', '2026-12-01T00:00:00Z'])
        self.assert_rejected(code, result)

    def test_r1_resolve_rejects_as_of(self):
        code, result = self.cli(self.product_args('resolve') +
                                ['--as-of', '2026-12-01T00:00:00Z'])
        self.assert_rejected(code, result)

    def test_r1_show_rejects_row_only_as_of(self):
        rows = self.write_json('rows.json', [{'as_of': '2026-12-01T00:00:00Z'}])
        code, result = self.cli(self.product_args('show') + ['--input', rows])
        self.assert_rejected(code, result)

    def test_r1_resolve_rejects_row_only_as_of(self):
        rows = self.write_json('rows.json', [{'as-of': '2026-12-01T00:00:00Z'}])
        code, result = self.cli(self.product_args('resolve') + ['--input', rows])
        self.assert_rejected(code, result)

    def test_r1_show_rejects_row_overridden_as_of(self):
        rows = self.write_json('rows.json', [{'as_of': '2026-12-01T00:00:00Z'}])
        code, result = self.cli(self.product_args('show') +
                                ['--as-of', '2026-11-01T00:00:00Z', '--input', rows])
        self.assert_rejected(code, result)

    def test_r1_resolve_rejects_row_overridden_as_of(self):
        rows = self.write_json('rows.json', [{'as_of': '2026-12-01T00:00:00Z'}])
        code, result = self.cli(self.product_args('resolve') +
                                ['--as-of', '2026-11-01T00:00:00Z', '--input', rows])
        self.assert_rejected(code, result)

    @staticmethod
    def mappings(value):
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from Red4CLITests.mappings(child)
        elif isinstance(value, list):
            for child in value:
                yield from Red4CLITests.mappings(child)

    def assert_finance_window(self, action):
        # No inherited environment credentials or real home/config directories.
        # Network tripwires fail the test even if a transport catches the error.
        env = {'HOME': str(self.root), 'USERPROFILE': str(self.root),
               'XDG_CONFIG_HOME': str(self.root / 'config'),
               'XDG_CACHE_HOME': str(self.root / 'cache')}
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, env, clear=True))
            trips = [stack.enter_context(patch(target, side_effect=
                     AssertionError('network forbidden in CLI regression')))
                     for target in ('socket.create_connection', 'socket.socket.connect',
                                    'socket.socket.connect_ex', 'socket.getaddrinfo',
                                    'urllib.request.urlopen', 'http.client.HTTPConnection.request')]
            code, result = self.cli(['finance', action, '--live', 'seller',
                                     '--store', 'demo', '--from', '2026-12-01',
                                     '--to', '2026-12-01'])
            for trip in trips:
                trip.assert_not_called()
        self.assertNotEqual(code, 0, result)
        self.assertNotIn(result['status'], ('ok', 'preview', 'skipped'), result)
        expected_start = '2026-11-30T21:00:00+00:00'
        expected_end = '2026-12-01T21:00:00+00:00'
        window = result['window']
        self.assertEqual(window['tz'], 'Europe/Moscow', result)
        self.assertEqual(window['start_inclusive'], expected_start, result)
        self.assertEqual(window['end_exclusive'], expected_end, result)
        details = [entry for entry in self.mappings(result.get('items', []))
                   if 'tz' in entry]
        self.assertTrue(details, result)
        bounded = 0
        for detail in details:
            self.assertEqual(detail['tz'], window['tz'], result)
            for start, end in (('start_inclusive', 'end_exclusive'),
                               ('from_inclusive', 'to_exclusive')):
                if start in detail or end in detail:
                    self.assertEqual(detail.get(start), expected_start, result)
                    self.assertEqual(detail.get(end), expected_end, result)
                    bounded += 1
        self.assertGreater(bounded, 0, result)

    def test_r2_accruals_default_business_window_without_credentials(self):
        self.assert_finance_window('accruals')

    def test_r2_transactions_default_business_window_without_credentials(self):
        self.assert_finance_window('transactions')

    def test_r2_export_default_business_window_without_credentials(self):
        self.assert_finance_window('export')

    def test_r3_ads_rejects_fixture_and_snapshot(self):
        code, result = self.cli(['ads', 'list', '--store', 'demo',
                                '--fixture', str(self.project / 'growth' / 'replay_sample.json'),
                                '--snapshot', str(self.project / 'growth' / 'example.json')])
        self.assert_rejected(code, result)

    def test_r3_ads_snapshot_alone_succeeds(self):
        code, result = self.cli(['ads', 'list', '--store', 'demo',
                                '--snapshot', str(self.project / 'growth' / 'example.json')])
        self.assertEqual(code, 0, result)
        self.assertEqual(result['status'], 'ok', result)
        self.assertTrue(result['complete'], result)
        self.assertTrue(result['items'], result)
        self.assertNotEqual(result['source']['kind'], 'local_fixture', result)


if __name__ == '__main__':
    unittest.main()
