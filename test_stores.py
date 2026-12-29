"""Offline tests for non-secret store mapping (no Gateway or transport)."""
import copy
import json
import unittest
from unittest.mock import patch

import stores


class StoresTests(unittest.TestCase):
    def setUp(self):
        self.config = {'demo': {'aliases': ['a', 'demo-ru'],
                                'account': 'accountname', 'shop_id': '123',
                                'host': 'ru'}}
        self.env = {'OZON_CLI_STORES': json.dumps(self.config),
                    'OZON_CLI_STORE': 'a'}

    def resolve_config(self, config, name='demo'):
        return stores.resolve(name, {'OZON_CLI_STORES': json.dumps(config)})

    def test_alias_and_canonical(self):
        expected = {'store': 'demo', 'account': 'accountname',
                    'shop_id': '123', 'host': 'ru'}
        for name in ('a', 'demo-ru', 'demo'):
            with self.subTest(name=name):
                self.assertEqual(stores.resolve(name, self.env), expected)
        first = stores.resolve('a', self.env)
        first['account'] = 'changed'
        self.assertEqual(stores.resolve('a', self.env), expected)

    def test_unmapped_no_identity_inference(self):
        for env in ({}, self.env, {'OZON_CLI_STORES': '{}'}):
            for name in ('123', 'unknown', 'Demo'):
                with self.subTest(name=name, configured=bool(env)):
                    self.assertEqual(stores.resolve(name, env),
                                     dict(store=name, account=None,
                                          shop_id=None, host=None))

    def test_minimal_entry_and_lotmi(self):
        self.assertEqual(self.resolve_config({'demo': {}}),
                         dict(store='demo', account=None, shop_id=None, host=None))
        self.config['demo']['host'] = 'lotmi'
        self.assertEqual(self.resolve_config(self.config)['host'], 'lotmi')

    def test_bad_selection(self):
        for name in (None, 123, True, '', ' ', 'a/b', 'a.b', 'a\n',
                     'a' * 65, '店铺', '--store=x'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    stores.resolve(name, {})
        self.assertEqual(stores.resolve('a' * 64, {})['store'], 'a' * 64)

    def test_invalid_json_or_root(self):
        for raw in ('', '{', 'null', '[]', 'true', '42', 'NaN',
                    '{"demo":NaN}', '{"demo":Infinity}',
                    '{"demo":{},"demo":{}}',
                    '{"demo":{"host":"ru","host":"ru"}}',
                    '{"demo":{"aliases":[],"aliases":[]}}',
                    '{"demo":{}} trailing', '[' * 2000 + ']' * 2000,
                    ' ' * 65537, None, {}, 123):
            with self.subTest(raw_type=type(raw).__name__):
                with self.assertRaises(ValueError):
                    stores.resolve('demo', {'OZON_CLI_STORES': raw})

    def test_bad_fields_and_identity(self):
        entries = [[], None, {'extra': 'x'}, {'aliases': 'a'},
                   {'aliases': [None]}, {'aliases': ['']},
                   {'account': 'accountname'}, {'shop_id': '123'},
                   {'account': None, 'shop_id': None}]
        entries += [{'host': host} for host in (None, '', 'RU', 'https://ru',
                                                'com', True, ['ru'])]
        entries += [{'account': account, 'shop_id': '123'}
                    for account in ('', 'a/b', 'a' * 65, 1, True)]
        entries += [{'account': 'accountname', 'shop_id': shop_id}
                    for shop_id in (123, True, None, '', '0', '-1', '+1',
                                    '01', '1.0', '1e3', ' 1', '1\n',
                                    str(2**63), '1' * 100)]
        for entry in entries:
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError):
                    self.resolve_config({'demo': entry})
        for value in ('1', str(2**63 - 1)):
            self.assertEqual(self.resolve_config({
                'demo': {'account': 'accountname', 'shop_id': value}
            })['shop_id'], value)

    def test_collisions_and_contradictions(self):
        configs = [
            {'demo': {'aliases': ['a', 'a']}},
            {'demo': {'aliases': ['demo']}},
            {'demo': {'aliases': ['other']}, 'other': {}},
            {'other': {}, 'demo': {'aliases': ['other']}},
            {'demo': {'aliases': ['a']}, 'other': {'aliases': ['a']}},
            {'demo': {'account': 'acct', 'shop_id': '1'},
             'other': {'account': 'acct', 'shop_id': '2'}},
            {'demo': {'account': 'acct', 'shop_id': '1'},
             'other': {'account': 'different', 'shop_id': '1'}},
            {'demo': {'account': 'acct', 'shop_id': '1'},
             'other': {'account': 'acct', 'shop_id': '1'}},
            {'bad/name': {}},
        ]
        for config in configs:
            with self.subTest(config=config):
                with self.assertRaises(ValueError):
                    self.resolve_config(config, 'unmapped')

    def test_configuration_limits(self):
        maximum = {'s' + str(i): {} for i in range(64)}
        self.assertEqual(self.resolve_config(maximum)['store'], 'demo')
        maximum['overflow'] = {}
        with self.assertRaises(ValueError):
            self.resolve_config(maximum)
        aliases = ['a' + str(i) for i in range(256)]
        self.assertEqual(self.resolve_config({'demo': {'aliases': aliases}}, 'a255')['store'],
                         'demo')
        with self.assertRaises(ValueError):
            self.resolve_config({'demo': {'aliases': aliases},
                                 'other': {'aliases': ['overflow']}})

    def test_normalize_only_store_and_preserve_binding(self):
        before = copy.deepcopy(self.env)
        for argv, expected in [
            (['cmd', '--store', 'a', '--limit', '3'],
             ['cmd', '--store', 'demo', '--limit', '3']),
            (['--store=a'], ['--store=demo']),
            (['--store=unknown'], ['--store=unknown']),
            (['--account', 'a', '--store=a', '--shop_id=123'],
             ['--account', 'a', '--store=demo', '--shop_id=123']),
            (['--store=a', '--', '--store=a'],
             ['--store=demo', '--', '--store=a']),
        ]:
            original = list(argv)
            with self.subTest(argv=argv):
                result = stores.normalize(argv, self.env)
                self.assertEqual(result, expected)
                self.assertEqual(argv, original)
                self.assertIsNot(result, argv)
                self.assertEqual(self.env, before)

    def test_no_store_is_copy_without_reading_environment(self):
        class Unreadable(dict):
            def get(self, *args):
                raise AssertionError('environment read')

        for argv in ([], ['cmd', '--storehouse=a'], ['--', '--store=a']):
            result = stores.normalize(argv, Unreadable())
            self.assertEqual(result, argv)
            self.assertIsNot(result, argv)

    def test_invalid_or_duplicate_store_options(self):
        for argv in (['--store'], ['--store='], ['--store', '--limit'],
                     ['--store', '--'], ['--store', ''],
                     ['--store=a', '--store=a'],
                     ['--store', 'a', '--store=demo'],
                     ['--store=demo', '--store', 'a']):
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError):
                    stores.normalize(argv, self.env)

    def test_no_files_or_credential_reads(self):
        class PublicEnvironment(dict):
            def get(self, key, default=None):
                if key != 'OZON_CLI_STORES':
                    raise AssertionError('unrelated environment read')
                return super().get(key, default)

            def __getitem__(self, key):
                if key != 'OZON_CLI_STORES':
                    raise AssertionError('unrelated environment read')
                return super().__getitem__(key)

        with patch('builtins.open', side_effect=AssertionError('file read')):
            env = PublicEnvironment(self.env)
            self.assertEqual(stores.resolve('a', env)['store'], 'demo')
            self.assertEqual(stores.normalize(['--store=a'], env), ['--store=demo'])

    def test_errors_do_not_echo_configuration(self):
        marker = 'DO_NOT_ECHO_THIS_VALUE'
        env = {'OZON_CLI_STORES': '{"demo":{"unexpected":"' + marker + '"}}'}
        with self.assertRaises(ValueError) as caught:
            stores.resolve('demo', env)
        self.assertNotIn(marker, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)


if __name__ == '__main__':
    unittest.main()
