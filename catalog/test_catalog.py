"""Synthetic, standard-library tests. Run from project root with unittest discover."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from catalog import COMMANDS, handle

HERE = Path(__file__).parent


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.data = json.loads((HERE / 'example_fixture.json').read_text(encoding='utf-8'))
        self.draft = json.loads((HERE / 'example_draft.json').read_text(encoding='utf-8'))
        self.row = {'store': 'demo', 'sku': '001'}

    def put(self, name, obj):
        path = self.dir / name
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')
        return str(path)

    def run_command(self, command, row=None, data=None, options=None):
        result = handle(command, options or {}, self.row if row is None else row,
                        self.data if data is None else data)
        json.dumps(result, allow_nan=False)
        self.assertIn(result['status'], ('ok', 'preview', 'partial', 'blocked', 'pending', 'failed', 'skipped'))
        return result

    def test_registry_and_all_verbs_bad_input(self):
        self.assertEqual({v['id'] for v in COMMANDS.values()},
                         {'B01', 'B02', 'B03', 'B04', 'B05', 'C01', 'C02', 'C03', 'C04', 'C05', 'C06'})
        for command, meta in COMMANDS.items():
            with self.subTest(command=command):
                self.assertIn(meta['mode'], ('R', 'P', 'W'))
                self.assertEqual(len(command.split()), 2)
                self.assertTrue(meta['help'])
                self.assertTrue(all(not x.startswith('-') and '_' not in x for x in meta['options']))
                if not command.startswith('category '):
                    with self.assertRaises(ValueError):
                        handle(command, {}, {}, {})
                if meta['mode'] != 'W':
                    with self.assertRaises(ValueError):
                        handle(command, {'apply': True}, self.row, self.data)

    def test_resolve_all_ids_and_conflicts(self):
        for field, value in [('sku', '001'), ('offer_id', 'demo-a'), ('product_id', '00011')]:
            with self.subTest(field=field):
                out = self.run_command('product resolve', {'store': 'demo', field: value})
                self.assertEqual(out['sku'], '001')
                self.assertEqual(out['product_id'], '00011')
        self.assertEqual(self.run_command('product resolve', {'store': 'other', 'sku': '001'})['product_id'], '09999')
        out = self.run_command('product resolve', {**self.row, 'offer_id': 'demo-b'})
        self.assertEqual(out['missing_reasons'], ['identity_conflict'])
        for bad in [1, True, ['001'], ' 001', '00\n1']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_command('product resolve', {'store': 'demo', 'sku': bad})
        duplicate = copy.deepcopy(self.data)
        duplicate['products'].append(copy.deepcopy(duplicate['products'][0]))
        self.assertEqual(self.run_command('product resolve', data=duplicate)['missing_reasons'], ['ambiguous_identity'])
        # Row wins over global options and input order remains caller-controlled.
        rows = [{'store': 'demo', 'sku': '002'}, self.row]
        outputs = [self.run_command('product resolve', row=r, options={'sku': '003'}) for r in rows]
        self.assertEqual([r['sku'] for r in outputs], ['002', '001'])

    def test_list_visibility_pagination_empty_and_no_source(self):
        out = self.run_command('product list', {'store': 'demo', 'visibility': 'archived'})
        self.assertEqual([p['sku'] for p in out['items']], ['002'])
        out = self.run_command('product list', {'store': 'demo', 'limit': '1', 'max_pages': '1'})
        self.assertTrue(out['pagination']['truncated'])
        self.assertEqual(out['pagination']['next_cursor'], '1')
        self.assertEqual(self.run_command('product list', {'store': 'demo', 'cursor': '3'})['items'], [])
        self.assertEqual(self.run_command('product list', {'store': 'demo'}, {})['status'], 'blocked')
        for params in [{'limit': '0'}, {'max_pages': '-1'}, {'cursor': '999'}, {'limit': True}]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.run_command('product list', {'store': 'demo', **params})

    def test_show_toys_clothes_partial_and_fields(self):
        out = self.run_command('product show', {**self.row, 'fields': ['base,attrs', 'description,stocks']})
        self.assertEqual(out['status'], 'partial')
        self.assertEqual(out['fields']['description']['effective'], 'Synthetic toy description')
        self.assertEqual(out['fields']['description']['tags_23171'], ['toy'])
        shirt = self.run_command('product show', {'store': 'demo', 'sku': '003', 'fields': 'attrs,description,media'})
        self.assertEqual(shirt['status'], 'ok')
        self.assertEqual(shirt['fields']['attrs']['fabric'], 'cotton')
        self.assertNotIn('material', shirt['fields']['attrs'])
        with self.assertRaises(ValueError):
            self.run_command('product show', {**self.row, 'fields': 'secrets'})
        self.assertEqual(self.run_command('product show', data={})['status'], 'blocked')

    def test_categories_every_verb(self):
        tree = self.run_command('category tree', {'category_id': 'root', 'limit': '2'})
        self.assertEqual(len(tree['items']), 2)
        self.assertTrue(tree['pagination']['truncated'])
        search = self.run_command('category search', {'text': 'TOY', 'language': 'ru'})
        self.assertEqual(search['items'][0]['category_id'], 'toys')
        base = {'category_id': 'toys', 'type_id': 'toy', 'language': 'ru'}
        out = self.run_command('category attributes', base)
        self.assertTrue(out['items'][0]['required'])
        self.assertEqual(self.run_command('category values', {**base, 'attribute_id': 'color', 'text': 'blue'})['items'][0]['id'], 'blue')
        self.assertEqual(self.run_command('category values', {**base, 'attribute_id': 'size'})['status'], 'blocked')
        self.assertEqual(self.run_command('category attributes', {**base, 'type_id': 'shirt'})['status'], 'blocked')
        self.assertEqual(self.run_command('category tree', {}, {})['status'], 'blocked')
        with self.assertRaises(ValueError):
            self.run_command('category search', {})

    def test_rating_errors_sellability_and_no_autorepush(self):
        for action in ('rating', 'errors', 'sellability'):
            out = self.run_command('product ' + action)
            self.assertEqual(out['status'], 'ok')
            self.assertNotIn('request', out)
            self.assertEqual(out['reasons']['documents'], 'pending_review')
        self.assertEqual(self.run_command('product sellability', {**self.row, 'warehouse_id': 'absent'})['status'], 'partial')
        self.assertEqual(self.run_command('product rating', {'store': 'demo', 'sku': '002'})['status'], 'partial')

    def test_rename_preview_only_conflict_and_noop(self):
        row = {'store': 'demo', 'offer_id': 'demo-a', 'new_offer_id': 'demo-new'}
        out = self.run_command('product rename-offer', row)
        self.assertEqual(out['status'], 'preview')
        self.assertFalse(out['request']['executable'])
        self.assertEqual(self.run_command('product rename-offer', {**row, 'new_offer_id': 'demo-b'})['status'], 'blocked')
        self.assertEqual(self.run_command('product rename-offer', {**row, 'new_offer_id': 'demo-a'})['status'], 'skipped')
        with self.assertRaises(ValueError):
            self.run_command('product rename-offer', {**row, 'apply': True})

    def test_prepare_validate_fact_and_dictionary_gaps(self):
        path = self.put('draft.json', self.draft)
        for verb in ('prepare', 'validate'):
            out = self.run_command('listing ' + verb, {'store': 'demo', 'draft': path})
            self.assertTrue(out['valid'])
            self.assertFalse(out['external_fetch'])
        bad = copy.deepcopy(self.draft)
        bad['attrs']['color'] = 'S'  # A valid clothes value is not a toys value.
        bad['weight']['unit'] = 'kg'
        bad.pop('evidence')
        bad['source'] = {'competitor_reference': 'not_owner_facts'}
        bad['offer_id'] = 'demo-a'
        out = self.run_command('listing validate', {'store': 'demo', 'draft': self.put('bad.json', bad)})
        self.assertFalse(out['valid'])
        for reason in ('foreign_dictionary_value:color', 'missing_or_invalid_unit:weight',
                       'qualification_evidence_unavailable', 'source_facts_unavailable', 'duplicate_offer_id'):
            self.assertIn(reason, out['missing_reasons'])
        with self.assertRaises(ValueError):
            self.run_command('listing validate', {'store': 'demo', 'draft': str(self.dir / 'missing')})

    def test_create_borrow_and_stages(self):
        row = {'store': 'demo', 'draft': self.put('draft.json', self.draft), 'stage': 'single'}
        for verb in ('create', 'borrow'):
            with self.subTest(verb=verb):
                out = self.run_command('listing ' + verb, {**row, **({'source_sku': '001'} if verb == 'borrow' else {})})
                self.assertEqual(out['status'], 'preview')
                self.assertIsNone(out['task_id'])
                self.assertNotIn('stocks', out['request']['payload'])
                self.assertNotIn('source', out['request']['payload'])
                for key in ('before', 'after', 'impact', 'request'):
                    self.assertIn(key, out)
        for stage in ('canary', 'rest'):
            self.assertEqual(self.run_command('listing create', {**row, 'stage': stage})['status'], 'preview')
        data = copy.deepcopy(self.data)
        data.pop('canary_verifications')
        self.assertEqual(self.run_command('listing create', {**row, 'stage': 'rest'}, data)['status'], 'blocked')
        with self.assertRaises(ValueError):
            self.run_command('listing borrow', row)
        with self.assertRaises(ValueError):
            self.run_command('listing create', {**row, 'stage': 'auto'})
        bad = {**self.draft, 'stocks': {'quantity': 10}}
        self.assertEqual(self.run_command('listing create', {**row, 'draft': self.put('stock.json', bad)})['status'], 'blocked')

    def test_update_content_preservation_explicit_clear_full_drift(self):
        row = {**self.row, 'patch': self.put('patch.json', {'title': 'New  Toy'}), 'mode': 'attributes'}
        before = copy.deepcopy(self.data)
        out = self.run_command('listing update', row)
        self.assertEqual(out['status'], 'preview')
        self.assertEqual(out['after']['attrs'], self.data['products'][0]['attrs'])
        self.assertNotIn('stocks', out['request']['payload'])
        self.assertEqual(self.data, before)
        base = self.put('base.json', self.data['products'][0])
        self.assertEqual(self.run_command('listing update', {**row, 'mode': 'full', 'base_snapshot': base})['status'], 'preview')
        with self.assertRaises(ValueError):
            self.run_command('listing update', {**row, 'mode': 'full'})
        drifted = {**self.data['products'][0], 'version': 'v0'}
        self.assertEqual(self.run_command('listing update', {**row, 'base_snapshot': self.put('old.json', drifted)})['status'], 'blocked')
        clear = {**row, 'patch': self.put('clear.json', {'description': ''})}
        with self.assertRaises(ValueError):
            self.run_command('listing update', clear)
        self.assertEqual(self.run_command('listing update', {**clear, 'clear_fields': 'description'})['status'], 'preview')
        for payload in ({'stocks': {}}, {'title': 2}, {}, {'attrs': {'color': None}}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.run_command('listing update', {**row, 'patch': self.put('invalid.json', payload)})
        bad_attr = self.put('attrs.json', {'attrs': {'color': 'S'}})
        self.assertEqual(self.run_command('listing update', {**row, 'patch': bad_attr})['status'], 'blocked')
        self.assertEqual(self.run_command('listing update', {**row, 'patch': self.put('same.json', {'title': 'Toy'})})['status'], 'skipped')

    def test_archive_restore_relist_separate_requests(self):
        self.assertEqual(self.run_command('listing archive', {**self.row, 'reason': 'manual'})['request']['payload'],
                         {'visibility': 'archived', 'reason': 'manual'})
        self.assertEqual(self.run_command('listing restore', {'store': 'demo', 'sku': '002', 'reason': 'manual'})['status'], 'preview')
        self.assertEqual(self.run_command('listing restore', {**self.row, 'reason': 'manual'})['status'], 'skipped')
        row = {**self.row, 'reason': 'replacement', 'new_offer_id': 'demo-new', 'draft': self.put('draft.json', self.draft)}
        out = self.run_command('listing relist', row)
        self.assertEqual(out['status'], 'preview')
        self.assertEqual(out['request']['payload']['operation'], 'create_new_listing')
        self.assertEqual(out['impact']['old_product_unchanged']['sku'], '001')
        self.assertEqual(len(out['impact']['side_effects']), 1)
        for verb in ('archive', 'restore', 'relist'):
            with self.subTest(verb=verb), self.assertRaises(ValueError):
                self.run_command('listing ' + verb)

    def test_variant_inspect_merge_split_and_whole_card_guards(self):
        row = {'store': 'demo', 'members': '001,002', 'aspect': 'color', 'target_model': 'm-new'}
        self.assertEqual(len(self.run_command('variant inspect', row)['members']), 2)
        for verb in ('merge', 'split'):
            out = self.run_command('variant ' + verb, row)
            self.assertEqual(out['status'], 'preview')
            self.assertEqual(len(out['request']['payload']['members']), 2)
        data = copy.deepcopy(self.data)
        data['category_schemas'][0]['variant_rule']['attribute_9048_applicable'] = False
        self.assertEqual(self.run_command('variant merge', row, data)['missing_reasons'], ['attribute_9048_not_applicable'])
        data = copy.deepcopy(self.data)
        data['products_complete'] = False
        self.assertEqual(self.run_command('variant merge', row, data)['status'], 'blocked')
        data = copy.deepcopy(self.data)
        extra = copy.deepcopy(data['products'][0])
        extra['sku'], extra['offer_id'], extra['product_id'] = '004', 'extra', '00014'
        data['products'].append(extra)
        self.assertEqual(self.run_command('variant merge', row, data)['missing_reasons'], ['model_scope_not_fully_enumerated'])
        self.assertEqual(self.run_command('variant merge', {**row, 'members': '001,003'})['status'], 'blocked')
        with self.assertRaises(ValueError):
            self.run_command('variant merge', {**row, 'members': '001,001'})
        self.assertEqual(self.run_command('variant inspect', {**row, 'members': '001,999'})['status'], 'blocked')

    def test_verify_every_verb_delay_normalization_true_difference_rejection(self):
        expected = self.put('expected.json', {'title': 'New  Toy'})
        row = {**self.row, 'task_id': 'task-a', 'expected': expected}
        for verb in ('status', 'verify', 'diff'):
            delayed = self.run_command('listing ' + verb, {**row, 'timeout': '10'})
            self.assertEqual(delayed['status'], 'pending')
            self.assertEqual(delayed['effect_state'], 'pending_effect')
            done = self.run_command('listing ' + verb, {**row, 'timeout': '30'})
            self.assertEqual(done['status'], 'ok')
            self.assertEqual(done['effect_state'], 'normalized')
            self.assertEqual(done['normalizations'][0]['expected'], 'New  Toy')
            self.assertEqual(done['normalizations'][0]['actual'], 'New Toy')
        self.assertEqual(self.run_command('listing status', {**self.row, 'task_id': 'task-a'})['status'], 'pending')
        rejected = self.run_command('listing verify', {'store': 'demo', 'sku': '002', 'task_id': 'task-a', 'expected': expected})
        self.assertEqual(rejected['status'], 'failed')
        data = copy.deepcopy(self.data)
        data['listing_tasks'][0]['items'][0]['state'] = 'completed'
        data['listing_observations'][-1]['actual']['title'] = 'new toy!'  # Case and punctuation are not normalization.
        out = self.run_command('listing verify', row, data)
        self.assertEqual(out['status'], 'partial')
        self.assertEqual(out['effect_state'], 'actual_difference')
        self.assertEqual(out['normalizations'], [])
        with self.assertRaises(ValueError):
            self.run_command('listing verify', {**row, 'interval': '0'})
        self.assertEqual(self.run_command('listing verify', row, {})['status'], 'pending')
        # Multi-item task without identifiers must not silently select one.
        self.assertEqual(self.run_command('listing status', {'store': 'demo', 'task_id': 'task-a'})['status'], 'blocked')

    def test_plan_end_to_end_preview_delay_and_effect(self):
        row = {**self.row, 'mode': 'attributes', 'patch': self.put('patch.json', {'title': 'New  Toy'})}
        plan = self.run_command('listing update', row)
        path = self.put('plan.json', {'status': 'preview', 'command': 'listing update', 'items': [plan]})
        delayed = self.run_command('listing verify', {**self.row, 'task_id': 'task-a', 'plan': path, 'timeout': '10'})
        self.assertEqual(delayed['status'], 'pending')
        done = self.run_command('listing verify', {**self.row, 'task_id': 'task-a', 'plan': path, 'timeout': '30'})
        self.assertEqual(done['status'], 'ok')
        self.assertNotIn('observed_at', done['expected'])
        self.assertEqual(self.run_command('listing verify', {'store': 'other', 'sku': '001', 'plan': path})['status'], 'blocked')

    def test_no_network_or_mutation_on_w_apply_preview(self):
        row = {**self.row, 'mode': 'attributes', 'patch': self.put('patch.json', {'title': 'Preview'}),
               'apply': True, 'simulate': True}
        before = copy.deepcopy(self.data)
        with patch('socket.socket', side_effect=AssertionError('network forbidden')):
            out = self.run_command('listing update', row)
        self.assertEqual(out['status'], 'preview')  # safety alone may simulate; catalog never executes.
        self.assertEqual(self.data, before)


if __name__ == '__main__':
    unittest.main()
