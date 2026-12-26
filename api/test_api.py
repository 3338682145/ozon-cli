"""Synthetic-only unit coverage; no network or installed dependencies."""
import json
import tempfile
import unittest
from pathlib import Path
from api import COMMANDS, handle, build_request, execute_readonly, classify_error


def spec():
    return {'info': {'version': 'synthetic-1'}, 'paths': {
        '/api/client/statistics/{UUID}': {'get': {'operationId': 'GetThing', 'parameters': [{'in': 'query', 'name': 'q', 'required': True}]}},
        '/v4/product/info/attributes': {'post': {'operationId': 'Lookup', 'parameters': [{'in': 'body', 'name': 'body', 'required': True, 'schema': {'required': ['ids']}}]}}, 
        '/create': {'post': {'operationId': 'Create', 'x-cli-mode': 'W'}},
        '/unknown': {'get': {'operationId': 'Unknown'}},
        '/v3/product/info/list': {'post': {'operationId': 'BlockedOverride', 'x-cli-mode': 'unknown'}}}}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'data').mkdir()
        (self.root / 'knowledge').mkdir()
        for file in ('seller_swagger.json', 'perf_swagger.json'):
            (self.root / 'data' / file).write_text(json.dumps(spec()), encoding='utf-8')
        (self.root / 'knowledge' / 'workflows.yaml').write_text('- name: demo\n  description: synthetic\n- name: demo_extra\n  description: other\n', encoding='utf-8')
        self.o = {'mcp_root': str(self.root), 'api': 'seller', 'store': 'demo'}

    def test_registry(self):
        self.assertEqual(len(COMMANDS), 9)
        for command, meta in COMMANDS.items():
            self.assertEqual(len(command.split()), 2)
            self.assertIn(meta['mode'], ('R', 'P', 'W'))
            self.assertTrue(meta['help'])

    def test_search_describe_both_apis(self):
        for api in ('seller', 'performance'):
            options = {**self.o, 'api': api}
            r = handle('api search', options, {'query': 'GetThing'}, {})
            self.assertEqual(r['items'][0]['operation_id'], 'GetThing')
            by_path = handle('api describe', options, {'path': '/api/client/statistics/{UUID}'}, {})
            by_method = handle('api describe', options, {'method': 'GetThing'}, {})
            self.assertEqual(by_path['items'], by_method['items'])
            self.assertEqual(by_method['version'], 'synthetic-1')
        page = handle('api search', self.o, {'limit': '1'}, {})
        self.assertEqual(page['status'], 'partial')
        self.assertEqual(page['next_cursor'], '1')
        with self.assertRaises(ValueError):
            handle('api describe', self.o, {}, {})

    def test_workflow(self):
        r = handle('api workflow', self.o, {'workflow': 'demo'}, {})
        self.assertFalse(r['executable'])
        self.assertIn('synthetic', r['content'])
        self.assertEqual(handle('api workflow', self.o, {'workflow': 'absent'}, {})['status'], 'partial')
        self.assertNotIn('demo_extra', r['content'])
        self.assertEqual(handle('api workflow', self.o, {'workflow': 'dem'}, {})['missing_reason'], 'workflow_not_found')

    def test_get_capture_query_and_path(self):
        for api in ('performance',):
            captured = []
            def transport(req):
                captured.append(req)
                return {'status_code': 200, 'data': {'ok': True}}
            result = execute_readonly(spec(), api, 'GetThing', store='demo', params={'q': ['a b', 'x&y'], 'zero': '001'}, path_params={'UUID': 'a/b ?'}, transport=transport)
            self.assertEqual(result['status'], 'ok')
            req = captured[0]
            self.assertEqual(req['path'], '/api/client/statistics/a%2Fb%20%3F')
            self.assertIn('q=a+b&q=x%26y', req['url'])
            self.assertIn('zero=001', req['url'])
            self.assertIsNone(req['body'])
            self.assertEqual(len(captured), 1)

    def test_post_body_and_default_no_transport(self):
        r = build_request(spec(), 'seller', 'Lookup', store='demo', params={'ids': ['001']})
        self.assertEqual(r['body'], {'ids': ['001']})
        r = handle('api call', self.o, {'method': 'Lookup', 'params': '{"ids":["001"]}'}, {})
        self.assertEqual(r['pages'], 0)
        self.assertEqual(r['missing_reason'], 'transport_unavailable')
        params_file = self.root / 'params.json'
        params_file.write_text('{"ids":["002"]}', encoding='utf-8')
        r = handle('api call', self.o, {'method': 'Lookup', 'params_file': str(params_file)}, {})
        self.assertEqual(r['request']['body']['ids'], ['002'])
        with self.assertRaises(ValueError):
            handle('api call', self.o, {'method': 'Lookup', 'params': '{}', 'params_file': str(params_file)}, {})

    def test_request_refusals(self):
        for name in ('Create', 'Unknown', 'BlockedOverride'):
            with self.assertRaises(ValueError):
                build_request(spec(), 'seller', name, store='demo')
        for kwargs in ({}, {'path_params': {'UUID': 'x'}}, {'path_params': {'UUID': 'x', 'extra': 'z'}, 'params': {'q': 'x'}}):
            with self.assertRaises(ValueError):
                build_request(spec(), 'performance', 'GetThing', store='demo', **kwargs)
        for params in ({'ids': [], 'nested': [{'confirm': True}]}, {'ids': [], 'API-Key': 'secret'}, {}):
            with self.assertRaises(ValueError):
                build_request(spec(), 'seller', 'Lookup', store='demo', params=params)
        with self.assertRaises(ValueError):
            build_request(spec(), 'seller', 'Lookup', params={'ids': []})
        with self.assertRaises(ValueError):
            handle('api call', self.o, {'apply': True}, {})

    def test_pagination_and_errors_no_retry(self):
        captures = []
        def repeated(req):
            captures.append(req)
            return {'data': [1], 'next_cursor': 'same', 'total': 20}
        r = execute_readonly(spec(), 'seller', 'Lookup', store='demo', params={'ids': []}, transport=repeated, max_pages=5)
        self.assertEqual(r['missing_reason'], 'repeated_cursor')
        self.assertEqual(len(captures), 2)
        captures.clear()
        def limited(req):
            captures.append(req)
            return {'status_code': 429}
        r = execute_readonly(spec(), 'seller', 'Lookup', store='demo', params={'ids': []}, transport=limited, max_pages=5)
        self.assertEqual(r['missing_reason'], 'rate_limited')
        self.assertEqual(len(captures), 1)
        r = execute_readonly(spec(), 'seller', 'Lookup', store='demo', params={'ids': []}, transport=lambda req: {'data': [], 'next_cursor': 'next'}, max_pages=2)
        self.assertEqual(r['missing_reason'], 'empty_page_with_cursor')
        r = execute_readonly(spec(), 'seller', 'Lookup', store='demo', params={'ids': []}, transport=repeated, max_pages=1)
        self.assertEqual(r['missing_reason'], 'max_pages')
        def timeout(req):
            raise TimeoutError()
        r = execute_readonly(spec(), 'seller', 'Lookup', store='demo', params={'ids': []}, transport=timeout)
        self.assertEqual(r['missing_reason'], 'transport_timeout_or_error')
        for value in ('0', '-1', True, '1.2'):
            with self.assertRaises(ValueError):
                execute_readonly(spec(), 'seller', 'Lookup', store='demo', params={'ids': []}, limit=value)

    def test_doctor_redacts_and_distinguishes(self):
        reasons = ['missing_credentials', 'store_mismatch', 'subscription_insufficient', 'version_unsupported']
        data = {'api_diagnostics': [{'api': 'seller', 'store': 'demo', 'reason': reason, 'token': 'DO_NOT_ECHO'} for reason in reasons] + [{'api': 'seller', 'store': 'demo', 'status_code': 429}]}
        r = handle('api doctor', self.o, {}, data)
        self.assertEqual([x['reason'] for x in r['checks']], reasons + ['rate_limited'])
        self.assertNotIn('DO_NOT_ECHO', json.dumps(r))
        self.assertEqual(r['missing_reason'], 'not_probed')
        self.assertEqual(classify_error(503), 'server_error')
        self.assertEqual(handle('api doctor', {}, {}, {})['status'], 'partial')

    def test_reports_every_verb(self):
        row = {'type': 'sales', 'store': 'demo'}
        data = {'reports': [{'store': 'demo', 'type': 'sales', 'report_id': '001', 'state': 'ready', 'filters': {}, 'content': [{'sku': '001'}], 'observed_at': '2026-01-01T00:00:00Z'}]}
        self.assertEqual(handle('report list', {}, row, data)['items'][0]['report_id'], '001')
        self.assertEqual(handle('report status', {}, {**row, 'report_id': '001'}, data)['status'], 'ok')
        self.assertEqual(handle('report download', {}, {**row, 'report_id': '001'}, data)['network_requests'], 0)
        self.assertEqual(handle('report create', {}, {**row, 'filters': '{}'}, data)['status'], 'skipped')
        p = handle('report create', {}, {**row, 'filters': '{"month":"02"}'}, data)
        self.assertEqual(p['status'], 'preview')
        for field in ('before', 'after', 'impact', 'request'):
            self.assertIn(field, p)
        self.assertEqual(p, handle('report create', {}, {**row, 'filters': '{"month":"02"}'}, data))
        self.assertEqual(handle('report create', {}, {**row, 'filters': '{}'}, {})['status'], 'blocked')
        for command in ('report create', 'report list', 'report status', 'report download'):
            with self.assertRaises(ValueError):
                handle(command, {}, {}, data)
        with self.assertRaises(ValueError):
            handle('report status', {}, row, data)
        with self.assertRaises(ValueError):
            handle('report create', {}, {**row, 'filters': '{"nested":{"confirm":true}}'}, data)

    def test_report_async_expiry_and_missing(self):
        for state, expected in [('running', 'pending'), ('failed', 'failed'), ('expired', 'pending'), ('unknown', 'pending')]:
            data = {'reports': [{'store': 'demo', 'type': 'sales', 'report_id': '001', 'state': state}]}
            r = handle('report status', {}, {'type': 'sales', 'store': 'demo', 'report_id': '001'}, data)
            self.assertEqual(r['status'], expected)
            r = handle('report download', {}, {'type': 'sales', 'store': 'demo', 'report_id': '001'}, data)
            self.assertEqual(r['report_id'], '001')
        self.assertEqual(handle('report list', {}, {'type': 'sales', 'store': 'demo'}, {})['status'], 'partial')
        self.assertEqual(handle('report status', {}, {'type': 'sales', 'store': 'other', 'report_id': '001'}, {})['missing_reason'], 'report_not_found')


if __name__ == '__main__':
    unittest.main()
