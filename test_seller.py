"""Offline fake transports only; never invoke the installed seller skill."""
from contextlib import closing
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import seller


class SellerTests(unittest.TestCase):
    def call(self, command, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        rc = seller.run(command, argv, io.StringIO(), out, err, env or {})
        return rc, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def store_module(self, host='ru'):
        return types.SimpleNamespace(resolve=Mock(return_value={
            'store': 'demo', 'account': 'synthetic', 'shop_id': '42', 'host': host}))

    def plan(self, command, argv):
        return seller._plan(command, seller._parse(command, argv), {'OZON_CLI_STORE': 'demo'})

    def test_preview_shows_business_target_and_never_probes(self):
        with patch.object(seller, '_ready') as ready, patch.object(seller.subprocess, 'run') as run:
            rc, data, _ = self.call('market search', ['--query', 'private-query', '--pages', '2'])
        self.assertEqual(rc, 0)
        self.assertFalse(data['executed'])
        self.assertFalse(data['complete'])
        self.assertEqual(data['status'], 'preview')
        self.assertEqual(data['target']['query'], 'private-query')
        self.assertEqual(data['argv'], ['ozon-seller', 'market', 'search'])
        self.assertIn('window', data)
        ready.assert_not_called()
        run.assert_not_called()

    def test_allowlist_and_duplicates(self):
        cases = [['--query', 'x', '--query', 'y'], ['--query', 'x', '--account', 'arbitrary'],
                 ['--query', 'x', '--login'], ['--query', 'x', '--pages', '21'],
                 ['--query', 'x', '--out', 'file'], ['--query', '--help'],
                 ['--query=x'], ['--query', 'x', '--allow-network', '--allow-network']]
        with patch.object(seller.subprocess, 'run') as run:
            for argv in cases:
                self.assertEqual(self.call('market search', argv)[0], 2)
            run.assert_not_called()

    def test_public_market_mapping(self):
        for command, expected in [
            ('market detail', ['detail', '123', '--evidence', '--via', 'http']),
            ('market offers', ['detail', '123', '--evidence', '--offers', '--via', 'http']),
            ('market reviews', ['reviews', '--sku', '123', '--via', 'http']),
            ('market qa', ['qa', '--sku', '123', '--via', 'http'])]:
            self.assertEqual(self.plan(command, ['--sku', '123'])[0], expected)

    def test_account_mapping_and_host_no_guess(self):
        with patch.dict(sys.modules, {'stores': self.store_module('lotmi')}):
            for command, extra in [('market analysis', ['--category', '3']),
                                   ('market keywords', ['--query', 'q', '--pages', '2']),
                                   ('market wts', ['--query', 'q'])]:
                args, _ = self.plan(command, ['--store', 'demo'] + extra)
                self.assertEqual(args[args.index('--host') + 1], 'lotmi')
                if command == 'market keywords':
                    self.assertIn('task', args)
                    self.assertEqual(args[args.index('--text') + 1], 'q')
            self.assertEqual(self.call('market keywords', ['--store', 'demo'])[0], 2)
        with patch.dict(sys.modules, {'stores': self.store_module('unknown')}):
            with self.assertRaises(ValueError):
                self.plan('analytics search', ['--store', 'demo'])

    def test_analytics_windows_modes_and_snapshot_path(self):
        base = ['--store', 'demo', '--from', '2020-01-01', '--to', '2020-01-02']
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {'stores': self.store_module()}):
            snapshot = Path(directory) / 'snapshot.json'
            snapshot.write_text('{}')
            with self.assertRaises(ValueError):
                self.plan('analytics funnel', base)
            args, _ = self.plan('analytics funnel', base + ['--confirm-report-access'])
            self.assertIn('seller-funnel', args)
            for kind in ('search', 'keywords'):
                extra = [] if kind == 'search' else ['--sku', '123', '--collect']
                _, span = self.plan('analytics ' + kind, ['--store', 'demo'] + extra)
                self.assertEqual(span['timezone'], 'Asia/Shanghai')
                self.assertFalse(span['today_partial'])
                with self.assertRaises(ValueError):
                    self.plan('analytics ' + kind, base + extra + ['--tz', 'Europe/Moscow'])
            args, _ = self.plan('analytics keywords', base + ['--sku', '123', '--snapshot', str(snapshot)])
            self.assertEqual(args[args.index('--snapshot') + 1], str(snapshot))
            for extra in (['--snapshot'], ['--snapshot', str(snapshot), '--collect'],
                          ['--snapshot', str(snapshot) + '.missing'], []):
                with self.assertRaises(ValueError):
                    self.plan('analytics keywords', base + ['--sku', '123'] + extra)

    def fake_transport(self, args, **kwargs):
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
        self.assertNotIn('shell', kwargs)
        if any(kind in args for kind in ('reviews', 'wts', 'keywords')):
            payload = [{'sku': '123', 'text': 'business', 'api_token': 'secret'}]
        elif 'qa' in args:
            payload = {'count': 1}
            import sqlite3
            with closing(sqlite3.connect(args[args.index('--db') + 1])) as db, db:
                db.execute('CREATE TABLE fe_qa (sku TEXT, date TEXT, text TEXT, answers_n INTEGER, author TEXT)')
                db.executemany('INSERT INTO fe_qa VALUES (?, ?, ?, ?, ?)', [
                    ('123', '2020-01-01', 'business', 2, 'secret'),
                    ('999', '2020-01-01', 'other sku', 0, 'secret')])
        elif 'market' in args:
            payload = {'status': 'complete', 'category': '3', 'periods': [{'text': 'business'}]}
        else:
            payload = {'status': 'complete', 'coverage': {'complete': True},
                       'rows': [{'text': 'business'}], 'totals': {'count': 1}}
        if '--out' in args:
            Path(args[args.index('--out') + 1]).write_text(json.dumps(payload))
        else:
            kwargs['stdout'].write(json.dumps(payload).encode())
        return subprocess.CompletedProcess(args, 0)

    def test_disposable_outputs_and_no_default_database(self):
        with patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_paths', return_value=(Path('/synthetic/run.sh'), Path('/synthetic/venv/bin/python'), 'requirements')), \
             patch.object(seller, '_ready'), patch.object(Path, 'is_file', return_value=True), \
             patch.object(seller.subprocess, 'run', side_effect=self.fake_transport) as run:
            for command, argv in [('market reviews', ['--sku', '123']), ('market qa', ['--sku', '123']),
                                  ('market analysis', ['--store', 'demo', '--category', '3']),
                                  ('market wts', ['--store', 'demo', '--query', 'q', '--allow-browser']),
                                  ('market keywords', ['--store', 'demo', '--query', 'q'])]:
                rc, data, err = self.call(command, argv + ['--allow-network'], {'OZON_CLI_STORE': 'demo', 'TOKEN': 'secret'})
                self.assertEqual((rc, err), (0, ''))
                self.assertIn('business', json.dumps(data['data']))
                self.assertNotIn('secret', json.dumps(data))
                self.assertNotIn('other sku', json.dumps(data))
                actual = run.call_args.args[0]
                child = run.call_args.kwargs
                self.assertNotIn('TOKEN', child['env'])
                self.assertEqual(child['env']['OZON_SELLER_VENV'], '/synthetic/venv')
                self.assertIn('--out', actual)
                self.assertFalse(Path(child['cwd']).exists())
                if command in ('market reviews', 'market qa'):
                    self.assertIn('--db', actual)
                if command == 'market reviews':
                    self.assertIn('--json', actual)
                if command == 'market keywords':
                    self.assertTrue(child['env']['HOME'].startswith(child['cwd']))

    def test_snapshot_executes_without_network_permission_never_collects(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {'stores': self.store_module('lotmi')}), \
             patch.object(seller, '_ready'), patch.object(seller, '_paths', return_value=(Path('/fake/run'), Path('/fake/venv/bin/python'), 'pins')), \
             patch.object(Path, 'is_file', return_value=True), \
             patch.object(seller.subprocess, 'run', side_effect=self.fake_transport) as run:
            snapshot = Path(directory) / 'input.json'
            snapshot.write_text('{}')
            rc, data, _ = self.call('analytics keywords', ['--store', 'demo', '--sku', '1', '--snapshot', str(snapshot)], {'OZON_CLI_STORE': 'demo'})
            self.assertEqual(rc, 0)
            self.assertTrue(data['executed'])
            args = run.call_args.args[0]
            self.assertNotIn('--collect', args)
            self.assertEqual(args[args.index('--snapshot') + 1], str(snapshot))
            self.assertEqual(args[args.index('--host') + 1], 'lotmi')

    def test_failure_and_malformed_json_never_leak(self):
        def bad(args, **kwargs):
            kwargs['stdout'].write(b'private upstream log')
            return subprocess.CompletedProcess(args, 0)
        with patch.object(seller, '_ready'), patch.object(Path, 'is_file', return_value=True), \
             patch.object(seller.subprocess, 'run', side_effect=bad):
            rc, data, err = self.call('market detail', ['--sku', '123', '--allow-network'])
            self.assertEqual(rc, 1)
            self.assertIsNone(data)
            self.assertNotIn('private upstream', err)
        with patch.object(seller, '_ready'), patch.object(Path, 'is_file', return_value=True), \
             patch.object(seller.subprocess, 'run', return_value=subprocess.CompletedProcess([], 7, 'secret', 'secret')):
            rc, data, err = self.call('market reviews', ['--sku', '123', '--allow-network'])
            self.assertEqual(rc, 1)
            self.assertNotIn('secret', json.dumps(data) + err)
            self.assertNotIn('output', data)
            self.assertNotIn('upstream_stderr', data)

    def test_managed_json_bounds_and_explicit_markers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            for value, expected in [({}, {'data': {}}),
                                    ({'complete': True}, {'data': {'complete': True}, 'complete': True}),
                                    ({'partial': True}, {'data': {'partial': True}, 'partial': True,
                                                         'complete': False, 'gap': 'upstream_incomplete'}),
                                    ([], {'data': []})]:
                path.write_text(json.dumps(value))
                self.assertEqual(seller._managed_output(path), expected)
            for raw in ('log', 'null', '{"error":"secret"}', '{"complete":true,"partial":true}'):
                path.write_text(raw)
                with self.assertRaises(ValueError):
                    seller._managed_output(path)
            path.write_bytes(b' ' * (seller._MAX_OUTPUT + 1))
            with self.assertRaises(ValueError):
                seller._managed_output(path)

    def test_real_managed_shapes_and_nested_private_keys(self):
        shapes = [
            {'status': 'complete', 'query': 'tea', 'items': [{'sku': 1, 'title': 'Tea',
              'price': 35, 'accessToken': 'secret'}], 'pages': [{'page': 1, 'count': 1}]},
            {'status': 'complete', 'sku': 1, 'detail': {'title': 'Tea', 'description': 'normal business'},
             'offers': {'items': [{'seller': 'shop', 'price': 35, 'cookie': 'secret'}]}},
            {'status': 'complete', 'category': 2, 'periods': [{'sales': 3}]},
            [{'sku': 1, 'text': 'Good tea', 'date': '2020-01-01', 'rating': 5,
              'authorization': 'secret', 'answers_n': 2}, {'keyword': 'tea', 'frequency': 12}],
            {'status': 'complete_empty', 'coverage': {'complete': True}, 'rows': [],
             'totals': {'sales': 0}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            for shape in shapes:
                if isinstance(shape, dict):
                    shape.update(unknown='secret', stderr='secret', error_message='secret')
                path.write_text(json.dumps(shape))
                result = seller._managed_output(path)
                self.assertIn('data', result)
                self.assertNotIn('secret', json.dumps(result))
                if isinstance(shape, list):
                    self.assertEqual(len(result['data']), 2)
                    self.assertEqual(result['data'][0]['text'], 'Good tea')
                elif 'coverage' in shape:
                    self.assertTrue(result['complete'])
                elif 'detail' in shape:
                    self.assertEqual(result['data']['detail']['description'], 'normal business')

    def test_incomplete_coverage_and_error_preserve_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            for extra in ({'coverage': {'complete': False}}, {'errors': ['secret']}):
                payload = {'status': 'complete', 'rows': [{'sku': 1, 'sales': 3}], **extra}
                path.write_text(json.dumps(payload))
                result = seller._managed_output(path)
                self.assertEqual(result['data']['rows'], [{'sku': 1, 'sales': 3}])
                self.assertFalse(result['complete'])
                self.assertTrue(result['partial'])
                self.assertIn('gap', result)
                self.assertNotIn('secret', json.dumps(result))

    def test_nonzero_retains_evidence_and_normalizes_exit(self):
        def partial(args, **kwargs):
            kwargs['stdout'].write(json.dumps({'status': 'partial', 'sku': 123,
                'detail': {'title': 'Tea'}, 'stderr': 'secret'}).encode())
            return subprocess.CompletedProcess(args, 300)
        with patch.object(seller, '_ready'), patch.object(Path, 'is_file', return_value=True), \
             patch.object(seller.subprocess, 'run', side_effect=partial):
            rc, data, err = self.call('market detail', ['--sku', '123', '--allow-network'])
        self.assertEqual(rc, 1)
        self.assertEqual(data['data']['detail']['title'], 'Tea')
        self.assertTrue(data['partial'])
        self.assertFalse(data['complete'])
        self.assertEqual(data['gap'], 'upstream_nonzero')
        self.assertNotIn('secret', json.dumps(data) + err)

    def test_qa_missing_database_is_explicit(self):
        def summary(args, **kwargs):
            Path(args[args.index('--out') + 1]).write_text('{"count": 12}')
            return subprocess.CompletedProcess(args, 0)
        with patch.object(seller, '_ready'), \
             patch.object(seller, '_paths', return_value=(Path(__file__), Path(__file__), 'pins')), \
             patch.object(seller.subprocess, 'run', side_effect=summary):
            rc, data, _ = self.call('market qa', ['--sku', '123', '--allow-network'])
        self.assertEqual(rc, 1)
        self.assertEqual(data['data'], [])
        self.assertEqual(data['gap'], 'qa_rows_unavailable')

    def test_wts_ru_mapping_and_collect_requires_permission(self):
        with patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_ready') as ready, patch.object(seller.subprocess, 'run') as run:
            args, _ = self.plan('market wts', ['--store', 'demo', '--query', 'tea'])
            self.assertEqual(args[args.index('--host') + 1], 'ozon')
            rc, data, _ = self.call('analytics keywords',
                ['--store', 'demo', '--sku', '123', '--collect'], {'OZON_CLI_STORE': 'demo'})
            self.assertEqual(rc, 0)
            self.assertFalse(data['executed'])
            ready.assert_not_called()
            run.assert_not_called()

    def test_snapshot_rejects_symlink_directory_and_hidden_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'input.json'
            target.write_text('{}')
            link = root / 'link.json'
            link.symlink_to(target)
            hidden = root / '.auth.json'
            hidden.write_text('{}')
            for path in (root, link, hidden, root / 'missing.json'):
                with self.assertRaises((ValueError, OSError)):
                    seller._snapshot(str(path))

    def test_preflight_refusal_never_launches(self):
        with patch.object(seller, '_ready', side_effect=ValueError('not ready')), patch.object(seller.subprocess, 'run') as run:
            rc, data, err = self.call('market detail', ['--sku', '123', '--allow-network'])
            self.assertEqual(rc, 2)
            self.assertIsNone(data)
            self.assertFalse(json.loads(err)['executed'])
            run.assert_not_called()

    def test_exact_metadata_preflight(self):
        python = Mock()
        python.is_file.return_value = True
        python.parent.parent = Path('/synthetic/venv')
        requirements = Mock()
        requirements.read_text.return_value = 'example==1.2.3\n'
        distribution = types.SimpleNamespace(metadata={'Name': 'example'}, version='1.2.3')
        with patch.object(seller.os, 'access', return_value=True), \
             patch.object(Path, 'glob', return_value=[Path('/synthetic/site-packages')]), \
             patch.object(seller.importlib.metadata, 'distributions', return_value=[distribution]):
            seller._ready(python, requirements)
            distribution.version = '1.2.4'
            with self.assertRaises(ValueError):
                seller._ready(python, requirements)
            requirements.read_text.return_value = 'example>=1.2.3'
            with self.assertRaises(ValueError):
                seller._ready(python, requirements)

    def test_wts_requires_both_permissions_and_other_commands_reject_browser(self):
        with patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_ready') as ready, \
             patch.object(seller.subprocess, 'run') as transport:
            for flags in ([], ['--allow-network'], ['--allow-browser']):
                rc, data, err = self.call('market wts',
                    ['--store', 'demo', '--query', 'tea'] + flags, {'OZON_CLI_STORE': 'demo'})
                self.assertEqual((rc, err), (0, ''))
                self.assertFalse(data['executed'])
                self.assertEqual(data['required_permissions'], ['--allow-network', '--allow-browser'])
                self.assertTrue(data['missing_permissions'])
            for command in seller.COMMANDS:
                if command != 'market wts':
                    self.assertEqual(self.call(command, ['--allow-browser'])[0], 2)
            ready.assert_not_called()
            transport.assert_not_called()

    def test_wts_real_shape_zero_exit_missing_pages_preserves_items(self):
        def transport(args, **kwargs):
            payload = {'keyword': 'tea', 'searchSkus': [123],
                       'items': [{'sku': 123, 'title': 'Tea', 'token': 'secret'}],
                       'fetch_failed': failures}
            Path(args[args.index('--out') + 1]).write_text(json.dumps(payload))
            return subprocess.CompletedProcess(args, 0)
        with patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_ready'), \
             patch.object(seller, '_paths', return_value=(Path(__file__), Path(__file__), 'pins')), \
             patch.object(seller.subprocess, 'run', side_effect=transport):
            for failures in ([], [{'page': 2, 'error': 'secret raw upstream error'}]):
                rc, data, err = self.call('market wts',
                    ['--store', 'demo', '--query', 'tea', '--allow-network', '--allow-browser'],
                    {'OZON_CLI_STORE': 'demo'})
                self.assertEqual(rc, 1 if failures else 0)
                self.assertEqual(data['data']['items'], [{'sku': 123, 'title': 'Tea'}])
                self.assertEqual(data['data']['searchSkus'], [123])
                self.assertEqual(data['data']['keyword'], 'tea')
                self.assertNotIn('secret', json.dumps(data) + err)
                if failures:
                    self.assertEqual(data['gap'], 'upstream_missing_pages')
                    self.assertTrue(data['partial'])
                    self.assertFalse(data['complete'])

    def test_online_as_of_rejected_before_launch_but_date_ranges_supported(self):
        with patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_ready') as ready, patch.object(seller.subprocess, 'run') as transport:
            for command, extra in [('analytics search', []),
                                   ('analytics funnel', ['--confirm-report-access']),
                                   ('analytics keywords', ['--sku', '123', '--collect'])]:
                base = ['--store', 'demo', '--from', '2020-01-01', '--to', '2020-01-02'] + extra
                self.assertEqual(self.call(command, base + ['--as-of', '2020-01-03T00:00:00Z',
                    '--allow-network'], {'OZON_CLI_STORE': 'demo'})[0], 2)
                args, span = self.plan(command, base)
                self.assertEqual(span['from'], '2020-01-01')
                self.assertIn('--to', args)
            ready.assert_not_called()
            transport.assert_not_called()

    def test_snapshot_observed_at_cutoff_no_future_rows_leak(self):
        def transport(args, **kwargs):
            payload = {'rows': [{'keyword': 'future-evidence'}]}
            if observed is not None:
                payload['observed_at'] = observed
            kwargs['stdout'].write(json.dumps(payload).encode())
            return subprocess.CompletedProcess(args, 0)
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_ready'), \
             patch.object(seller, '_paths', return_value=(Path(__file__), Path(__file__), 'pins')), \
             patch.object(seller.subprocess, 'run', side_effect=transport):
            snapshot = Path(directory) / 'snapshot.json'
            snapshot.write_text('{}')
            base = ['--store', 'demo', '--sku', '123', '--snapshot', str(snapshot),
                    '--from', '2020-01-01', '--to', '2020-01-02']
            for observed in (None, 'invalid', '2020-01-02T00:00:00',
                             '2020-02-30T00:00:00Z', '2020-01-03T00:00:01Z',
                             '2020-01-03T00:00:00.0000001Z',
                             '2020-01-03T08:00:00.0000001+08:00',
                             '2020-01-03T00:00:00.000001Z',
                             '2020-01-03T00:00:00+00:60',
                             '2020-01-03T00:00:00-00:60',
                             '2020-01-03T01:00:00-01:00'):
                rc, data, err = self.call('analytics keywords',
                    base + ['--as-of', '2020-01-03T00:00:00Z'], {'OZON_CLI_STORE': 'demo'})
                self.assertNotEqual(rc, 0)
                self.assertIsNone(data)
                self.assertNotIn('future-evidence', err)
            for observed in ('2020-01-03T00:00:00Z', '2020-01-03T08:00:00+08:00',
                             '2020-01-03T00:00:00.0000000Z'):
                rc, data, err = self.call('analytics keywords',
                    base + ['--as-of', '2020-01-03T00:00:00Z'], {'OZON_CLI_STORE': 'demo'})
                self.assertEqual((rc, err), (0, ''))
                self.assertEqual(data['data']['observed_at'], observed)
            observed = '2025-01-03T00:00:00Z'
            rc, data, _ = self.call('analytics keywords', base, {'OZON_CLI_STORE': 'demo'})
            self.assertEqual(rc, 0)
            self.assertEqual(data['data']['observed_at'], observed)

    def test_timestamp_lossless_precision_and_valid_clock_offset(self):
        for value in ('2020-01-03T00:00:00.1234561Z',
                      '2020-01-03T24:00:00Z', '2020-01-03T00:60:00Z',
                      '2020-01-03T00:00:60Z', '2020-01-03T00:00:00+24:00',
                      '2020-01-03T00:00:00+01:60', '2020-01-03T00:00:00-01:60'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                seller._timestamp(value)
        self.assertEqual(seller._timestamp('2020-01-03T00:00:00.123456000Z'),
                         seller._timestamp('2020-01-03T00:00:00.123456Z'))
        self.assertEqual(seller._timestamp('2020-01-03T00:00:00.0000000Z'),
                         seller._timestamp('2020-01-03T00:00:00Z'))

    def test_report_semantics_preserve_structure_and_filter_private_keys(self):
        semantics = {
            'time_zone': None,
            'time_zone_note': {'source': 'upstream', 'known': False},
            'totals_scope': {'kind': 'all_queries', 'dimensions': ['day', 'sku']},
            'row_scope': [{'kind': 'returned_rows', 'limit': 100}],
            'search_attribution': {'model': 'last_search', 'window_days': 7},
            'ranking': [{'metric': 'orders', 'direction': 'descending', 'rank': 1}],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            payload = json.loads(json.dumps(semantics))
            payload['time_zone_note']['accessToken'] = 'sensitive-sentinel'
            payload['totals_scope']['request_headers'] = {'X-Key': 'sensitive-sentinel'}
            payload['row_scope'][0]['clientSecret'] = 'sensitive-sentinel'
            payload['search_attribution']['session_id'] = 'sensitive-sentinel'
            payload['ranking'][0]['bearer'] = 'sensitive-sentinel'
            payload.update(rows=[{'sku': 1, 'ranking': {'rank': 1, 'cookie': 'sensitive-sentinel'}}],
                           unknown={'safe': 'sensitive-sentinel'})
            path.write_text(json.dumps(payload))
            result = seller._managed_output(path)
            for key, value in semantics.items():
                self.assertEqual(result['data'][key], value)
            self.assertEqual(result['data']['rows'], [{'sku': 1, 'ranking': {'rank': 1}}])
            self.assertNotIn('sensitive-sentinel', json.dumps(result))
            self.assertNotIn('complete', result)
            self.assertNotIn('timezone', result['data'])

    def test_missing_semantics_are_not_inferred_and_nested_semantics_survive(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            path.write_text(json.dumps({'rows': [{'time_zone': 'upstream-zone',
                                                  'totals_scope': {'kind': 'row'}}]}))
            data = seller._managed_output(path)['data']
            self.assertEqual(data, {'rows': [{'time_zone': 'upstream-zone',
                                              'totals_scope': {'kind': 'row'}}]})
            for key in ('time_zone', 'time_zone_note', 'totals_scope', 'row_scope',
                        'search_attribution', 'ranking'):
                self.assertNotIn(key, data)

    def test_paths_release_layout_and_marker_never_choose_home_skill(self):
        cases = [('/synthetic/releases/v2/seller.py', False, '/synthetic/releases/v2/deps/seller'),
                 ('/synthetic/package/seller.py', True, '/synthetic/package/deps/seller'),
                 ('/synthetic/source/seller.py', False, '/synthetic/home/.agents/skills/ozon-seller')]
        for module, marker, expected in cases:
            with self.subTest(module=module, marker=marker), \
                 patch.object(Path, 'resolve', return_value=Path(module)), \
                 patch.object(Path, 'home', return_value=Path('/synthetic/home')), \
                 patch.object(Path, 'exists', return_value=marker):
                launcher, python, requirements = seller._paths()
            self.assertEqual(launcher, Path(expected) / 'scripts/run.sh')
            self.assertEqual(requirements, Path(expected) / 'requirements.txt')
            self.assertEqual(python, Path('/synthetic/home/.ozon-seller/venv/bin/python'))

    def test_missing_release_launcher_fails_without_fallback_or_execution(self):
        with patch.object(Path, 'resolve', return_value=Path('/synthetic/releases/v2/seller.py')), \
             patch.object(Path, 'home', return_value=Path('/synthetic/home')), \
             patch.object(Path, 'is_file', return_value=False), \
             patch.object(seller, '_ready') as ready, \
             patch.object(seller.subprocess, 'run') as transport:
            rc, data, err = self.call('market detail', ['--sku', '123', '--allow-network'])
        self.assertEqual(rc, 2)
        self.assertIsNone(data)
        self.assertFalse(json.loads(err)['executed'])
        ready.assert_called_once_with(Path('/synthetic/home/.ozon-seller/venv/bin/python'),
                                      Path('/synthetic/releases/v2/deps/seller/requirements.txt'))
        transport.assert_not_called()

    def test_bridge_forwarding_preview_and_machine(self):
        import cli
        import stores
        env = {'OZON_CLI_STORE': 'demo', 'OZON_CLI_STORES': json.dumps({
            'demo': {'account': 'synthetic', 'shop_id': '42', 'host': 'ru'}})}

        def transport(args, **kwargs):
            self.assertEqual(args[args.index('--via') + 1], 'bridge')
            self.assertNotIn('--allow-browser', args)
            if '--tab' in args:
                self.assertEqual(args[args.index('--tab') + 1], seller._BRIDGE_TAB)
            kwargs['stdout'].write(json.dumps({
                'status': 'complete', 'coverage': {'complete': True},
                'rows': [{'sku': 123, 'sales': 7, 'account': 'synthetic',
                          'shopId': 42, 'companyId': 'private-company',
                          'sessionId': 'private-session',
                          'url': 'https://example.invalid/?token=private-token',
                          'text': 'synthetic https://example.invalid/?token=private-token'}]
            }).encode())
            return subprocess.CompletedProcess(args, 0)

        with patch.dict(sys.modules, {'stores': stores}), \
             patch.object(seller, '_ready') as ready, \
             patch.object(seller, '_paths', return_value=(Path(__file__), Path(__file__), 'pins')), \
             patch.object(seller.subprocess, 'run', side_effect=transport) as upstream:
            for command, extra in [('analytics search', []),
                                   ('analytics funnel', ['--confirm-report-access']),
                                   ('analytics keywords', ['--sku', '123', '--collect'])]:
                base = ['--store', 'demo', '--allow-browser'] + extra
                rc, data, err = self.call(command, base, env)
                self.assertEqual((rc, err), (0, ''))
                self.assertFalse(data['executed'])
                self.assertNotIn('demo', json.dumps(data))
                ready.assert_not_called()
                upstream.assert_not_called()
            for command, extra in [('analytics search', []),
                                   ('analytics funnel', ['--confirm-report-access']),
                                   ('analytics keywords', ['--sku', '123', '--collect'])]:
                for tab in ([], ['--tab', seller._BRIDGE_TAB]):
                    out, err = io.StringIO(), io.StringIO()
                    rc = cli.main(['--machine'] + command.split() +
                        ['--store', 'demo', '--allow-network', '--allow-browser'] + extra + tab,
                        stdin=io.StringIO(), stdout=out, stderr=err,
                        environ=env)
                    self.assertEqual((rc, err.getvalue()), (0, ''))
                    envelope = json.loads(out.getvalue())
                    self.assertEqual(envelope['data']['data']['rows'][0]['sales'], 7)
                    self.assertTrue(envelope['data']['complete'])
                    for private in ('synthetic', 'demo', 'private-company', 'private-session', 'private-token', 'example.invalid'):
                        self.assertNotIn(private, out.getvalue())

    def test_bridge_rejections_and_http_default(self):
        with patch.dict(sys.modules, {'stores': self.store_module()}):
            base = ['--store', 'demo']
            args, _ = self.plan('analytics search', base)
            self.assertNotIn('--via', args)
            for extra in (['--tab', seller._BRIDGE_TAB],
                          ['--allow-browser', '--tab', seller._BRIDGE_TAB + '?x=1'],
                          ['--allow-browser', '--tab', seller._BRIDGE_TAB + '/'],
                          ['--allow-browser', '--tab', 'javascript:alert(1)']):
                with self.assertRaises(ValueError):
                    self.plan('analytics search', base + extra)
            with self.assertRaises(ValueError):
                self.plan('analytics keywords', base + ['--sku', '123', '--allow-browser',
                    '--snapshot', 'unused.json'])
        with patch.dict(sys.modules, {'stores': self.store_module('lotmi')}):
            with self.assertRaises(ValueError):
                self.plan('analytics search', ['--store', 'demo', '--allow-browser'])

    def test_bridge_error_retains_rows_and_coverage(self):
        def transport(args, **kwargs):
            kwargs['stdout'].write(json.dumps({'status': 'partial',
                'rows': [{'sku': 123, 'sales': 5, 'session_id': 'private-session'}],
                'errors': ['private-session https://invalid/?token=secret']}).encode())
            return subprocess.CompletedProcess(args, 7)
        with patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_ready'), \
             patch.object(seller, '_paths', return_value=(Path(__file__), Path(__file__), 'pins')), \
             patch.object(seller.subprocess, 'run', side_effect=transport):
            rc, data, err = self.call('analytics search',
                ['--store', 'demo', '--allow-network', '--allow-browser'], {'OZON_CLI_STORE': 'demo'})
        self.assertEqual(rc, 1)
        self.assertEqual(data['data']['rows'], [{'sku': 123, 'sales': 5}])
        self.assertEqual(data['gap'], 'upstream_nonzero')
        self.assertTrue(data['partial'])
        self.assertNotIn('private-session', json.dumps(data) + err)

    def test_bridge_exact_fields_preserve_business_values(self):
        row = {'seller_sku': 'complete', 'SKU': '1', 'date': '2020-01-01',
               'amount': 1, 'keyword': 'complete', 'shopper_count': 1,
               'seller': 'complete', 'shop_id': 1, 'sessionId': 'private',
               'text': 'complete https://invalid/?token=private', 'token': 'private'}
        result = seller._bridge_clean({'status': 'complete', 'coverage': {'complete': True},
                                       'rows': [row]}, ('1', 'complete'))
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['coverage'], {'complete': True})
        for key in ('seller_sku', 'SKU', 'date', 'amount', 'keyword', 'shopper_count'):
            self.assertEqual(result['rows'][0][key], row[key])
        for key in ('seller', 'shop_id', 'sessionId', 'token'):
            self.assertNotIn(key, result['rows'][0])
        self.assertNotIn('private', json.dumps(result))

    def test_bridge_final_output_preserves_only_safe_top_level_error_code(self):
        def transport(args, **kwargs):
            kwargs['stdout'].write(json.dumps({
                'status': 'transport_unavailable',
                'error': 'private exception token=private',
                'rows': [{'sku': 123, 'sales': 5,
                          'error_code': 'permission_denied',
                          'error': 'private exception', 'session_id': 'private'}],
            }).encode())
            return subprocess.CompletedProcess(args, 1)

        with patch.dict(sys.modules, {'stores': self.store_module()}), \
             patch.object(seller, '_ready'), \
             patch.object(seller, '_paths', return_value=(Path(__file__), Path(__file__), 'pins')), \
             patch.object(seller.subprocess, 'run', side_effect=transport):
            rc, data, err = self.call('analytics search',
                ['--store', 'demo', '--allow-network', '--allow-browser'],
                {'OZON_CLI_STORE': 'demo'})
        self.assertEqual((rc, err), (1, ''))
        self.assertEqual(data['error_code'], 'transport_unavailable')
        self.assertEqual(data['data']['rows'], [{'sku': 123, 'sales': 5}])
        self.assertFalse(data['complete'])
        self.assertTrue(data['partial'])
        self.assertEqual(data['gap'], 'upstream_nonzero')
        self.assertNotIn('private', json.dumps(data))
        self.assertNotIn('error', data)
        self.assertNotIn('error_code', seller._bridge_clean({'error_code': 'private exception'}))

    def test_bridge_safe_error_categories(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            for category in seller._SAFE_ERRORS:
                path.write_text(json.dumps({'error': {'code': category,
                    'message': 'private exception'}, 'rows': [{'SKU': 1}]}))
                result = seller._managed_output(path, bridge=True)
                self.assertEqual(result['error_code'], category)
                self.assertEqual(result['data']['rows'], [{'SKU': 1}])
                self.assertNotIn('private', json.dumps(result))
            path.write_text(json.dumps({'error_code': 'private exception', 'status': 'failed'}))
            self.assertNotIn('private', json.dumps(seller._managed_output(path, bridge=True)))

    def test_bridge_status_failures_are_safe_and_preserve_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            for category in seller._SAFE_ERRORS:
                for field in ('status', 'failure_status'):
                    payload = {'status': 'partial', field: category,
                               'reason': 'private binding details',
                               'rows': [{'sku': 123, 'sales': 5}],
                               'coverage': {'complete': False}}
                    path.write_text(json.dumps(payload))
                    result = seller._managed_output(path, bridge=True)
                    self.assertEqual(result['error_code'], category)
                    self.assertFalse(result['complete'])
                    self.assertTrue(result['partial'])
                    self.assertEqual(result['data']['rows'], payload['rows'])
                    self.assertEqual(result['data']['coverage'], payload['coverage'])
                    self.assertNotIn('private', json.dumps(result))
            path.write_text(json.dumps({'status': 'scope_mismatch', 'rows': [],
                                        'coverage': {'complete': False}}))
            self.assertNotIn('error_code', seller._managed_output(path))
            path.write_text(json.dumps({'status': 'ok', 'failure_status': 'private'}))
            self.assertNotIn('private', json.dumps(seller._managed_output(path, bridge=True)))

    def test_execute_bridge_detection_is_analytics_only(self):
        for command in ('analytics search', 'analytics funnel', 'analytics keywords', 'market wts'):
            with patch.object(seller.subprocess, 'run',
                              return_value=subprocess.CompletedProcess([], 0)), \
                 patch.object(seller, '_managed_output', return_value={
                     'data': {'rows': []}, 'complete': False, 'partial': True}) as managed:
                code, _ = seller._execute(command, ['--via', 'bridge'],
                                          Path('/fake/run'), Path('/fake/python'), {})
            self.assertEqual(code, 1)
            self.assertEqual(managed.call_args.kwargs['bridge'], command.startswith('analytics '))

    def test_bridge_company_fields_are_exact_and_recursive(self):
        row = {'companyId': 'private', 'company_id': 'private',
               'companyName': 'private', 'company_sales': 7, 'sku': 123}
        self.assertEqual(seller._bridge_clean({'rows': [row]}),
                         {'rows': [{'company_sales': 7, 'sku': 123}]})
        self.assertEqual(seller._clean(row), row)

    def test_bridge_help_routes(self):
        import cli
        with patch.object(seller.subprocess, 'run') as upstream:
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(cli.main(['help', '--json'], stdin=io.StringIO(),
                stdout=out, stderr=err, environ={}), 0)
            self.assertIn('--allow-browser', out.getvalue())
            for command in ('analytics search', 'analytics funnel', 'analytics keywords'):
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(cli.main(command.split() + ['--help'], stdin=io.StringIO(),
                    stdout=out, stderr=err, environ={}), 0)
                self.assertIn('requires --allow-network', out.getvalue())
            upstream.assert_not_called()

    def test_help_never_runs(self):
        with patch.object(seller.subprocess, 'run') as run:
            for command in seller.COMMANDS:
                self.assertEqual(self.call(command, ['--help'])[0], 0)
            run.assert_not_called()
