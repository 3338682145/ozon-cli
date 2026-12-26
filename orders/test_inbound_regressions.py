"""Second-round regressions; synthetic snapshots only, no transport."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from orders import COMMANDS, handle
from orders.test_orders import fixture, snap


class InboundRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = fixture()
        self.data['erp_products']['records'][0].update(enabled=True, approval_status='approved')
        self.item = {'erp_id': 'E1', 'owner_sku_code': '001', 'specification': 'blue', 'quantity': '2'}
        self.plan = self.write_json('inbound.json', {'inbound_key': 'I1', 'items': [self.item]})

    def write_json(self, name, body):
        p = Path(self.tmp.name) / name
        p.write_text(json.dumps(body), encoding='utf-8')
        return str(p)

    def call(self, command='erp inbound-draft', **kw):
        return handle(command, {}, {'store': 'demo', **kw}, self.data)

    def inbound(self, **kw):
        return {'store': 'demo', 'merchant_id': 'M1', 'inbound_key': 'OLD', **kw}

    def test_registry_and_legacy_preview(self):
        self.assertIn('inbound-plan', COMMANDS['erp inbound-draft']['options'])
        legacy = self.call(plan=self.plan)
        dedicated = self.call(inbound_plan=self.plan)
        self.assertEqual(legacy, dedicated)
        self.assertEqual(dedicated['status'], 'preview')

    def test_apply_ignores_safety_plan_contents(self):
        # This is deliberately not readable as JSON. Business validation must
        # never open it: the core/safety layer exclusively handles this file.
        safety_plan = Path(self.tmp.name) / 'safety.json'
        safety_plan.write_text('not business JSON', encoding='utf-8')
        before = copy.deepcopy(self.data)
        out = self.call(inbound_plan=self.plan, plan=str(safety_plan), apply=True, simulate=True)
        self.assertEqual(out['status'], 'preview')
        self.assertEqual(out['request'], self.call(inbound_plan=self.plan)['request'])
        self.assertNotIn(str(safety_plan), json.dumps(out['request']))
        self.assertEqual(self.data, before)

    def test_missing_ambiguous_and_repeated_plans_rejected(self):
        cases = ({}, {'apply': True, 'plan': self.plan},
                 {'apply': True, 'inbound_plan': '', 'plan': self.plan},
                 {'inbound_plan': self.plan, 'plan': self.plan},
                 {'inbound_plan': [self.plan, self.plan]},
                 {'inbound_plan': str(Path(self.tmp.name) / 'missing.json')})
        for kw in cases:
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.call(**kw)
        # Required business plan is validated even when no adapter is available.
        with self.assertRaises(ValueError):
            handle('erp inbound-draft', {'apply': True, 'plan': self.plan}, {'store': 'demo'}, {})

    def test_batch_row_plans_override_global_business_plan(self):
        second = self.write_json('second.json', {'inbound_key': 'I2', 'batch': 'B2',
                                                'remark': 'synthetic B2', 'items': [self.item]})
        options = {'store': 'demo', 'apply': True, 'simulate': True,
                   'plan': 'safety-only.json', 'inbound_plan': self.plan}
        outputs = [handle('erp inbound-draft', options, row, self.data) for row in
                   ({'row_id': '1', 'inbound_plan': self.plan},
                    {'row_id': '2', 'inbound_plan': second})]
        self.assertEqual([x['status'] for x in outputs], ['preview', 'preview'])
        self.assertEqual([x['request']['payload']['inbound_key'] for x in outputs], ['I1', 'I2'])
        self.assertEqual(outputs[1]['request']['payload']['remark'], 'synthetic B2')

    def test_k04_unknown_details_not_filtered_out(self):
        malformed = ({}, {'items': None}, {'items': []}, {'items': [None]},
                     {'items': [{'owner_sku_code': 'other'}]},
                     {'items': [self.item], 'items_complete': False},
                     {'items': [self.item], 'details_complete': False})
        expected = self.write_json('expected.json', [self.item])
        for detail in malformed:
            for verb in ('lookup', 'reconcile'):
                with self.subTest(detail=detail, verb=verb):
                    self.data['erp_inbounds'] = snap([self.inbound(**detail)])
                    out = self.call('erp ' + verb, owner_sku_code='001',
                                    **({'items': expected} if verb == 'reconcile' else {}))
                    self.assertEqual(out['status'], 'partial')
                    self.assertFalse(out['write_eligible'])
                    self.assertIn('inbound_details_missing', out['missing_reasons'])
                    self.assertEqual(len(out['inbound_drafts']), 1)

    def test_k04_complete_nonmatching_detail_and_batch_scope(self):
        other = dict(self.item, owner_sku_code='002')
        self.data['erp_inbounds'] = snap([self.inbound(items=[other])])
        out = self.call('erp lookup', owner_sku_code='001')
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(out['inbound_drafts'], [])
        self.data['erp_inbounds'] = snap([self.inbound(batch='B2')])
        out = self.call('erp lookup', owner_sku_code='001', batch='B1')
        self.assertEqual(out['status'], 'ok')
        self.data['erp_inbounds']['complete'] = False
        self.assertFalse(self.call('erp lookup', owner_sku_code='001', batch='B1')['write_eligible'])

    def test_k07_incomplete_details_or_pages_block_even_different_key(self):
        malformed = ({}, {'items': None}, {'items': []}, {'items': [None]},
                     {'items': [dict(self.item, quantity=None)]},
                     {'items': [dict(self.item, specification='')]},
                     {'items': [self.item], 'details_complete': False})
        for detail in malformed:
            with self.subTest(detail=detail):
                self.data['erp_inbounds'] = snap([self.inbound(**detail)])
                out = self.call(inbound_plan=self.plan)
                self.assertEqual(out['status'], 'blocked')
                self.assertIn('inbound_dedup_incomplete', out['missing_reasons'])
                self.assertNotIn('request', out)
        self.data['erp_inbounds'] = snap([], complete=False)
        self.assertEqual(self.call(inbound_plan=self.plan)['status'], 'blocked')
        # Even an exact-key draft cannot be declared a safe duplicate on a partial snapshot.
        self.data['erp_inbounds'] = snap([self.inbound(inbound_key='I1', items=[self.item])], complete=False)
        self.assertEqual(self.call(inbound_plan=self.plan)['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()
