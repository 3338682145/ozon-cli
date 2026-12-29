"""Synthetic tests only; no subprocess, credentials or network required."""
import asyncio
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

import gateway
from gateway import Gateway


ENV = {
    'OZON_CLI_STORE': 'shop',
    'OZON_CLIENT_ID': 'synthetic-client',
    'OZON_API_KEY': 'synthetic-key',
    'OZON_PERFORMANCE_CLIENT_ID': 'synthetic-ads',
    'OZON_PERFORMANCE_CLIENT_SECRET': 'synthetic-secret',
}
PRODUCT = 'ProductAPI_GetProductInfoList'
ADS = 'GetCampaignDailyStats'
DATES = {'dateFrom': '2025-01-01', 'dateTo': '2025-01-02', 'campaignIds': ['123']}


LIST = 'ProductAPI_GetProductList'
# MCP fixtures are independent of the authorization source.
DESCRIPTIONS = {
    PRODUCT: ('seller', 'POST', '/v3/product/info/list', ('sku', 'offer_id', 'product_id')),
    LIST: ('seller', 'POST', '/v3/product/list', ('filter', 'limit', 'last_id')),
    'SupplyOrderList': ('seller', 'POST', '/v3/supply-order/list', ('filter', 'sort_by', 'limit', 'last_id')),
    ADS: ('performance', 'GET', '/api/client/statistics/daily', ()),
}


def description(op):
    api, method, path, fields = DESCRIPTIONS[op]
    parameters = []
    if op == ADS:
        parameters = [
            {'name': 'dateFrom', 'in': 'query', 'required': True, 'schema': {'type': 'string'}},
            {'name': 'dateTo', 'in': 'query', 'required': True, 'schema': {'type': 'string'}},
            {'name': 'campaignIds', 'in': 'query', 'schema': {'type': 'array', 'items': {}}},
        ]
    return {'operation_id': op, 'api': api, 'method': method, 'path': path, 'safety': 'read',
            'parameters': parameters,
            'request_schema': {'type': 'object', 'properties': {key: {} for key in fields}}}


@contextmanager
def permission_file(table):
    """Use a real, isolated sibling file; never write project permissions."""
    with TemporaryDirectory(prefix='ozon-permission-test-') as directory:
        path = Path(directory) / 'permissions.json'
        path.write_bytes(table if isinstance(table, bytes) else json.dumps(table).encode('utf-8'))
        with patch.object(gateway, '__file__', str(Path(directory) / 'gateway.py')):
            yield path


class GatewayTests(unittest.TestCase):
    def setUp(self):
        # Legacy synthetic MCP descriptions intentionally predate pinned contracts.
        require = patch('contracts.require')
        require.start()
        self.addCleanup(require.stop)
        self.permissions = {op: list(entry[:3]) for op, entry in DESCRIPTIONS.items()}
        self.permission_context = permission_file(self.permissions)
        self.permission_context.__enter__()
        self.addCleanup(self.permission_context.__exit__, None, None, None)
        self.env = patch.dict('os.environ', ENV, clear=True)
        self.env.start()
        self.g = Gateway('shop')
        self.tool = Mock()
        self.g._session.tool = self.tool

    def tearDown(self):
        self.g.close()
        self.env.stop()

    def success(self, op=PRODUCT, response=None):
        self.tool.side_effect = [description(op), {'ok': True, 'response': response or {'items': []}}]

    def test_00_permission_add_and_revoke_without_source_change(self):
        table = dict(self.permissions)
        entry = ['seller', 'POST', '/v3/product/list']
        self.assertEqual(table.pop(LIST), entry)
        self.assertEqual(len(table), len(self.permissions) - 1)
        source_path = Path(__file__).absolute().with_name('gateway.py')
        source = source_path.read_bytes()
        with permission_file(table) as permissions:
            self.assertFalse(gateway.approved(LIST))
            with self.assertRaises(ValueError):
                self.g.call(LIST, {})
            self.tool.assert_not_called()
            table[LIST] = entry
            permissions.write_text(json.dumps(table), encoding='utf-8')
            self.assertTrue(gateway.approved(LIST))
            self.success(LIST, {'items': ['synthetic']})
            self.assertEqual(self.g.call(LIST, {'limit': 1}), {'items': ['synthetic']})
            self.assertEqual(self.tool.call_count, 2)
            self.assertEqual(self.tool.call_args.args,
                             ('ozon_call_method', {'operation_id': LIST, 'params': {'limit': 1}}))
            del table[LIST]
            permissions.write_text(json.dumps(table), encoding='utf-8')
            self.tool.reset_mock()
            self.assertFalse(gateway.approved(LIST))
            with self.assertRaises(ValueError):
                self.g.call(LIST, {})
            self.tool.assert_not_called()
            self.assertEqual(source_path.read_bytes(), source)

    def test_discovery_without_store(self):
        with Gateway(None) as g:
            g._session.tool = Mock(return_value={'methods': []})
            self.assertEqual(g.search('stock query'), {'methods': []})
            g._session.tool.assert_called_once_with('ozon_search_methods', {'query': 'stock query'})
            g.describe(PRODUCT)
            self.assertEqual(g._session.tool.call_args.args, ('ozon_describe_method', {'operation_id': PRODUCT}))

    def test_post_returns_only_response(self):
        self.success(response={'result': {'items': [1]}})
        result = self.g.call(PRODUCT, {'sku': ['123']})
        self.assertEqual(result, {'result': {'items': [1]}})
        self.assertEqual(self.tool.call_args_list[1].args, (
            'ozon_call_method', {'operation_id': PRODUCT, 'params': {'sku': ['123']}}))

    def test_describe_checked_every_time(self):
        self.tool.side_effect = [description(PRODUCT), {'ok': True, 'response': {}},
                                 description(PRODUCT), {'ok': True, 'response': {}}]
        self.g.call(PRODUCT, {})
        self.g.call(PRODUCT, {})
        self.assertEqual(self.tool.call_count, 4)

    def test_metadata_mismatches_never_execute(self):
        for key, value in {'operation_id': 'other', 'api': 'performance', 'method': 'GET',
                           'path': '/v1/{id}', 'safety': 'write'}.items():
            with self.subTest(key=key):
                info = description(PRODUCT)
                info[key] = value
                self.tool.reset_mock()
                self.tool.side_effect = None
                self.tool.return_value = info
                with self.assertRaises(ValueError):
                    self.g.call(PRODUCT, {})
                self.tool.assert_called_once_with('ozon_describe_method', {'operation_id': PRODUCT})

    def test_unknown_write_and_invalid_params_zero_requests(self):
        for op, params in [('DeleteProduct', {}), ('x/{id}', {}),
                           (PRODUCT, []), (PRODUCT, {'sku': [float('nan')]}),
                           ('SupplyOrderList', {'limit': True}), ('SupplyOrderList', {'limit': 1001}),
                           (ADS, {'dateFrom': '2025-02-30', 'dateTo': '2025-03-01'}),
                           (ADS, {'dateFrom': '2025-02-02', 'dateTo': '2025-02-01'}),
                           (ADS, dict(DATES, campaignIds=[False]))]:
            with self.subTest(op=op, params=params):
                with self.assertRaises(ValueError):
                    self.g.call(op, params)
        self.tool.assert_not_called()

    def test_store_binding_zero_requests(self):
        for store in (None, 'other'):
            with Gateway(store) as g:
                g._session.tool = Mock()
                with self.assertRaises(ValueError):
                    g.call(PRODUCT, {})
                g._session.tool.assert_not_called()

    def test_missing_credentials_zero_requests(self):
        self.g._env.pop('OZON_API_KEY')
        with self.assertRaises(ValueError):
            self.g.call(PRODUCT, {})
        self.tool.assert_not_called()

    def test_only_authorized_get_and_fixed_routes(self):
        table = dict(self.permissions)
        for entry in (['seller', 'GET', '/v3/product/info/list'],
                      ['seller', 'POST', '/v3/product/{id}'],
                      ['seller', 'POST', '/v3/product/:id'],
                      ['seller', 'POST', '/v3/product/list?write=1'],
                      ['seller', 'DELETE', '/v3/product/list'],
                      ['other', 'POST', '/v3/product/list']):
            with self.subTest(entry=entry):
                table[PRODUCT] = entry
                with permission_file(table):
                    self.assertFalse(gateway.approved(PRODUCT))
                    with self.assertRaises(ValueError):
                        self.g.call(PRODUCT, {})
                self.tool.assert_not_called()

    def test_mixed_permissions_isolate_unsupported_transports(self):
        unsupported = {
            'UnsupportedGet': ['seller', 'GET', '/v1/example'],
            'VariableRoute': ['seller', 'POST', '/v1/example/{id}'],
            'ColonRoute': ['seller', 'POST', '/v1/example/:id'],
            'UnsupportedDelete': ['seller', 'DELETE', '/v1/example'],
            'UnsupportedPut': ['seller', 'PUT', '/v1/example'],
            'UnsupportedApi': ['other', 'POST', '/v1/example'],
            'UnsupportedPerformanceGet': ['performance', 'GET', '/api/client/other'],
        }
        with permission_file(dict(self.permissions, **unsupported)):
            for op in unsupported:
                with self.subTest(op=op):
                    self.assertFalse(gateway.approved(op))
                    with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                        self.g.call(op, {})
            self.tool.assert_not_called()
            with patch.object(self.g, '_performance', new_callable=AsyncMock,
                              return_value={'rows': []}) as request:
                for op in (PRODUCT, LIST, 'SupplyOrderList'):
                    with self.subTest(op=op):
                        self.assertTrue(gateway.approved(op))
                        self.tool.reset_mock()
                        self.success(op)
                        self.assertEqual(self.g.call(op, {}), {'items': []})
                        self.assertEqual(self.tool.call_count, 2)
                        self.assertEqual(self.tool.call_args.args,
                                         ('ozon_call_method', {'operation_id': op, 'params': {}}))
                request.assert_not_awaited()
                self.tool.reset_mock()
                self.tool.side_effect = None
                self.tool.return_value = description(ADS)
                self.assertTrue(gateway.approved(ADS))
                self.assertEqual(self.g.call(ADS, DATES), {'rows': []})
                request.assert_awaited_once_with('/api/client/statistics/daily', DATES)
                self.tool.assert_called_once_with('ozon_describe_method', {'operation_id': ADS})

    def test_mixed_permissions_global_corruption_still_rejected(self):
        valid = json.dumps(self.permissions).encode('utf-8')
        for extra in (b'"Broken": ["seller"]',
                      b'"Broken": ["seller", "POST", 1]',
                      b'"Duplicate": ["seller", "POST", "/x"], '
                      b'"Duplicate": ["seller", "POST", "/y"]'):
            with self.subTest(extra=extra), permission_file(valid[:-1] + b',' + extra + b'}'):
                self.assertFalse(gateway.approved(PRODUCT))
                self.assertFalse(gateway.approved(ADS))
                with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                    self.g.call(PRODUCT, {})
                self.tool.assert_not_called()

    def test_schema_top_level_fields_and_required(self):
        for params in ({'url': 'x'}, {}, {'sku': ['123'], 'extra': 1}):
            info = description(PRODUCT)
            info['request_schema']['required'] = ['sku']
            self.tool.reset_mock()
            self.tool.side_effect = None
            self.tool.return_value = info
            with self.assertRaises(ValueError):
                self.g.call(PRODUCT, params)
            self.tool.assert_called_once_with('ozon_describe_method', {'operation_id': PRODUCT})
        info = description(PRODUCT)
        info['request_schema']['required'] = ['sku']
        self.tool.side_effect = [info, {'ok': True, 'response': {}}]
        self.assertEqual(self.g.call(PRODUCT, {'sku': ['123']}), {})

    def test_missing_schema_only_allows_empty_object(self):
        for schema in ('absent', None, {}):
            info = description(PRODUCT)
            if schema == 'absent':
                info.pop('request_schema')
            else:
                info['request_schema'] = schema
            self.tool.reset_mock()
            self.tool.side_effect = [info, {'ok': True, 'response': {}}]
            self.assertEqual(self.g.call(PRODUCT, {}), {})
            self.tool.reset_mock()
            self.tool.side_effect = None
            self.tool.return_value = info
            with self.assertRaises(ValueError):
                self.g.call(PRODUCT, {'sku': ['123']})
            self.tool.assert_called_once_with('ozon_describe_method', {'operation_id': PRODUCT})

    def test_malformed_schema_fails_closed(self):
        for schema in ([], {'properties': []}, {'required': 'sku'},
                       {'required': [1]}, {'required': ['missing']}):
            info = description(PRODUCT)
            info['request_schema'] = schema
            self.tool.reset_mock()
            self.tool.side_effect = None
            self.tool.return_value = info
            with self.assertRaises(ValueError):
                self.g.call(PRODUCT, {})
            self.assertEqual(self.tool.call_count, 1)

    def test_missing_or_symlink_permission_file_fails_closed(self):
        # No extra files or actual external paths are created/accessed.
        for error in (FileNotFoundError('synthetic'), OSError('synthetic symlink rejection')):
            with patch.object(gateway.os, 'open', side_effect=error):
                self.assertFalse(gateway.approved(PRODUCT))
                with self.assertRaises(ValueError):
                    self.g.call(PRODUCT, {})
            self.tool.assert_not_called()

    def test_permission_failure_is_safe_and_ignores_path_injection(self):
        self.assertFalse(gateway.approved('../permissions.json'))
        self.assertFalse(gateway.approved([]))
        with patch.dict('os.environ', {'OZON_PERMISSIONS_FILE': '/not/allowed'}):
            self.assertTrue(gateway.approved(PRODUCT))
        for raw in (b'{}', b'[]', b'{bad', b'{"X": ["seller"]}',
                    b'{"X": ["seller", "POST", "/x"], "X": ["seller", "POST", "/y"]}'):
            with permission_file(raw):
                self.assertFalse(gateway.approved(PRODUCT))
                with self.assertRaises(ValueError) as caught:
                    self.g.call(PRODUCT, {})
                self.assertEqual(str(caught.exception), 'Gateway call failed')
                self.tool.assert_not_called()

    def test_get_bypasses_broken_mcp_execution(self):
        self.tool.return_value = description(ADS)
        with patch.object(self.g, '_performance', new_callable=AsyncMock, return_value={'rows': []}) as request:
            self.assertEqual(self.g.call(ADS, DATES), {'rows': []})
            request.assert_awaited_once_with('/api/client/statistics/daily', DATES)
        self.tool.assert_called_once_with('ozon_describe_method', {'operation_id': ADS})

    def test_performance_library_query_and_no_retry(self):
        client = Mock()
        client.request = AsyncMock(return_value={'rows': [1]})
        context = Mock()
        context.__aenter__ = AsyncMock(return_value=client)
        context.__aexit__ = AsyncMock(return_value=False)
        factory = Mock(return_value=context)
        token = Mock(return_value=object())
        registry = Mock(return_value=object())
        modules = {
            'ozon_mcp.transport.performance': types.SimpleNamespace(PerformanceClient=factory),
            'ozon_mcp.transport.oauth': types.SimpleNamespace(PerformanceTokenManager=token),
            'ozon_mcp.transport.ratelimit': types.SimpleNamespace(RateLimitRegistry=registry),
        }
        with patch.object(gateway.importlib, 'import_module', side_effect=modules.__getitem__):
            result = asyncio.run(self.g._performance('/api/client/statistics/daily', DATES))
        self.assertEqual(result, {'rows': [1]})
        token.assert_called_once_with('synthetic-ads', 'synthetic-secret')
        factory.assert_called_once_with(token.return_value, rate_limits=registry.return_value)
        client.request.assert_awaited_once_with('GET', '/api/client/statistics/daily/json', json_body=None, params=DATES, with_retry=False)
        context.__aexit__.assert_awaited_once()

    def test_performance_logs_discarded_and_streams_restored(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                def noisy():
                    # Simulate structlog's stdout prefix and secret-bearing stderr.
                    print('2025-01-01 [info] synthetic-secret')
                    print('synthetic-key', file=sys.stderr)

                async def request(*args, **kwargs):
                    noisy()
                    if fail:
                        raise RuntimeError('synthetic-secret upstream')
                    return {'rows': [1]}

                async def enter():
                    noisy()
                    return types.SimpleNamespace(request=request)

                async def exit_(*args):
                    noisy()
                    return False

                context = Mock()
                context.__aenter__ = AsyncMock(side_effect=enter)
                context.__aexit__ = AsyncMock(side_effect=exit_)

                def construct(*args, **kwargs):
                    noisy()
                    return context

                modules = {
                    'ozon_mcp.transport.performance': types.SimpleNamespace(PerformanceClient=construct),
                    'ozon_mcp.transport.oauth': types.SimpleNamespace(PerformanceTokenManager=construct),
                    'ozon_mcp.transport.ratelimit': types.SimpleNamespace(RateLimitRegistry=construct),
                }

                def load(name):
                    noisy()
                    return modules[name]

                self.tool.return_value = description(ADS)
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    with patch.object(gateway.importlib, 'import_module', side_effect=load):
                        if fail:
                            with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                                self.g.call(ADS, DATES)
                        else:
                            self.assertEqual(self.g.call(ADS, DATES), {'rows': [1]})
                    self.assertIs(sys.stdout, stdout)
                    self.assertIs(sys.stderr, stderr)
                    self.assertEqual(stdout.getvalue(), '')
                    self.assertEqual(stderr.getvalue(), '')
                    print('cli restored')
                    print('stderr restored', file=sys.stderr)
                self.assertEqual(stdout.getvalue(), 'cli restored\n')
                self.assertEqual(stderr.getvalue(), 'stderr restored\n')
                context.__aexit__.assert_awaited_once()

    def test_ok_must_be_boolean_true_and_response_dict(self):
        for result in ({'ok': 1, 'response': {}}, {'ok': False, 'response': {}},
                       {'response': {}}, {'ok': True, 'response': []}, {'ok': True}):
            self.tool.side_effect = [description(PRODUCT), result]
            with self.assertRaises(ValueError):
                self.g.call(PRODUCT, {})

    def test_error_does_not_expose_inputs_or_platform_text(self):
        self.tool.side_effect = RuntimeError('synthetic-key secret upstream text')
        with self.assertRaises(ValueError) as caught:
            self.g.call(PRODUCT, {'sku': ['private-id']})
        self.assertEqual(str(caught.exception), 'Gateway call failed')
        self.assertTrue(caught.exception.__suppress_context__)

    def test_minimal_environment_and_closed_gateway(self):
        self.assertEqual(set(self.g._session.env), set(ENV))
        self.g.close()
        with self.assertRaises(ValueError):
            self.g.search('products')
        self.tool.assert_not_called()
        self.assertEqual(self.g._env, {})

    def test_limits(self):
        for query in ('', 'x' * 513, 'line\nbreak', None):
            with self.assertRaises(ValueError):
                self.g.search(query)
        with self.assertRaises(ValueError):
            self.g.call(PRODUCT, {'sku': ['x'] * 1001})
        self.tool.assert_not_called()


class ContractGatewayTests(unittest.TestCase):
    """Real contracts.require, isolated synthetic baseline and fake transport only."""

    def setUp(self):
        import contracts
        self.contracts = contracts
        temporary = TemporaryDirectory(prefix='ozon-gateway-contract-')
        self.addCleanup(temporary.cleanup)
        env = patch.dict('os.environ', ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.directory = Path(temporary.name)
        sibling = patch.object(contracts, '__file__', str(self.directory / 'contracts.py'))
        sibling.start()
        self.addCleanup(sibling.stop)
        self.descriptions = {}
        rows = [
            ('ListCampaigns', 'performance', 'GET', '/api/client/campaign', 'read'),
            ('ListCampaignObjects', 'performance', 'GET', '/api/client/campaign/{campaignId}/objects', 'read'),
            ('GetProductsV2', 'performance', 'GET', '/api/client/campaign/{campaignId}/v2/products', 'read'),
            ('Promos', 'seller', 'GET', '/v1/actions', 'read'),
            ('ActivateCampaign', 'performance', 'POST', '/api/client/campaign/{campaignId}/activate', 'write'),
            ('ProductAPI_ProductArchive', 'seller', 'POST', '/v1/product/archive', 'destructive'),
            ('ActionsCandidates', 'seller', 'POST', '/v2/actions/candidates', 'write'),
            ('ActionsProducts', 'seller', 'POST', '/v2/actions/products', 'write'),
            ('ActionsProductsUpdate', 'seller', 'POST', '/v1/actions/products/update', 'write'),
        ]
        for op, api, method, path, safety in rows:
            properties = {}
            if op == 'ProductAPI_ProductArchive':
                properties = {'product_id': {'type': 'array', 'items': {'type': 'integer'}}}
            if op in ('ActionsCandidates', 'ActionsProducts'):
                properties = {'action_id': {'type': 'integer'}}
            if op == 'ActionsProductsUpdate':
                properties = {'action_id': {'type': 'integer'},
                              'products': {'type': 'array', 'items': {'type': 'object',
                                  'properties': {'product_id': {'type': 'integer'},
                                                 'action_price': {'type': 'number'}}}}}
            parameters = []
            if '{campaignId}' in path:
                parameters.append({'name': 'campaignId', 'in': 'path', 'required': True,
                                   'schema': {'type': 'integer'}})
            if op == 'ListCampaigns':
                parameters.append({'name': 'state', 'in': 'query', 'required': False,
                                   'schema': {'type': 'string'}})
            self.descriptions[op] = {
                'operation_id': op, 'api': api, 'method': method, 'path': path, 'safety': safety,
                'request_schema': {'type': 'object', 'properties': properties},
                'parameters': parameters, 'response_schemas': {'200': {'type': 'object'}},
            }
        (self.directory / 'contracts.json').write_text(json.dumps(
            {'version': 1, 'methods': self.descriptions}), encoding='utf-8')
        self.g = Gateway('shop')
        self.addCleanup(self.g.close)
        self.g._session.tool = Mock(side_effect=lambda name, args: json.loads(json.dumps(
            self.descriptions[args['operation_id']])))
        self.request = AsyncMock(return_value={'items': [1]})
        transport = patch.object(self.g, '_request', self.request)
        transport.start()
        self.addCleanup(transport.stop)

    def test_actual_mcp_optional_string_path_is_template_required(self):
        # Match local MCP metadata without mocking contracts.require.
        for op in ('GetProductsV2', 'ActivateCampaign'):
            self.descriptions[op]['parameters'] = [
                {'name': 'campaignId', 'in': 'path', 'required': False,
                 'schema': {'type': 'string'}}]
        (self.directory / 'contracts.json').write_text(json.dumps(
            {'version': 1, 'methods': self.descriptions}), encoding='utf-8')
        with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': '1'}):
            for op, invoke, verb, suffix in (
                ('GetProductsV2', self.g.call, 'GET', '/v2/products'),
                ('ActivateCampaign', self.g.submit, 'POST', '/activate'),
            ):
                with self.subTest(op=op):
                    self.request.reset_mock()
                    self.assertEqual(invoke(op, {'campaignId': '42'}), {'items': [1]})
                    self.request.assert_awaited_once_with(
                        'performance', verb, '/api/client/campaign/42' + suffix,
                        None if verb == 'GET' else {}, {})
                    self.request.reset_mock()
                    invoke(op, {'campaignId': str(2**63 - 1)})
                    self.assertEqual(self.request.await_count, 1)
                    self.request.reset_mock()
                    invalid = [None, True, False, 0, -1, 1.0, '', '0', '-1', '+1',
                               '01', '1/activate', '%31', '1?write=1', ' 1',
                               str(2**63), '9' * 20, float('nan'), float('inf')]
                    for value in invalid:
                        with self.subTest(value=value), self.assertRaisesRegex(
                                ValueError, '^Gateway call failed$'):
                            invoke(op, {'campaignId': value})
                    with self.assertRaises(ValueError):
                        invoke(op, {})
                    self.request.assert_not_awaited()

    def test_promo_join_finite_float_and_nonfinite_rejection(self):
        params = {'action_id': 9, 'products': [{'product_id': 7, 'action_price': 123.45}]}
        with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': '1'}):
            self.assertEqual(self.g.submit('ActionsProductsUpdate', params), {'items': [1]})
            self.request.assert_awaited_once_with(
                'seller', 'POST', '/v1/actions/products/update', params, {})
            self.request.reset_mock()
            self.g._session.tool.reset_mock()
            for price in (float('nan'), float('inf'), float('-inf')):
                params['products'][0]['action_price'] = price
                with self.subTest(price=price), self.assertRaisesRegex(
                        ValueError, '^Gateway call failed$'):
                    self.g.submit('ActionsProductsUpdate', params)
            self.request.assert_not_awaited()
            self.g._session.tool.assert_not_called()
        for number in (0.0, -0.5, 1e308):
            gateway._bounded({'nested': [number]})

    def test_excluded_promo_methods_never_submit_or_read_even_if_listed(self):
        params = {'action_id': 9, 'products': [{'product_id': 7, 'action_price': 123.45}]}
        excluded = {
            'PromosProductsActivate': '/v1/actions/products/activate',
            'ActionsProductsDeactivate': '/v2/actions/products/deactivate',
        }
        with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': '1'}):
            for op, route in excluded.items():
                with self.subTest(op=op):
                    self.assertNotIn(op, gateway._WRITES)
                    for invoke in (self.g.submit, self.g.members):
                        with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                            invoke(op, params)
                    for candidate, path in ((op, route), (op, '/v1/innocent/read'),
                                            ('ManualAlias', route)):
                        with permission_file({candidate: ['seller', 'POST', path]}):
                            self.assertFalse(gateway.approved(candidate))
                            with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                                self.g.call(candidate, params)
        self.g._session.tool.assert_not_called()
        self.request.assert_not_awaited()

    def test_unknown_aliases_and_dangerous_get_never_authorized(self):
        entries = {
            'UnknownGet': ['seller', 'GET', '/v1/actions'],
            'AliasActivate': ['performance', 'GET', '/api/client/campaign/1/activate'],
            'ActivateCampaign': ['performance', 'GET', '/api/client/campaign/{campaignId}/activate'],
            'Promos': ['seller', 'GET', '/v1/actions/products/activate'],
        }
        with permission_file(entries):
            for op in entries:
                with self.subTest(op=op):
                    self.assertFalse(gateway.approved(op))
                    with self.assertRaises(ValueError):
                        self.g.call(op, {})
        self.g._session.tool.assert_not_called()
        self.request.assert_not_awaited()

    def test_new_unwrapped_posts_add_revoke_and_require_real_contract(self):
        # More than the original eleven entries; no source inventory changes.
        entries = {f'ManualRead{i}': ['seller', 'POST', f'/v1/manual/read_{i}']
                   for i in range(1, 14)}
        op = 'ManualRead13'
        info = {'operation_id': op, 'api': 'seller', 'method': 'POST',
                'path': entries[op][2], 'safety': 'read', 'parameters': [],
                'request_schema': {'type': 'object', 'properties': {'limit': {'type': 'integer'}}},
                'response_schemas': {'200': {'type': 'object'}}}
        permissions = self.directory / 'permissions.json'
        permissions.write_text(json.dumps(entries), encoding='utf-8')
        with patch.object(gateway, '__file__', str(self.directory / 'gateway.py')):
            self.assertTrue(gateway.approved(op))
            self.g._session.tool.side_effect = [info, {'ok': True, 'response': {'items': [13]}}]
            self.assertEqual(self.g.call(op, {'limit': 1}), {'items': [13]})
            self.assertEqual(self.g._session.tool.call_count, 2)
            self.g._session.tool.assert_called_with(
                'ozon_call_method', {'operation_id': op, 'params': {'limit': 1}})
            del entries[op]
            permissions.write_text(json.dumps(entries), encoding='utf-8')
            self.g._session.tool.reset_mock()
            self.assertFalse(gateway.approved(op))
            with self.assertRaises(ValueError):
                self.g.call(op, {})
            self.g._session.tool.assert_not_called()
        self.request.assert_not_awaited()

    def test_unknown_post_description_mismatch_and_channels_rejected(self):
        op = 'UnknownPost'
        info = {'operation_id': op, 'api': 'seller', 'method': 'POST',
                'path': '/v1/example', 'safety': 'read', 'parameters': [],
                'request_schema': {'type': 'object', 'properties': {}},
                'response_schemas': {'200': {'type': 'object'}}}
        with permission_file({op: ['seller', 'POST', '/v1/example']}):
            self.assertTrue(gateway.approved(op))
            changes = [{'operation_id': 'Other'}, {'api': 'performance'},
                       {'method': 'GET'}, {'path': '/v1/other'}, {'safety': 'write'},
                       {'parameters': [{'name': 'url', 'in': 'header'}]},
                       {'parameters': [{'name': 'url', 'in': 'query'}]},
                       {'response_schemas': {}}]
            for change in changes:
                with self.subTest(change=change):
                    self.g._session.tool.reset_mock()
                    self.g._session.tool.side_effect = None
                    self.g._session.tool.return_value = dict(info, **change)
                    with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                        self.g.call(op, {})
                    self.g._session.tool.assert_called_once_with(
                        'ozon_describe_method', {'operation_id': op})
        self.request.assert_not_awaited()

    def test_all_write_member_identifiers_and_routes_cannot_be_aliased(self):
        for reserved in gateway._WRITES | gateway._MEMBERS:
            route = self.contracts.METHODS[reserved][2]
            for op, candidate in ((reserved, '/v1/innocent/read'),
                                  ('ManualAlias', route.replace('{campaignId}', '42'))):
                with self.subTest(reserved=reserved, op=op):
                    with permission_file({op: ['seller', 'POST', candidate]}):
                        self.assertFalse(gateway.approved(op))
                        with self.assertRaises(ValueError):
                            self.g.call(op, {})
        self.g._session.tool.assert_not_called()
        self.request.assert_not_awaited()

    def test_approval_retains_real_contracts_with_cli_module_stub(self):
        with patch.dict(sys.modules, {'contracts': types.SimpleNamespace(require=lambda *args: None)}):
            self.assertIs(gateway.contracts, self.contracts)
            self.assertTrue(gateway.approved('Promos'))
            self.assertTrue(gateway.approved('ProductAPI_GetProductList'))
            self.assertFalse(gateway.approved('UnknownGet'))
            self.assertFalse(gateway.approved('ActivateCampaign'))

    def test_get_query_path_and_raw_response(self):
        self.assertEqual(self.g.call('ListCampaigns', {'state': 'active'}), {'items': [1]})
        self.request.assert_awaited_once_with('performance', 'GET', '/api/client/campaign', None,
                                             {'state': 'active'})
        self.request.reset_mock()
        self.g.call('ListCampaignObjects', {'campaignId': 42})
        self.request.assert_awaited_once_with('performance', 'GET', '/api/client/campaign/42/objects', None, {})
        self.request.reset_mock()
        self.g.call('Promos', {})
        self.request.assert_awaited_once_with('seller', 'GET', '/v1/actions', None, {})

    def test_read_table_get_templates_and_reserved_routes(self):
        for op in ('ListCampaigns', 'ListCampaignObjects', 'GetProductsV2', 'Promos'):
            self.assertTrue(gateway.approved(op))
        for route in ('/api/client/campaign/1/activate', '/api/client/campaign/../campaign',
                      '/api/client/campaign?method=POST', '/api/client/campaign/{other}',
                      '//api/client/campaign', 'https://example.invalid/api/client/campaign'):
            with permission_file({'ListCampaigns': ['performance', 'GET', route]}):
                self.assertFalse(gateway.approved('ListCampaigns'))
                with self.assertRaises(ValueError):
                    self.g.call('ListCampaigns', {})
        for op, entry in {
            'ActionsProducts': ['seller', 'POST', '/v2/actions/products'],
            'ProductAPI_ProductArchive': ['seller', 'POST', '/v1/product/archive'],
            'AliasArchive': ['seller', 'POST', '/v1/product/archive'],
            'UnknownGet': ['seller', 'GET', '/v1/actions'],
        }.items():
            with permission_file({op: entry}):
                self.assertFalse(gateway.approved(op))
                with self.assertRaises(ValueError):
                    self.g.call(op, {})
        self.g._session.tool.assert_not_called()
        self.request.assert_not_awaited()

    def test_bad_get_parameters_never_send(self):
        for value in (0, -1, True, '1/activate', '../1', '%31', '01', 2**63, None, '1?write=1'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                self.g.call('ListCampaignObjects', {'campaignId': value})
        for op, params in [('ListCampaignObjects', {}), ('ListCampaigns', {'unknown': 'x'}),
                           ('ListCampaigns', {'state': 1}), ('Promos', {'method': 'DELETE'})]:
            with self.subTest(op=op), self.assertRaises(ValueError):
                self.g.call(op, params)
        self.request.assert_not_awaited()

    def test_contract_drift_blocks_all_three_entrypoints(self):
        for op, params, method in [
            ('ListCampaigns', {}, self.g.call),
            ('ActionsProducts', {'action_id': 1}, self.g.members),
            ('ActivateCampaign', {'campaignId': 1}, self.g.submit),
        ]:
            self.descriptions[op]['response_schemas']['200']['type'] = 'array'
            with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': '1'}):
                with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                    method(op, params)
        self.request.assert_not_awaited()

    def test_missing_baseline_fails_closed(self):
        (self.directory / 'contracts.json').write_text('{"version":1,"methods":{}}', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.g.call('Promos', {})
        self.request.assert_not_awaited()

    def test_generic_submit_members_strictly_isolated(self):
        for op in ('ActivateCampaign', 'ProductAPI_ProductArchive', 'ActionsProducts', 'ActionsCandidates'):
            self.assertFalse(gateway.approved(op))
            with self.assertRaises(ValueError):
                self.g.call(op, {})
        for op in ('Promos', 'ActivateCampaign', 'ProductAPI_ProductArchive'):
            with self.assertRaises(ValueError):
                self.g.members(op, {})
        with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': '1'}):
            for op in ('Promos', 'ActionsProducts', 'ActionsCandidates'):
                with self.assertRaises(ValueError):
                    self.g.submit(op, {})
        self.request.assert_not_awaited()
        self.g._session.tool.assert_not_called()

    def test_members_no_write_switch_but_binding_required(self):
        self.g.members('ActionsProducts', {'action_id': 9})
        self.request.assert_awaited_once_with('seller', 'POST', '/v2/actions/products', {'action_id': 9}, {})
        self.request.reset_mock()
        self.g._env['OZON_CLI_STORE'] = 'other'
        with self.assertRaises(ValueError):
            self.g.members('ActionsCandidates', {'action_id': 9})
        self.request.assert_not_awaited()

    def test_write_exact_switch_binding_and_single_attempt(self):
        for switch in ('', 'true', '01', '1 ', '0'):
            with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': switch}):
                with self.assertRaises(ValueError):
                    self.g.submit('ActivateCampaign', {'campaignId': 7})
        self.g._session.tool.assert_not_called()
        with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': '1'}):
            self.g.submit('ActivateCampaign', {'campaignId': 7})
            self.request.assert_awaited_once_with('performance', 'POST', '/api/client/campaign/7/activate', {}, {})
            self.request.reset_mock()
            self.request.side_effect = RuntimeError('synthetic-secret')
            with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                self.g.submit('ProductAPI_ProductArchive', {'product_id': [7]})
            self.request.assert_awaited_once_with('seller', 'POST', '/v1/product/archive', {'product_id': [7]}, {})
            self.request.reset_mock()
            self.g._env['OZON_CLI_STORE'] = 'other'
            with self.assertRaises(ValueError):
                self.g.submit('ActivateCampaign', {'campaignId': 7})
            self.request.assert_not_awaited()

    def test_reentrant_and_concurrent_calls_once_per_invocation(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.g.call('Promos', {}), range(8)))
        self.assertEqual(results, [{'items': [1]}] * 8)
        self.assertEqual(self.request.await_count, 8)
        self.assertEqual(self.g._session.tool.call_count, 8)
        self.g.call('Promos', {})
        self.assertEqual(self.request.await_count, 9)

    def test_seller_library_once_and_no_retry(self):
        # Remove the injected high-level transport only for this fake-library test.
        client = Mock(request=AsyncMock(return_value={'ok': True}))
        context = Mock()
        context.__aenter__ = AsyncMock(return_value=client)
        context.__aexit__ = AsyncMock(return_value=False)
        factory = Mock(return_value=context)
        registry = Mock(return_value=object())
        modules = {
            'ozon_mcp.transport.seller': types.SimpleNamespace(SellerClient=factory),
            'ozon_mcp.transport.ratelimit': types.SimpleNamespace(RateLimitRegistry=registry),
        }
        with patch.object(gateway.importlib, 'import_module', side_effect=modules.__getitem__):
            result = asyncio.run(Gateway._request(self.g, 'seller', 'POST', '/v1/product/archive',
                                                  {'product_id': [7]}, {}))
        self.assertEqual(result, {'ok': True})
        factory.assert_called_once_with('synthetic-client', 'synthetic-key', rate_limits=registry.return_value)
        client.request.assert_awaited_once_with('POST', '/v1/product/archive',
                                               json_body={'product_id': [7]}, params={}, with_retry=False)
        context.__aexit__.assert_awaited_once()


class SupplyGatewayTests(unittest.TestCase):
    """Offline dedicated supply path, with the real contract comparator."""

    def setUp(self):
        ContractGatewayTests.setUp(self)
        # Keep this fixture independent of the concurrently maintained inventory.
        inventory = patch.dict(self.contracts.METHODS, {
            'SupplyOrderBundle': ('seller', 'POST', '/v1/supply-order/bundle', 'write')})
        inventory.start()
        self.addCleanup(inventory.stop)
        fields = {
            'SupplyOrderList': {
                'filter': {'type': 'object', 'properties': {
                    'states': {'type': 'array', 'items': {'type': 'string'}}}},
                'limit': {'type': 'integer'}, 'sort_by': {'type': 'string'},
            },
            'SupplyOrderGet': {'order_ids': {'type': 'array', 'items': {'type': 'integer'}}},
            'SupplyOrderBundle': {'bundle_ids': {'type': 'array', 'items': {'type': 'string'}},
                                  'limit': {'type': 'integer'}},
        }
        for op, properties in fields.items():
            path, required = gateway._SUPPLY[op]
            parameters = []
            if op != 'SupplyOrderGet':
                parameters.append({'name': 'last_id', 'in': 'query', 'required': False,
                                   'schema': {'type': 'string'}})
            if op == 'SupplyOrderList':
                parameters.append({'name': 'sort_dir', 'in': 'query', 'required': False,
                                   'schema': {'type': 'string', 'enum': ['ASC', 'DESC']}})
            self.descriptions[op] = {
                'operation_id': op, 'api': 'seller', 'method': 'POST', 'path': path,
                'safety': 'write' if op == 'SupplyOrderBundle' else 'read',
                'safety_reason': gateway._SUPPLY_HEURISTIC,
                'request_schema': {'type': 'object', 'properties': properties,
                                   'required': sorted(required)},
                'parameters': parameters, 'response_schemas': {'200': {'type': 'object'}},
            }
        self.save_baseline()
        self.params = {
            'SupplyOrderList': {'filter': {'states': ['COMPLETED']}, 'limit': 100,
                                'sort_by': 'ORDER_STATE_UPDATED_AT'},
            'SupplyOrderGet': {'order_ids': [7]},
            'SupplyOrderBundle': {'bundle_ids': ['synthetic-bundle'], 'limit': 100},
        }

    def save_baseline(self):
        (self.directory / 'contracts.json').write_text(json.dumps(
            {'version': 1, 'methods': self.descriptions}), encoding='utf-8')

    def test_supply_only_describes_and_uses_direct_transport(self):
        for op, params in self.params.items():
            with self.subTest(op=op):
                self.request.reset_mock()
                self.g._session.tool.reset_mock()
                self.assertEqual(self.g.supply(op, params), {'items': [1]})
                self.request.assert_awaited_once_with(
                    'seller', 'POST', gateway._SUPPLY[op][0], params, {})
                self.g._session.tool.assert_called_once_with(
                    'ozon_describe_method', {'operation_id': op})

    def installed_get_contract(self):
        self.descriptions['SupplyOrderGet']['request_schema']['properties']['order_ids'] = {
            'type': 'array', 'items': {'type': 'string', 'format': 'int64'}}
        self.save_baseline()

    def test_installed_get_decimal_mapping_both_read_entries(self):
        self.installed_get_contract()
        op = 'SupplyOrderGet'
        original = {'order_ids': [7, 2**63 - 1, '9007199254740993']}
        wire = {'order_ids': ['7', str(2**63 - 1), '9007199254740993']}
        self.g.supply(op, original)
        self.request.assert_awaited_once_with(
            'seller', 'POST', '/v3/supply-order/get', wire, {})
        self.assertEqual(original['order_ids'], [7, 2**63 - 1, '9007199254740993'])
        self.assertIs(type(original['order_ids'][0]), int)
        self.request.reset_mock()
        with permission_file({op: ['seller', 'POST', '/v3/supply-order/get']}):
            self.g._session.tool.side_effect = [
                self.descriptions[op], {'ok': True, 'response': {'orders': []}}]
            self.assertEqual(self.g.call(op, original), {'orders': []})
            self.g._session.tool.assert_called_with(
                'ozon_call_method', {'operation_id': op, 'params': wire})
        self.request.assert_not_awaited()

    def test_installed_get_invalid_ids_never_execute_either_entry(self):
        self.installed_get_contract()
        op = 'SupplyOrderGet'
        invalid = [[], [True], [False], [0], [-1], [1.0], [None],
                   [''], ['0'], ['-1'], ['+1'], [' 1'], ['1.0'], ['1e2'],
                   ['１'], ['1/2'], [2**63], [str(2**63)], [7] * 51]
        with permission_file({op: ['seller', 'POST', '/v3/supply-order/get']}):
            for invoke in (self.g.supply, self.g.call):
                for ids in invalid:
                    with self.subTest(entry=invoke.__name__, ids=ids):
                        with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                            invoke(op, {'order_ids': ids})
                with self.assertRaises(ValueError):
                    invoke(op, {'order_ids': [7], 'extra': 1})
        self.request.assert_not_awaited()
        self.assertTrue(all(call.args[0] == 'ozon_describe_method'
                            for call in self.g._session.tool.call_args_list))

    def test_installed_get_drift_and_other_operations_not_coerced(self):
        self.installed_get_contract()
        self.descriptions['SupplyOrderGet']['request_schema']['properties'][
            'order_ids']['items']['format'] = 'other'
        with self.assertRaises(ValueError):
            self.g.supply('SupplyOrderGet', {'order_ids': [7]})
        # Even the same field and item schema on another approved operation
        # must retain generic strict typing, not inherit the Get adapter.
        op = 'SupplyOrderList'
        self.descriptions[op]['request_schema'] = {
            'type': 'object', 'required': ['order_ids'], 'properties': {
                'order_ids': {'type': 'array', 'items': {
                    'type': 'string', 'format': 'int64'}}}}
        self.save_baseline()
        with permission_file({op: ['seller', 'POST', gateway._SUPPLY[op][0]]}):
            with self.assertRaises(ValueError):
                self.g.call(op, {'order_ids': [7]})
        self.request.assert_not_awaited()
        self.assertTrue(all(call.args[0] == 'ozon_describe_method'
                            for call in self.g._session.tool.call_args_list))

    def test_schema_split_preserves_body_and_query(self):
        op = 'SupplyOrderList'
        params = dict(self.params[op], last_id='cursor', sort_dir='DESC')
        self.g.supply(op, params)
        self.request.assert_awaited_once_with(
            'seller', 'POST', '/v3/supply-order/list', self.params[op],
            {'last_id': 'cursor', 'sort_dir': 'DESC'})

    def test_optional_cursor_fields_can_remain_in_original_json_body(self):
        # Do not relocate a JSON property just because another API uses a query.
        for op in ('SupplyOrderList', 'SupplyOrderBundle'):
            info = self.descriptions[op]
            info['request_schema']['properties']['last_id'] = {'type': 'string'}
            info['parameters'] = []
        self.save_baseline()
        for op in ('SupplyOrderList', 'SupplyOrderBundle'):
            self.request.reset_mock()
            params = dict(self.params[op], last_id='cursor')
            self.g.supply(op, params)
            self.request.assert_awaited_once_with(
                'seller', 'POST', gateway._SUPPLY[op][0], params, {})

    def test_list_get_generic_authorization_is_unchanged(self):
        for op in ('SupplyOrderList', 'SupplyOrderGet'):
            with self.subTest(op=op), permission_file({
                    op: ['seller', 'POST', gateway._SUPPLY[op][0]]}):
                self.assertTrue(gateway.approved(op))
                info = self.descriptions[op]
                self.g._session.tool.side_effect = [info, {'ok': True, 'response': {'orders': []}}]
                self.assertEqual(self.g.call(op, self.params[op]), {'orders': []})
                self.g._session.tool.assert_called_with(
                    'ozon_call_method', {'operation_id': op, 'params': self.params[op]})
        self.request.assert_not_awaited()

    def test_invalid_supply_params_never_discover_or_request(self):
        invalid = [
            ('SupplyOrderGet', {'order_ids': values})
            for values in ([], [True], [0], [-1], [2**63], ['1/2'], [7] * 51)
        ]
        invalid += [('SupplyOrderBundle', dict(self.params['SupplyOrderBundle'], **change))
                    for change in ({'bundle_ids': []}, {'bundle_ids': ['a', 'b']},
                                   {'bundle_ids': ['']}, {'bundle_ids': ['x' * 257]},
                                   {'limit': True}, {'limit': 101}, {'last_id': 'x' * 4097},
                                   {'last_id': 'bad\nvalue'}, {'extra': 1})]
        invalid += [('SupplyOrderList', dict(self.params['SupplyOrderList'], **change))
                    for change in ({'filter': {'states': ['UNKNOWN']}},
                                   {'filter': {'states': []}}, {'filter': {'state': 'COMPLETED'}},
                                   {'sort_by': 'CREATED_AT'}, {'sort_dir': 'ASC'})]
        invalid += [(op, {}) for op in self.params]
        invalid += [('Promos', {}), ('SupplyOrderCreate', {})]
        for op, params in invalid:
            with self.subTest(op=op, params=params), self.assertRaisesRegex(
                    ValueError, '^Gateway call failed$'):
                self.g.supply(op, params)
        self.g._session.tool.assert_not_called()
        self.request.assert_not_awaited()

    def test_bundle_generic_submit_and_alias_blocked(self):
        op = 'SupplyOrderBundle'
        for candidate, route in ((op, '/v1/innocent/read'),
                                 ('AliasBundle', '/v1/supply-order/bundle')):
            with permission_file({candidate: ['seller', 'POST', route]}):
                self.assertFalse(gateway.approved(candidate))
                with self.assertRaises(ValueError):
                    self.g.call(candidate, self.params[op])
        with patch.dict('os.environ', {'OZON_LITE_ENABLE_WRITES': '1'}):
            for invoke in (self.g.submit, self.g.members):
                with self.assertRaises(ValueError):
                    invoke(op, self.params[op])
        self.g._session.tool.assert_not_called()
        self.request.assert_not_awaited()

    def test_supply_metadata_required_and_heuristic_fail_closed(self):
        for op in self.params:
            original = json.loads(json.dumps(self.descriptions[op]))
            changes = [{'path': '/v1/other'}, {'api': 'performance'}, {'method': 'GET'},
                       {'safety': 'destructive'}, {'request_schema': {'required': []}}]
            if op == 'SupplyOrderBundle':
                changes += [{'safety_reason': 'other'}, {'safety_reason': None}]
            else:
                changes += [{'safety': 'write', 'safety_reason': gateway._SUPPLY_HEURISTIC}]
            for change in changes:
                self.descriptions[op] = dict(original, **change)
                with self.subTest(op=op, change=change), self.assertRaises(ValueError):
                    self.g.supply(op, self.params[op])
            self.descriptions[op] = original
        self.request.assert_not_awaited()

    def test_supply_binding_closed_failure_and_no_retry(self):
        op = 'SupplyOrderBundle'
        self.g._env['OZON_CLI_STORE'] = 'other'
        with self.assertRaises(ValueError):
            self.g.supply(op, self.params[op])
        self.g._session.tool.assert_not_called()
        self.g._env['OZON_CLI_STORE'] = 'shop'
        self.request.side_effect = RuntimeError('synthetic-secret upstream')
        with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
            self.g.supply(op, self.params[op])
        self.assertEqual(self.request.await_count, 1)
        self.request.reset_mock()
        self.g.close()
        with self.assertRaises(ValueError):
            self.g.supply(op, self.params[op])
        self.request.assert_not_awaited()


class SupplyRawGatewayTests(unittest.TestCase):
    """Raw synthetic bytes go through the real _request, never the network."""

    setUp = SupplyGatewayTests.setUp
    save_baseline = SupplyGatewayTests.save_baseline

    def transport(self, chunks, status=200, history=(), invoke_hook=True,
                  missing_client=False, missing_hooks=False):
        class FakeAsyncClient:
            def __init__(self):
                self.event_hooks = {} if missing_hooks else {'response': []}
                self.follow_redirects = True

        raw_client = FakeAsyncClient()
        response = types.SimpleNamespace(status_code=status, history=history)

        async def stream():
            for chunk in chunks:
                yield chunk

        response.aiter_bytes = stream
        parsed = Mock()

        async def request(*args, **kwargs):
            self.assertFalse(raw_client.follow_redirects)
            if invoke_hook:
                for hook in list(raw_client.event_hooks['response']):
                    await hook(response)
            parsed()
            # Model MCP's permissive parser after HTTPX's body read.
            return json.loads(getattr(response, '_content', b'{}'))

        client = types.SimpleNamespace(request=AsyncMock(side_effect=request))
        context = Mock()
        context._client = None if missing_client else raw_client
        context.__aenter__ = AsyncMock(return_value=client)
        context.__aexit__ = AsyncMock(return_value=False)
        modules = {
            'ozon_mcp.transport.seller': types.SimpleNamespace(
                SellerClient=Mock(return_value=context)),
            'ozon_mcp.transport.ratelimit': types.SimpleNamespace(
                RateLimitRegistry=Mock(return_value=object())),
            'httpx': types.SimpleNamespace(AsyncClient=FakeAsyncClient),
        }
        return modules, client, context, raw_client, parsed

    def invoke(self, op, fixture):
        modules = fixture[0]

        async def request(*args):
            return await Gateway._request(self.g, *args)

        with patch.object(gateway.importlib, 'import_module', side_effect=modules.__getitem__), \
             patch.object(self.g, '_request', side_effect=request):
            return self.g.supply(op, self.params[op])

    def test_raw_duplicate_keys_rejected(self):
        for op in self.params:
            for raw in (b'{"last_id":"","last_id":"x"}',
                        b'{"items":[{"quantity":1,"quantity":2}]}',
                        b'{"last_id":"","last_\\u0069d":"x"}'):
                with self.subTest(op=op, raw=raw):
                    fixture = self.transport([raw])
                    with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                        self.invoke(op, fixture)
                    fixture[4].assert_not_called()
                    self.assertEqual(fixture[3].event_hooks['response'], [])
                    self.assertTrue(fixture[3].follow_redirects)

    def test_nonfinite_malformed_and_nonobject_rejected_before_mcp(self):
        for raw in (b'{"n":NaN}', b'{"n":Infinity}', b'{"n":-Infinity}',
                    b'{"n":1e999}', b'{"items":[{"n":-1e999}]}',
                    b'{bad', b'{} {}', b'[]', b'null', b'{"x":"\xff"}'):
            with self.subTest(raw=raw):
                fixture = self.transport([raw])
                with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                    self.invoke('SupplyOrderBundle', fixture)
                fixture[4].assert_not_called()

    def test_size_bound_applies_across_chunks(self):
        for chunks in ([b' ' * 129], [b' ' * 64, b' ' * 65]):
            fixture = self.transport(chunks)
            with patch.object(gateway, '_MAX_BYTES', 128):
                with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                    self.invoke('SupplyOrderList', fixture)
            fixture[4].assert_not_called()

    def test_non2xx_and_redirects_rejected_before_mcp(self):
        for status, history in ((199, ()), (300, ()), (301, ()), (302, ()),
                                (307, ()), (308, ()), (400, ()), (500, ()),
                                (200, (object(),))):
            with self.subTest(status=status, history=bool(history)):
                fixture = self.transport([b'{}'], status=status, history=history)
                with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                    self.invoke('SupplyOrderGet', fixture)
                fixture[4].assert_not_called()

    def test_missing_transport_hooks_or_uninvoked_hook_fail_closed(self):
        for options in ({'missing_client': True}, {'missing_hooks': True},
                        {'invoke_hook': False}):
            with self.subTest(options=options):
                fixture = self.transport([b'{}'], **options)
                with self.assertRaisesRegex(ValueError, '^Gateway call failed$'):
                    self.invoke('SupplyOrderGet', fixture)
                if 'invoke_hook' not in options:
                    fixture[1].request.assert_not_awaited()

    def test_valid_raw_body_still_parsed_by_mcp_once(self):
        for op in self.params:
            fixture = self.transport([b'{"items":[', b'{"quantity":2}],"n":1.25}'])
            self.assertEqual(self.invoke(op, fixture), {'items': [{'quantity': 2}], 'n': 1.25})
            fixture[4].assert_called_once_with()
            fixture[1].request.assert_awaited_once_with(
                'POST', gateway._SUPPLY[op][0], json_body=self.params[op],
                params={}, with_retry=False)
            fixture[2].__aexit__.assert_awaited_once()
            self.assertEqual(fixture[3].event_hooks['response'], [])
            self.assertTrue(fixture[3].follow_redirects)


class ProtocolTests(unittest.TestCase):
    def test_both_mcp_content_formats(self):
        value = {'ok': True, 'response': {'items': []}}
        self.assertEqual(gateway._unpack({'structuredContent': value}), value)
        self.assertEqual(gateway._unpack({'content': [{'type': 'text', 'text': json.dumps(value)}]}), value)
        for result in ({'isError': True, 'structuredContent': value}, {'content': []},
                       {'content': [{'type': 'text', 'text': '[]'}]}, {'structuredContent': []}):
            with self.assertRaises(ValueError):
                gateway._unpack(result)

    def test_rpc_notification_and_matching_id(self):
        session = gateway._Session({})
        session.send = Mock()
        session.line = Mock(side_effect=[
            {'jsonrpc': '2.0', 'method': 'notifications/message'},
            {'jsonrpc': '2.0', 'id': 1, 'result': {'content': []}},
        ])
        self.assertEqual(session.rpc('tools/call', {}), {'content': []})
        sent = session.send.call_args.args[0]
        self.assertEqual(sent, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {}})

    def test_rpc_rejects_errors_wrong_ids_and_versions(self):
        for message in ({'jsonrpc': '2.0', 'id': 2, 'result': {}},
                        {'jsonrpc': '2.0', 'id': True, 'result': {}},
                        {'jsonrpc': '2.0', 'id': 1, 'error': {'message': 'private'}},
                        {'jsonrpc': '1.0', 'id': 1, 'result': {}}):
            session = gateway._Session({})
            session.send = Mock()
            session.line = Mock(return_value=message)
            with self.assertRaises(ValueError):
                session.rpc('tools/call', {})

    def test_tool_failure_closes_and_sanitizes(self):
        session = gateway._Session({})
        session.start = Mock(side_effect=TimeoutError('private'))
        session.close = Mock()
        with self.assertRaises(ValueError) as caught:
            session.tool('ozon_search_methods', {'query': 'test'})
        self.assertEqual(str(caught.exception), 'Gateway request rejected')
        session.close.assert_called_once()

    def test_tools_reuse_one_session(self):
        session = gateway._Session({})
        session.proc = Mock()
        session.rpc = Mock(return_value={'structuredContent': {'methods': []}})
        with patch.object(gateway.subprocess, 'Popen') as popen:
            session.tool('ozon_search_methods', {'query': 'one'})
            session.tool('ozon_search_methods', {'query': 'two'})
        popen.assert_not_called()
        self.assertEqual(session.rpc.call_count, 2)


if __name__ == '__main__':
    unittest.main()
