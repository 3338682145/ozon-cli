"""Round-two CLI regressions, entirely synthetic and temporary.

Run from the project root: python3.12 -m unittest core.test_round2_integration
These tests exercise main and real orders previews, but deliberately substitute
an in-memory safety double. They do NOT validate real safety's authorization,
journal, concurrency, expiry clock, or external ERP transport. No production
access, credentials, installed adapters, or network are used. Not run by the
implementer; the supervisor must execute these and the existing suite.
"""
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli import main


class RoundTwoIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write_json(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def cli(self, args, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        code = main(args, stdout=out, stderr=err, **kwargs)
        self.assertEqual(err.getvalue(), '', err.getvalue())
        return code, json.loads(out.getvalue())

    def test_empty_safety_rejection_preserves_reason_and_row_identity(self):
        def handle(command, options, row, data):
            return {'status': 'preview', 'before': {}, 'after': {'sku': row['sku']},
                    'impact': [row['sku']], 'request': {'sku': row['sku']}}
        registry = {'test write': {'id': 'TEST', 'mode': 'W', 'help': '合成测试',
                                   'options': [], 'handle': handle}}
        rows = self.write_json('rows.json', [
            {'row_id': 'a', 'sku': '001'}, {'row_id': 'b', 'sku': '002'},
            {'row_id': 'duplicate', 'sku': '001'}])
        cases = [
            ({'reason': 'confirmation_expired'}, ['confirmation_expired']),
            ({'reason': 'confirmation_expired', 'missing_reasons': ['permission_changed']},
             ['permission_changed']),
            ({'reason': 'confirmation_expired', 'missing_reasons': []}, ['confirmation_expired']),
            ({'reason': 'confirmation_expired', 'missing_reasons': 'invalid'}, ['confirmation_expired']),
            ({'reason': 'confirmation_expired', 'missing_reasons': [None]}, ['confirmation_expired']),
            ({'reason': 'confirmation_expired', 'missing_reasons': [' ']}, ['confirmation_expired']),
            ({'reason': {'unexpected': 'object'}}, ['safety_blocked']),
            ({}, ['safety_blocked']),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                response = {'status': 'blocked', 'items': [], **fields}
                calls = []
                def refuse(command, options, selected, plans, state_dir):
                    calls.append(selected)
                    return response
                with patch.dict(sys.modules, {'safety': types.SimpleNamespace(run=refuse)}):
                    code, result = self.cli(['test', 'write', '--store', 'demo',
                                             '--input', str(rows)], registry=registry)
                self.assertEqual(code, 3)
                self.assertEqual(result['status'], 'blocked')
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(calls[0]), 2)
                for item, row_id, sku in zip(result['items'][:2], ['a', 'b'], ['001', '002']):
                    self.assertEqual(item['status'], 'blocked')
                    self.assertEqual(item['missing_reasons'], expected)
                    self.assertEqual((item['row_id'], item['store'], item['sku']),
                                     (row_id, 'demo', sku))
                self.assertEqual(result['items'][2]['status'], 'skipped')
                self.assertEqual(result['items'][2]['reason'], 'duplicate_row')
                if 'reason' in fields:
                    self.assertEqual(result['reason'], fields['reason'])
                self.assertEqual(response, {'status': 'blocked', 'items': [], **fields})

    def test_k07_business_plan_separate_from_safety_plan_simulates_only_once(self):
        # Reuse only the existing synthetic fixture constructor, never a local
        # connected library or external adapter. The actual orders handler runs.
        from orders.test_orders import fixture
        data = fixture()
        data['erp_products']['records'][0].update(enabled=True, approval_status='approved')
        fixture_path = self.write_json('fixture.json', data)
        inbound = self.write_json('inbound.json', {
            'inbound_key': 'I1', 'store': 'demo', 'merchant_id': 'M1',
            'items': [{'erp_id': 'E1', 'owner_sku_code': '001',
                       'specification': 'blue', 'quantity': '2'}]})
        plan = self.root / 'safety-plan.json'
        state = self.root / 'state'
        sends, consumed = [], []

        def simulate(command, options, rows, plans, state_dir):
            self.assertEqual(command, 'erp inbound-draft')
            self.assertEqual(state_dir, state)
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(plans), 1)
            self.assertEqual(Path(options['inbound_plan']), inbound)
            request = plans[0]['request']
            self.assertEqual(request['payload']['inbound_key'], 'I1')
            self.assertNotIn(str(plan), json.dumps(request))
            if not options.get('apply'):
                return {'status': 'preview', 'items': plans}
            self.assertTrue(options.get('simulate'))
            self.assertTrue(options.get('confirm_stdin'))
            self.assertEqual(Path(options['plan']), plan)
            saved = json.loads(plan.read_text(encoding='utf-8'))
            self.assertEqual(saved['items'][0]['request'], request)
            token = sys.stdin.readline().strip()
            if token != 'synthetic-inbound-approval' or consumed:
                return {'status': 'blocked', 'items': [], 'reason': 'confirmation_consumed'}
            consumed.append(token)
            sends.append(request)
            return {'status': 'pending', 'items': [{'status': 'pending', 'draft_id': 'synthetic-D1'}]}

        args = ['erp', 'inbound-draft', '--store', 'demo', '--fixture', str(fixture_path),
                '--inbound-plan', str(inbound), '--state-dir', str(state)]
        original_business = inbound.read_bytes()
        with patch.dict(sys.modules, {'safety': types.SimpleNamespace(run=simulate)}):
            # --out writes the envelope to the temporary file instead of stdout.
            out, err = io.StringIO(), io.StringIO()
            code = main(args + ['--out', str(plan)], stdout=out, stderr=err)
            self.assertEqual(code, 0, err.getvalue())
            self.assertEqual(out.getvalue(), '')
            saved_bytes = plan.read_bytes()
            preview = json.loads(saved_bytes)
            self.assertEqual(preview['status'], 'preview')
            for field in ('before', 'after', 'impact', 'request'):
                self.assertIn(field, preview['items'][0])
            self.assertFalse(sends)
            apply = args + ['--apply', '--simulate', '--plan', str(plan), '--confirm-stdin']
            with patch('sys.stdin', io.StringIO('synthetic-inbound-approval\n')):
                code, receipt = self.cli(apply)
            self.assertEqual(code, 5, receipt)
            self.assertEqual(receipt['items'][0]['draft_id'], 'synthetic-D1')
            self.assertEqual(len(sends), 1)
            with patch('sys.stdin', io.StringIO('synthetic-inbound-approval\n')):
                code, repeated = self.cli(apply)
            self.assertEqual(code, 3, repeated)
            self.assertEqual(repeated['reason'], 'confirmation_consumed')
            self.assertEqual(repeated['items'][0]['missing_reasons'], ['confirmation_consumed'])
            self.assertEqual(len(sends), 1)
        self.assertEqual(plan.read_bytes(), saved_bytes)
        self.assertEqual(inbound.read_bytes(), original_business)


if __name__ == '__main__':
    unittest.main()
