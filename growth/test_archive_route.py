"""Synthetic routing regression; no adapter/network/credential access."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import tempfile

from growth import COMMANDS, handle
from growth import implementation as impl


class ArchiveRouteTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / 'archive.json'
        self.path.write_text('{}', encoding='utf-8')
        self.row = {'store': 'demo', 'archive_kind': 'wordstat',
                    'snapshot': str(self.path), 'source': 'wordstat', 'query': 'toy'}
        self.data = {'growth': {'market_search': {
            'complete': True, 'observed_at': '2026-12-21T09:00:00Z',
            'provenance': {'sha256': 'a' * 64, 'raw_denominator': '12'},
            'records': [{'store': 'demo', 'source': 'wordstat', 'query': 'toy',
                         'target_sku': '001', 'region': 'test', 'buyers': None}]}}}

    def call(self, command='market search', row=None, data=None):
        return handle(command, {}, self.row if row is None else row, {} if data is None else data)

    def test_registry_only_four_commands(self):
        expected = {'market search', 'market product', 'ops daily', 'ops weekly'}
        for command, spec in COMMANDS.items():
            for key in ('archive-kind', 'archive-store', 'observed-at'):
                self.assertEqual(key in spec['options'], command in expected)

    def test_whitelist_flat_parameters_and_no_external_reload(self):
        for kind in ('wordstat', 'seerfar', 'wts'):
            row = dict(self.row, archive_kind=kind, archive_store='raw-demo',
                       observed_at='2026-12-21T09:00:00Z')
            adapter = Mock(return_value=deepcopy(self.data))
            with patch('growth.archive_route.importlib.import_module', return_value=SimpleNamespace(adapt=adapter)) as importer, \
                 patch.object(impl, '_load', wraps=impl._load) as loader:
                result = self.call(row=row)
            importer.assert_called_once_with('market_archive')
            adapter.assert_called_once_with('market search', row)
            for call in loader.call_args_list:
                self.assertNotIn('snapshot', call.args[0])
                self.assertNotIn('archive_kind', call.args[0])
            self.assertEqual(result['status'], 'ok')
            self.assertIsNone(result['records'][0]['buyers'])
            self.assertEqual(result['sources'][0]['provenance']['raw_denominator'], '12')
            self.assertIn('snapshot', row)

    def test_product_query_and_source_filters(self):
        data = deepcopy(self.data)
        data['growth']['market_product'] = deepcopy(data['growth']['market_search'])
        for command, change in [('market search', {'query': 'wrong'}),
                                ('market search', {'source': 'other'}),
                                ('market product', {'target_sku': '002'})]:
            with self.subTest(command=command, change=change), patch(
                    'growth.archive_route.importlib.import_module',
                    return_value=SimpleNamespace(adapt=Mock(return_value=data))):
                result = self.call(command, dict(self.row, **change))
                self.assertEqual(result['status'], 'partial')
                self.assertEqual(result['records'], [])
                self.assertIn('archive_no_matching_records', result['missing_reasons'])

    def test_forbidden_inputs_rejected_before_import(self):
        rows = [dict(self.row, **{key: value}) for key, value in
                [('fixture', ''), ('input', 'x.json'), ('live', 'seller'),
                 ('collect', False), ('archive_kind', ['wordstat']),
                 ('archive_kind', 'os'), ('snapshot', True),
                 ('observed_at', '2026-12-21'), ('archive_store', ['demo'])]]
        rows += [{key: value for key, value in self.row.items() if key != 'snapshot'},
                 {'store': 'demo', 'observed_at': '2026-12-21T09:00:00Z'}]
        with patch('growth.archive_route.importlib.import_module') as importer:
            for row in rows:
                with self.subTest(row=row), self.assertRaises(ValueError):
                    self.call(row=row)
            with self.assertRaises(ValueError):
                self.call(data={'growth': {}})
            for command in ('market rank', 'analytics search', 'ops history', 'ads list'):
                row = dict(self.row, shop_id='demo', sku='001')
                with self.subTest(command=command), self.assertRaises(ValueError):
                    self.call(command, row)
            importer.assert_not_called()

    def test_symlink_directory_and_oversize_rejected(self):
        link = self.path.with_name('link.json')
        link.symlink_to(self.path)
        large = self.path.with_name('large.json')
        with large.open('wb') as stream:
            stream.truncate(20_000_001)
        with patch('growth.archive_route.importlib.import_module') as importer:
            for path in (link, self.path.parent, large):
                with self.subTest(path=str(path)), self.assertRaises(ValueError):
                    self.call(row=dict(self.row, snapshot=str(path)))
            importer.assert_not_called()

    def test_cockpit_daily_weekly_require_time_evidence(self):
        for verb in ('daily', 'weekly'):
            row = {'store': 'demo', 'archive_kind': 'cockpit', 'snapshot': str(self.path),
                   'from': '2026-12-20', 'to': '2026-12-20',
                   'as_of': '2026-12-21T10:00:00Z'}
            env = {'complete': True, 'observed_at': '2026-12-21T09:00:00Z',
                   'records': [{'store': 'demo', 'orders': None}]}
            with patch('growth.archive_route.importlib.import_module', return_value=SimpleNamespace(
                    adapt=Mock(return_value={'growth': {'ops_metrics': env}}))) as importer:
                result = self.call('ops ' + verb, row)
            importer.assert_called_once_with('daily_archive')
            self.assertEqual(result['status'], 'partial')
            self.assertEqual(result['sources'][0]['records'], [])
            self.assertIn('history_unavailable', result['missing_reasons'])

    def test_ozon_market_search_route(self):
        row = dict(self.row, archive_kind='ozon-market', source='ozon-market')
        data = deepcopy(self.data)
        data['growth']['market_search']['records'][0]['source'] = 'ozon-market'
        adapter = Mock(return_value=data)
        with patch('growth.archive_route.importlib.import_module',
                   return_value=SimpleNamespace(adapt=adapter)) as importer:
            result = self.call(row=row)
        importer.assert_called_once_with('search_archive')
        adapter.assert_called_once_with('market search', row)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['requests_sent'], 0)

    def test_workbook_daily_weekly_route(self):
        for verb in ('daily', 'weekly'):
            command = 'ops ' + verb
            row = {'store': 'demo', 'archive_kind': 'workbook',
                   'snapshot': str(self.path), 'from': '2026-12-20',
                   'to': '2026-12-20'}
            data = {'growth': {'ops_metrics': {
                'complete': True, 'observed_at': '2026-12-21T09:00:00Z',
                'records': [{'store': 'demo', 'date': '2026-12-20',
                             'orders': None}]}}}
            adapter = Mock(return_value=data)
            with self.subTest(command=command), patch(
                    'growth.archive_route.importlib.import_module',
                    return_value=SimpleNamespace(adapt=adapter)) as importer:
                result = self.call(command, row)
                importer.assert_called_once_with('workbook_archive')
                adapter.assert_called_once_with(command, row)
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(result['requests_sent'], 0)
                self.assertIsNone(result['sources'][0]['records'][0]['orders'])

    def test_new_routes_reject_mixed_sources_before_import_or_load(self):
        routes = [('market search', dict(self.row, archive_kind='ozon-market',
                                        source='ozon-market'))]
        routes += [('ops ' + verb, {
            'store': 'demo', 'archive_kind': 'workbook',
            'snapshot': str(self.path), 'from': '2026-12-20',
            'to': '2026-12-20'}) for verb in ('daily', 'weekly')]
        with patch('growth.archive_route.importlib.import_module') as importer, \
             patch.object(impl, '_load') as loader:
            for command, row in routes:
                for key, value in [('live', False), ('fixture', ''),
                                   ('input', 'mixed.json'), ('collect', False)]:
                    with self.subTest(command=command, key=key), self.assertRaises(ValueError):
                        self.call(command, dict(row, **{key: value}))
                with self.subTest(command=command, data=True), self.assertRaises(ValueError):
                    self.call(command, row, {'growth': {}})
            importer.assert_not_called()
            loader.assert_not_called()

    def test_new_route_command_and_source_mismatch_before_import(self):
        rows = [('market product', dict(self.row, archive_kind='ozon-market',
                                        source='ozon-market', target_sku='001')),
                ('market search', dict(self.row, archive_kind='workbook'))]
        rows += [('market search', dict(self.row, archive_kind='ozon-market',
                                        source=source))
                 for source in (None, 'wordstat', ['ozon-market'])]
        with patch('growth.archive_route.importlib.import_module') as importer:
            for command, row in rows:
                with self.subTest(command=command, row=row), self.assertRaises(ValueError):
                    self.call(command, row)
            importer.assert_not_called()

    def test_unavailable_and_invalid_adapter_fail_closed(self):
        with patch('growth.archive_route.importlib.import_module', side_effect=ImportError):
            with self.assertRaises(ValueError):
                self.call()
        with patch('growth.archive_route.importlib.import_module',
                   return_value=SimpleNamespace(adapt=Mock(return_value=[]))):
            with self.assertRaises(ValueError):
                self.call()
