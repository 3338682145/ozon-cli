"""Synthetic fixed doctor routing tests; no actual adapter/network execution."""
import io
import json
import types
import unittest
from unittest.mock import Mock, patch

from core.cli import load_registry, main
from core.live_reads import collect, guard
from core.seller_doctor_reads import collect as probe


class SellerDoctorTests(unittest.TestCase):
    def setUp(self):
        self.options = {'api': 'seller', 'store': 'demo', 'live': 'seller'}
        self.row = {**self.options, 'row_id': '1'}
        self.read = Mock(return_value={'available': True})
        self.gateway = types.SimpleNamespace(seller_read=self.read)

    def test_exact_route_single_call_and_no_sensitive_output(self):
        with patch('core.seller_doctor_reads.import_module', return_value=self.gateway) as imports:
            data, meta = collect('api doctor', self.options, self.row)
        imports.assert_called_once_with('readonly_mcp')
        self.read.assert_called_once_with('demo', 'SellerAPI_SellerInfo', {})
        self.assertEqual(data, {'seller_probe': {'available': True, 'scope': 'seller_info_only'}})
        self.assertEqual(meta['status'], 'ok')
        self.assertNotIn('SECRET', json.dumps((data, meta)))
        self.assertNotIn('PRIVATE', json.dumps((data, meta)))
        self.assertNotIn('TOKEN', json.dumps((data, meta)))

    def test_only_exact_available_true_is_accepted(self):
        for response in ({'company': None}, {'result': {'subscription': None}},
                         {'seller_id': None}, {'available': False},
                         {'available': 1}, {'available': 'true'},
                         {'result': {'available': True}},
                         {'available': True, 'company': 'SECRET'}):
            with self.subTest(response=response):
                self.read.reset_mock()
                self.read.return_value = response
                with patch('core.seller_doctor_reads.import_module', return_value=self.gateway):
                    data, meta = probe('api doctor', self.options, self.row)
                self.assertEqual(data, {})
                self.assertEqual(meta['status'], 'blocked')
                self.read.assert_called_once_with('demo', 'SellerAPI_SellerInfo', {})
                self.assertNotIn('SECRET', json.dumps((data, meta)))

    def test_failure_blocks_without_retry_or_exception_text(self):
        for response in ({}, {'unknown': 'SECRET'}, None, [], {'result': {}}):
            self.read.reset_mock()
            self.read.return_value = response
            with patch('core.seller_doctor_reads.import_module', return_value=self.gateway):
                data, meta = probe('api doctor', self.options, self.row)
            self.assertEqual(data, {})
            self.assertEqual(meta['status'], 'blocked')
            self.assertEqual(self.read.call_count, 1)
        self.read.reset_mock()
        self.read.side_effect = RuntimeError('SECRET TOKEN buyer@example.invalid')
        with patch('core.seller_doctor_reads.import_module', return_value=self.gateway):
            data, meta = probe('api doctor', self.options, self.row)
        self.assertEqual(self.read.call_count, 1)
        self.assertEqual(meta['status'], 'blocked')
        self.assertNotIn('SECRET', json.dumps(meta))

    def test_disallowed_options_block_before_gateway_import(self):
        for key in ('method', 'path', 'mcp_root', 'params', 'params_file', 'query_params',
                    'from', 'to', 'as_of', 'input', 'fixture', 'out', 'state_dir',
                    'source', 'apply', 'simulate', 'confirm_stdin', 'limit', 'cursor'):
            with self.subTest(key=key):
                options = {**self.options, key: 'forbidden'}
                row = {**options, 'row_id': '1'}
                with patch('core.seller_doctor_reads.import_module') as imports:
                    self.assertIsNotNone(guard('api doctor', 'R', options, [row], {}))
                    data, meta = probe('api doctor', options, row)
                imports.assert_not_called()
                self.assertEqual(meta['status'], 'blocked')

    def test_scope_mode_store_and_row_overrides(self):
        cases = [({'api': 'performance'}, self.row, 'R', {}),
                 ({'live': 'performance'}, self.row, 'R', {}),
                 ({'store': ['demo']}, self.row, 'R', {}),
                 ({}, {**self.row, 'store': 'other'}, 'R', {}),
                 ({}, self.row, 'W', {}), ({}, self.row, 'P', {}),
                 ({}, self.row, 'R', {'seller_probe': {'available': True}})]
        for delta, row, mode, data in cases:
            with self.subTest(delta=delta, mode=mode, data=data):
                self.assertIsNotNone(guard('api doctor', mode, {**self.options, **delta}, [row], data))
        self.assertIsNotNone(guard('api doctor', 'R', self.options, [], {}))
        self.assertIsNotNone(guard('api doctor', 'R', self.options, [self.row, self.row], {}))
        options = {k: v for k, v in self.options.items() if k != 'api'}
        self.assertIsNotNone(guard('api doctor', 'R', options, [options], {}))

    def test_cli_rejects_paths_before_reading_files(self):
        handler = Mock()
        registry = {'api doctor': {'id': 'A03', 'mode': 'R', 'help': '合成',
                                   'options': ['api', 'method', 'mcp-root'], 'handle': handler}}
        for key in ('input', 'fixture', 'out', 'mcp-root'):
            out = io.StringIO()
            with self.subTest(key=key), patch('core.cli.load_fixture') as fixture, \
                    patch('core.cli.read_rows') as rows, \
                    patch('core.seller_doctor_reads.import_module') as imports:
                code = main(['api', 'doctor', '--api', 'seller', '--store', 'demo',
                             '--live', 'seller', '--' + key, '/not/opened'],
                            registry=registry, stdout=out, stderr=io.StringIO())
                self.assertEqual(code, 2)
                fixture.assert_not_called()
                rows.assert_not_called()
                imports.assert_not_called()
        handler.assert_not_called()

    def test_real_cli_seam_passes_only_sanitized_data_to_domain(self):
        handler = Mock(side_effect=lambda command, options, row, data:
                       {'status': 'ok', 'probe': data['seller_probe']})
        registry = {'api doctor': {'id': 'A03', 'mode': 'R', 'help': '合成',
                                   'options': ['api', 'method'], 'handle': handler}}
        out, err = io.StringIO(), io.StringIO()
        with patch('core.seller_doctor_reads.import_module', return_value=self.gateway):
            code = main(['api', 'doctor', '--api', 'seller', '--store', 'demo', '--live', 'seller'],
                        registry=registry, stdout=out, stderr=err)
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), '')
        result = json.loads(out.getvalue())
        self.assertEqual(result['items'][0]['probe']['scope'], 'seller_info_only')
        self.assertEqual(handler.call_args.args[3],
                         {'seller_probe': {'available': True, 'scope': 'seller_info_only'}})
        self.read.assert_called_once_with('demo', 'SellerAPI_SellerInfo', {})
        self.assertNotIn('SECRET', out.getvalue())

    def test_cli_failure_never_reaches_domain_or_echoes_raw_response(self):
        for response in ({'available': False}, {'available': 1},
                         {'company': {'name': 'SECRET'}, 'api_key': 'TOKEN'},
                         {'available': True, 'seller_id': 'PRIVATE'}):
            with self.subTest(response=response):
                self.read.reset_mock()
                self.read.return_value = response
                handler = Mock()
                registry = {'api doctor': {'id': 'A03', 'mode': 'R', 'help': '合成',
                                           'options': ['api'], 'handle': handler}}
                out = io.StringIO()
                with patch('core.seller_doctor_reads.import_module', return_value=self.gateway):
                    code = main(['api', 'doctor', '--api', 'seller', '--store', 'demo',
                                 '--live', 'seller'], registry=registry,
                                stdout=out, stderr=io.StringIO())
                self.assertEqual(code, 3)
                handler.assert_not_called()
                self.read.assert_called_once_with('demo', 'SellerAPI_SellerInfo', {})
                result = json.loads(out.getvalue())
                self.assertEqual(result['items'][0]['status'], 'blocked')
                for secret in ('SECRET', 'TOKEN', 'PRIVATE'):
                    self.assertNotIn(secret, out.getvalue())

    def test_real_api_registry_and_domain_with_synthetic_gateway(self):
        # Load actual domain routing; mock only this module's gateway seam.
        registry, gaps = load_registry(('api',))
        self.assertEqual(gaps, {})
        out, err = io.StringIO(), io.StringIO()
        with patch('core.seller_doctor_reads.import_module', return_value=self.gateway):
            code = main(['api', 'doctor', '--api', 'seller', '--store', 'demo',
                         '--live', 'seller'], registry=registry, stdout=out, stderr=err)
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), '')
        result = json.loads(out.getvalue())
        self.assertEqual(result['items'][0]['scope'], 'seller_info_only')
        self.assertEqual(result['items'][0]['row_id'], '1')
        self.assertEqual(result['items'][0]['network_requests'], 1)
        self.read.assert_called_once_with('demo', 'SellerAPI_SellerInfo', {})


if __name__ == '__main__':
    unittest.main()
