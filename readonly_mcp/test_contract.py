"""Synthetic contract regressions. No MCP process or network."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import readonly_mcp as m
from readonly_mcp.contract import audit


def snapshot():
    paths = {}
    for op, path in m.OPERATIONS.items():
        paths[path] = {'post': {'operationId': op, 'parameters': [
            {'in': 'body', 'name': 'body', 'schema': {'type': 'object', 'required': []}}]}}
    for op, (path, required, _) in m._SELLER_READS.items():
        paths[path] = {m._read_method(op).lower(): {
            'operationId': op, 'requestBody': {'content': {'application/json': {
                'schema': {'type': 'object', 'required': list(required)}}}}}}
    return {'openapi': '3.0.0', 'paths': paths}


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.file = self.root / 'data' / 'seller_swagger.json'
        self.file.parent.mkdir()
        self.spec = snapshot()

    def run_audit(self):
        self.file.write_text(json.dumps(self.spec), encoding='utf-8')
        with patch('subprocess.Popen', side_effect=AssertionError('no subprocess')):
            result = audit(str(self.root))
        self.assertNotIn(str(self.root), json.dumps(result))
        return result

    def check(self, result, op):
        return next(c for c in result['checks'] if c['operation_id'] == op)

    def test_all_methods_checked(self):
        result = self.run_audit()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['checked'], len(set(m.OPERATIONS) | set(m._SELLER_READS)))
        self.assertIn('live_availability_not_verified', result['limitations'])

    def test_repository_layout(self):
        self.file = self.root / 'src' / 'ozon_mcp' / 'data' / 'seller_swagger.json'
        self.file.parent.mkdir(parents=True)
        self.assertEqual(self.run_audit()['status'], 'ok')

    def test_missing_source_has_every_unverified_item(self):
        result = audit(str(self.root))
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['checked'], 0)
        self.assertEqual(len(result['checks']), len(set(m.OPERATIONS) | set(m._SELLER_READS)))

    def test_missing_mismatch_and_ambiguity(self):
        path = m.OPERATIONS[m.BASE]
        original = copy.deepcopy(self.spec['paths'][path]['post'])
        del self.spec['paths'][path]
        self.assertIn('operation_missing', self.check(self.run_audit(), m.BASE)['reasons'])
        self.spec['paths'][path] = {'post': {'operationId': 'other'}}
        self.assertIn('operation_id_mismatch', self.check(self.run_audit(), m.BASE)['reasons'])
        self.spec['paths']['/different'] = {'get': original}
        reasons = self.check(self.run_audit(), m.BASE)['reasons']
        self.assertIn('path_mismatch', reasons)
        self.assertIn('method_mismatch', reasons)
        self.spec['paths'][path] = {'post': original}
        self.assertIn('operation_ambiguous', self.check(self.run_audit(), m.BASE)['reasons'])

    def test_legacy_does_not_mask_current_fbo(self):
        legacy = 'PostingFboList'
        current = 'PostingAPI_GetFboPostingList'
        self.spec['paths'][m._SELLER_READS[legacy][0]]['post']['deprecated'] = True
        result = self.run_audit()
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(self.check(result, legacy)['lifecycle'], 'deprecated')
        self.assertEqual(self.check(result, current)['status'], 'ok')
        self.assertEqual(self.check(result, current)['lifecycle'], 'current')

    def test_local_refs_allof_unknown_required_and_no_echo(self):
        operation = self.spec['paths'][m.OPERATIONS[m.BASE]]['post']
        operation['parameters'][0]['schema'] = {'$ref': '#/definitions/a~1b'}
        self.spec['definitions'] = {'a/b': {'allOf': [
            {'type': 'object', 'required': ['sku']},
            {'type': 'object', 'required': ['sensitive-unrecognized-name']}]}}
        result = self.run_audit()
        self.assertIn('unknown_required_body_field', self.check(result, m.BASE)['reasons'])
        self.assertNotIn('sensitive-unrecognized-name', json.dumps(result))

    def test_external_unresolved_cycle_and_conditional(self):
        schema = self.spec['paths'][m.OPERATIONS[m.BASE]]['post']['parameters'][0]
        for node, reason in [
            ({'$ref': 'https://invalid.example/secret'}, 'external_reference_forbidden'),
            ({'$ref': '#/missing'}, 'reference_unresolved'),
            ({'$ref': '#/definitions/loop'}, 'reference_cycle'),
            ({'oneOf': [{}, {}]}, 'conditional_schema_unverified'),
            ({'properties': {'nested': {'$ref': 'file:///private/secret'}}}, 'external_reference_forbidden')]:
            self.spec['definitions'] = {'loop': {'$ref': '#/definitions/loop'}}
            schema['schema'] = node
            with self.subTest(reason=reason):
                result = self.run_audit()
                self.assertIn(reason, self.check(result, m.BASE)['reasons'])
                self.assertNotIn('private/secret', json.dumps(result))

    def test_absent_schema_is_not_pass(self):
        self.spec['paths'][m.OPERATIONS[m.BASE]]['post'].pop('parameters')
        self.assertIn('request_body_unverified', self.check(self.run_audit(), m.BASE)['reasons'])

    def test_duplicate_json_is_blocked(self):
        self.file.write_text('{"paths":{},"paths":{}}', encoding='utf-8')
        result = audit(str(self.root))
        self.assertEqual(result['status'], 'blocked')
        self.assertTrue(all(i['reason'] == 'swagger_ambiguous' for i in result['issues']))


if __name__ == '__main__':
    unittest.main()
