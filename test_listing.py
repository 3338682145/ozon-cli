"""Offline synthetic listing tests; no Gateway or live transport is instantiated."""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import listing as m

A = 'https://cdn.ozon.ru/a.jpg'
B = 'https://cdn.ozon.ru/b.jpg'
C = 'https://cdn.ozon.ru/c.jpg'


class Fake:
    store = 'synthetic'

    def __init__(self):
        self.product = {'id': 42, 'offer_id': 'SYNTH-1', 'is_archived': False,
                        'name': 'Previous product', 'price': '99.00',
                        'currency_code': 'RUB', 'vat': '0.2',
                        'description_category_id': 9, 'type_id': 19}
        self.details = {'id': 42, 'offer_id': 'SYNTH-1', 'weight': 90,
                        'width': 9, 'height': 19, 'depth': 29,
                        'dimension_unit': 'mm', 'weight_unit': 'g',
                        'attributes': []}
        self.photos = {'product_id': 42, 'primary_photo': [A], 'photo': [A, B],
                       'color_photo': [], 'errors': []}
        self.task = {'result': {'items': [{'offer_id': 'SYNTH-1', 'product_id': 42,
                                          'status': 'imported', 'errors': []}], 'total': 1}}
        self.calls = []
        self.descriptions = []
        self.lock = threading.Lock()

    def describe(self, op):
        with self.lock:
            self.descriptions.append(op)
        return {'operation_id': op}

    def call(self, op, params):
        with self.lock:
            self.calls.append((op, copy.deepcopy(params)))
        if op == m.INFO:
            return {'items': [] if self.product is None else [copy.deepcopy(self.product)]}
        if op == m.ATTRIBUTES:
            return {'result': [copy.deepcopy(self.details)]}
        if op == m.PICTURES:
            return {'items': [copy.deepcopy(self.photos)]}
        if op == m.TASK:
            return copy.deepcopy(self.task)
        raise AssertionError('write attempted')

    def submit(self, *_):
        raise AssertionError('module must never submit')


class ListingTests(unittest.TestCase):
    def setUp(self):
        # contracts is independently developed; isolate its boundary, not transport.
        self.contracts = patch.object(m, '_require', side_effect=lambda g, op: g.describe(op))
        self.contracts.start()
        self.addCleanup(self.contracts.stop)
        self.g = Fake()
        self.opts = {'offer': 'SYNTH-1', 'name': 'Synthetic product', 'price': '123.45',
                     'currency': 'RUB', 'category_id': '10', 'type_id': '20',
                     'weight': '100', 'width': '10', 'height': '20', 'depth': '30',
                     'vat': '0.2', 'image': [A, B]}

    def test_create_requires_absence_and_full_fields(self):
        with self.assertRaisesRegex(ValueError, '^Listing request rejected$'):
            m.prepare(self.g, 'listing create', self.opts)
        self.g.product = None
        plan = m.prepare(self.g, 'listing create', self.opts)
        self.assertEqual(plan['op'], m.IMPORT)
        self.assertIsNone(plan['before'])
        self.assertEqual(plan['params']['items'][0]['description_category_id'], 10)
        self.assertEqual(plan['params']['items'][0]['dimension_unit'], 'mm')
        self.assertEqual(plan['params']['items'][0]['images'], [B])
        json.dumps(plan, allow_nan=False)

    def test_update_reads_exact_offer(self):
        plan = m.prepare(self.g, 'listing update', self.opts)
        self.assertEqual(self.g.calls, [
            (m.INFO, {'offer_id': ['SYNTH-1']}),
            (m.ATTRIBUTES, {'filter': {'product_id': ['42']}, 'limit': 1}),
            (m.PICTURES, {'product_id': ['42']})])
        self.assertEqual(plan['before']['id'], 42)
        self.g.product['offer_id'] = 'OTHER'
        with self.assertRaises(ValueError):
            m.prepare(self.g, 'listing update', self.opts)

    def test_update_before_binds_split_values_and_detects_changes(self):
        self.g.product['weight'] = 999  # Info is not authoritative for dimensions.
        first = m.prepare(self.g, 'listing update', self.opts)
        self.assertEqual(first['before']['weight'], 90)
        self.assertEqual(first['before']['name'], 'Previous product')
        self.assertEqual(first['before']['price'], '99.00')
        self.assertEqual(first['before']['images'], [A, B])
        self.assertNotIn('attributes', first['before'])  # Not being overwritten.
        self.g.details['weight'] = 91
        second = m.prepare(self.g, 'listing update', self.opts)
        self.assertEqual(first['target'], 'listing:offer:SYNTH-1')
        self.assertEqual(first['target'], second['target'])
        self.assertEqual(first['params'], second['params'])
        self.assertNotEqual(first['before'], second['before'])
        self.g.photos['primary_photo'] = [B]
        self.g.photos['photo'] = [B, A]
        third = m.prepare(self.g, 'listing update', self.opts)
        self.assertNotEqual(second['before'], third['before'])

    def test_update_before_binds_attribute_values_not_only_ids(self):
        attrs = [{'id': 10, 'values': [{'value': 'Requested'}]}]
        self.g.details['attributes'] = [{'id': 10, 'values': [{'value': 'Old'}]}]
        with tempfile.TemporaryDirectory(prefix='listing-test-') as directory:
            path = Path(directory) / 'attrs.json'
            path.write_text(json.dumps(attrs), encoding='utf-8')
            opts = dict(self.opts, attributes_file=str(path))
            first = m.prepare(self.g, 'listing update', opts)
            self.g.details['attributes'][0]['values'][0]['value'] = 'Changed'
            second = m.prepare(self.g, 'listing update', opts)
        self.assertEqual(first['params'], second['params'])
        self.assertEqual(first['target'], second['target'])
        self.assertNotEqual(first['before'], second['before'])
        self.assertEqual(first['before']['attributes'][0]['values'], [{'value': 'Old'}])

    def test_update_prepare_rejects_missing_or_wrong_split_evidence(self):
        original = copy.deepcopy(self.g.details)
        variants = [dict(original, id=99), dict(original, offer_id='OTHER')]
        missing = dict(original)
        del missing['height']
        variants.append(missing)
        for details in variants:
            with self.subTest(details=details):
                self.g.details = details
                self.g.product['height'] = 19  # Must not mask missing details.
                with self.assertRaisesRegex(ValueError, '^Listing request rejected$'):
                    m.prepare(self.g, 'listing update', self.opts)
        self.g.details = original
        del self.g.product['price']
        with self.assertRaises(ValueError):
            m.prepare(self.g, 'listing update', self.opts)

    def test_top_level_error_markers_reject_all_write_receipts_before_reads(self):
        cases = [('listing update', self.opts, {'result': {'task_id': 7}}),
                 ('listing archive', {'product_id': '42'}, {'result': True}),
                 ('listing restore', {'product_id': '42'}, {'result': True}),
                 ('image replace', {'offer': 'SYNTH-1', 'image': A}, {'task_id': 7})]
        for command, opts, receipt in cases:
            plan = m.prepare(self.g, command, opts)
            for key in ('error', 'errors', '_raw'):
                for value in (None, [], {}, '', 'synthetic secret'):
                    with self.subTest(command=command, key=key, value=value):
                        self.g.calls.clear()
                        self.assertFalse(m.verify(self.g, plan, dict(receipt, **{key: value})))
                        self.assertEqual(self.g.calls, [])
        self.g.product = None
        plan = m.prepare(self.g, 'listing create', self.opts)
        for key in ('error', 'errors', '_raw'):
            self.g.calls.clear()
            self.assertFalse(m.verify(self.g, plan, {'result': {'task_id': 7}, key: []}))
            self.assertEqual(self.g.calls, [])

    def test_top_level_error_markers_reject_read_evidence(self):
        original_call = self.g.call
        for endpoint in (m.INFO, m.ATTRIBUTES, m.PICTURES):
            for key in ('error', 'errors', '_raw'):
                def contaminated(op, params):
                    result = original_call(op, params)
                    if op == endpoint:
                        result[key] = []
                    return result
                with self.subTest(endpoint=endpoint, key=key), patch.object(
                        self.g, 'call', side_effect=contaminated):
                    with self.assertRaisesRegex(ValueError, '^Listing request rejected$'):
                        m.prepare(self.g, 'listing update', self.opts)
        plan = m.prepare(self.g, 'listing update', self.opts)
        self.install_import(plan)
        for endpoint in (m.TASK, m.INFO, m.ATTRIBUTES, m.PICTURES):
            for key in ('error', 'errors', '_raw'):
                def contaminated(op, params):
                    result = original_call(op, params)
                    if op == endpoint:
                        result[key] = 'synthetic secret'
                    return result
                with self.subTest(endpoint=endpoint, key=key), patch.object(
                        self.g, 'call', side_effect=contaminated):
                    self.assertFalse(m.verify(self.g, plan, {'result': {'task_id': 7}}))

    def test_missing_and_unknown_options_rejected_before_read(self):
        for opts in ({'offer': 'SYNTH-1'}, dict(self.opts, store='other'),
                     dict(self.opts, body='{}'), dict(self.opts, product_id='42')):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                m.prepare(self.g, 'listing update', opts)
        self.assertEqual(self.g.calls, [])

    def test_invalid_fields(self):
        for key, values in {'price': ['0', '-1', 'NaN', '1e2', True],
                            'currency': ['rub', 'XXX'], 'weight': ['0', '-1', '1.2'],
                            'vat': ['1', '0.19'], 'name': ['', 'bad\nname'],
                            'image': [[], [A, A], ['http://cdn.ozon.ru/a']]}.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    m.prepare(self.g, 'listing update', dict(self.opts, **{key: value}))
        self.assertEqual(self.g.calls, [])

    def test_archive_restore_same_target_and_identity(self):
        update = m.prepare(self.g, 'listing update', self.opts)
        for command, op in [('listing archive', m.ARCHIVE), ('listing restore', m.RESTORE)]:
            plan = m.prepare(self.g, command, {'product_id': '42'})
            self.assertEqual(plan['target'], update['target'])
            self.assertEqual(plan['op'], op)
            self.assertEqual(plan['params'], {'product_id': [42]})
            self.g.product['is_archived'] = command == 'listing archive'
            self.assertTrue(m.verify(self.g, plan, {'result': True}))
            self.assertFalse(m.verify(self.g, plan, {'result': 1}))
            self.g.product['offer_id'] = 'WRONG'
            self.assertFalse(m.verify(self.g, plan, {'result': True}))
            self.g.product['offer_id'] = 'SYNTH-1'
        self.g.product['id'] = 99
        with self.assertRaises(ValueError):
            m.prepare(self.g, 'listing archive', {'product_id': '42'})

    def test_image_main_preserves_every_image(self):
        opts = {'offer': 'SYNTH-1', 'image': B}
        plan = m.prepare(self.g, 'image main', opts)
        self.assertEqual(plan['params']['items'][0],
                         {'offer_id': 'SYNTH-1', 'primary_image': B, 'images': [A]})
        self.assertEqual(opts['image'], B)
        with self.assertRaises(ValueError):
            m.prepare(self.g, 'image main', {'offer': 'SYNTH-1', 'image': C})

    def test_reorder_no_implicit_removal_replace_explicit(self):
        with self.assertRaises(ValueError):
            m.prepare(self.g, 'image reorder', {'offer': 'SYNTH-1', 'image': [B]})
        plan = m.prepare(self.g, 'image reorder', {'offer': 'SYNTH-1', 'image': [B, A]})
        self.assertEqual(plan['expected']['images'], [B, A])
        replacement = m.prepare(self.g, 'image replace', {'offer': 'SYNTH-1', 'image': [C]})
        self.assertEqual(replacement['expected']['images'], [C])
        self.g.photos['color_photo'] = [C]
        plan = m.prepare(self.g, 'image main', {'offer': 'SYNTH-1', 'image': B})
        self.assertEqual(plan['params']['items'][0]['color_image'], C)

    def test_unsafe_urls(self):
        urls = ['https://localhost/a', 'https://127.0.0.1/a', 'https://[::1]/a',
                'https://x.internal/a', 'https://user:password@cdn.ozon.ru/a',
                'https://cdn.ozon.ru:444/a', 'https://cdn.ozon.ru/a#fragment',
                'https://cdn.ozon.ru\\@evil.com/a', 'file:///tmp/picture',
                'https://x.test/a', 'https://cdn.ozon.ru/a\n']
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                m.prepare(self.g, 'image replace', {'offer': 'SYNTH-1', 'image': url})

    def test_status_and_image_reads(self):
        self.assertEqual(m.read(self.g, 'listing status', {'task_id': '7'}), self.g.task)
        images = m.read(self.g, 'image list', {'offer': 'SYNTH-1'})
        self.assertEqual(images['images'], [A, B])
        for command, opts in [('listing status', {'task_id': '0'}),
                              ('image list', {'offer': 'SYNTH-1', 'store': 'other'}),
                              ('unknown command', {})]:
            with self.assertRaises(ValueError):
                m.read(self.g, command, opts)

    def install_import(self, plan):
        item = copy.deepcopy(plan['expected'])
        self.g.product = {'id': 42, 'is_archived': False, **{
            key: item[key] for key in ('offer_id', 'price', 'currency_code', 'vat',
                                       'name', 'type_id', 'description_category_id')}}
        self.g.details = {'id': 42, 'offer_id': item['offer_id'], **{
            key: item[key] for key in ('depth', 'height', 'width', 'dimension_unit',
                                       'weight', 'weight_unit', 'attributes') if key in item}}

    def test_task_is_not_success_and_missing_evidence_is_false(self):
        plan = m.prepare(self.g, 'listing update', self.opts)
        receipt = {'result': {'task_id': 7}}
        self.assertFalse(m.verify(self.g, plan, receipt))
        self.install_import(plan)
        self.assertTrue(m.verify(self.g, plan, receipt))
        self.g.task['result']['items'][0]['status'] = 'pending'
        self.assertFalse(m.verify(self.g, plan, receipt))
        self.g.task['result']['items'][0]['status'] = 'imported'
        self.g.details['weight'] = 101
        self.assertFalse(m.verify(self.g, plan, receipt))
        self.g.details['weight'] = 100
        self.g.product['id'] = 43
        self.assertFalse(m.verify(self.g, plan, receipt))
        self.assertFalse(m.verify(self.g, plan, {}))

    def test_split_import_shapes_and_single_read_counts(self):
        for command in ('listing create', 'listing update'):
            with self.subTest(command=command):
                self.g = Fake()
                if command == 'listing create':
                    self.g.product = None
                plan = m.prepare(self.g, command, self.opts)
                self.install_import(plan)
                self.g.calls.clear()
                self.assertTrue(m.verify(self.g, plan, {'result': {'task_id': 7}}))
                self.assertEqual(self.g.calls, [
                    (m.TASK, {'task_id': 7}),
                    (m.INFO, {'offer_id': ['SYNTH-1']}),
                    (m.ATTRIBUTES, {'filter': {'product_id': ['42']}, 'limit': 1}),
                    (m.PICTURES, {'product_id': ['42']})])
                self.assertNotIn('weight', self.g.product)
                self.assertNotIn('price', self.g.details)

    def test_only_matching_pending_task_may_wait_and_verify_defaults_to_one_read(self):
        plan = m.prepare(self.g, 'image replace', {'offer': 'SYNTH-1', 'image': [A, B]})
        receipt = {'task_id': 7}
        self.g.task['result']['items'][0]['status'] = 'pending'
        self.g.calls.clear()
        self.assertIs(m.verify(self.g, plan, receipt), False)
        self.assertEqual(self.g.calls, [(m.TASK, receipt)])
        for change in ({'status': 'skipped'}, {'status': 'processing'}, {'offer_id': 'other'},
                       {'product_id': 43}, {'product_id': None}, {'errors': [{'code': 'failed'}]},
                       {'error': 'failed'}, {'success': False}, {'task_id': 8}):
            with self.subTest(change=change):
                task = copy.deepcopy(self.g.task)
                task['result']['items'][0].update(change)
                delays = []
                with patch.object(self.g, 'call', return_value=task) as call:
                    self.assertIs(m.verify(self.g, plan, receipt, wait=delays.append), False)
                    call.assert_called_once_with(m.TASK, receipt)
                self.assertEqual(delays, [])

    def test_pending_create_cannot_change_assigned_identity_or_use_conflicting_receipts(self):
        self.g.product = None
        plan = m.prepare(self.g, 'listing create', self.opts)
        self.install_import(plan)
        receipt = {'result': {'task_id': 7}}
        for bad in (dict(receipt, task_id=6), {'result': {'task_id': 7, 'error': 'bad'}}):
            self.g.calls.clear()
            self.assertFalse(m.verify(self.g, plan, bad))
            self.assertEqual(self.g.calls, [])
        self.g.task['result']['items'][0].update(status='pending', product_id=43)
        def complete(_):
            self.g.task['result']['items'][0].update(status='imported', product_id=42)
        self.assertFalse(m.verify(self.g, plan, receipt, wait=complete))
        self.assertEqual(self.g.calls, [(m.TASK, {'task_id': 7})] * 2)

    def test_details_identity_and_missing_evidence_fail_closed(self):
        plan = m.prepare(self.g, 'listing update', self.opts)
        receipt = {'result': {'task_id': 7}}
        self.install_import(plan)
        good = copy.deepcopy(self.g.details)
        variants = [dict(good, id=99), dict(good, offer_id='OTHER'),
                    dict(good, weight=101), dict(good, dimension_unit='cm'),
                    dict(good, weight_unit='kg')]
        missing = dict(good)
        del missing['height']
        variants.append(missing)
        for details in variants:
            with self.subTest(details=details):
                self.g.details = details
                # Info must not supply fallback evidence or mask a wrong identity.
                self.g.product.update(good)
                self.assertFalse(m.verify(self.g, plan, receipt))
        self.g.details = good
        original_call = self.g.call
        for response in ({'result': []}, {'result': [good, good]},
                         {'result': {'items': [good]}}, {'items': [good]}):
            with self.subTest(response=response), patch.object(
                    self.g, 'call', side_effect=lambda op, params: response
                    if op == m.ATTRIBUTES else original_call(op, params)):
                self.assertFalse(m.verify(self.g, plan, receipt))
        with patch.object(self.g, 'call', side_effect=RuntimeError('synthetic secret')):
            self.assertFalse(m.verify(self.g, plan, receipt))

    def test_submitted_attributes_only_id_and_values(self):
        attrs = [{'id': 10, 'complex_id': 0, 'values': [{'value': 'Synthetic'}]},
                 {'id': 20, 'values': [{'dictionary_value_id': 77}]}]
        with tempfile.TemporaryDirectory(prefix='listing-test-') as directory:
            path = Path(directory) / 'attrs.json'
            path.write_text(json.dumps(attrs), encoding='utf-8')
            plan = m.prepare(self.g, 'listing update',
                             dict(self.opts, attributes_file=str(path)))
        self.install_import(plan)
        receipt = {'result': {'task_id': 7}}
        actual = [
            {'id': 999, 'values': [{'value': 'Unrelated default'}]},
            {'id': 20, 'values': [{'dictionary_value_id': 77, 'value': 'Display label'}]},
            {'id': 10, 'values': [{'value': 'Synthetic', 'dictionary_value_id': 0}]}]
        self.g.details['attributes'] = actual
        self.assertTrue(m.verify(self.g, plan, receipt))
        for bad in (actual[:2], actual + [actual[-1]],
                    [actual[0], actual[1], {'id': 10, 'values': [{'value': 'Wrong'}]}],
                    [actual[0], actual[2], {'id': 20, 'values': [{'dictionary_value_id': 78}]}],
                    [actual[0], actual[1], {'id': 10, 'values': []}]):
            with self.subTest(bad=bad):
                self.g.details['attributes'] = bad
                self.assertFalse(m.verify(self.g, plan, receipt))

    def test_image_verification_requires_completed_task_and_exact_order(self):
        plan = m.prepare(self.g, 'image reorder', {'offer': 'SYNTH-1', 'image': [B, A]})
        self.assertFalse(m.verify(self.g, plan, {'task_id': 7}))
        self.g.photos['primary_photo'] = [B]
        self.g.photos['photo'] = [B, A]
        self.assertTrue(m.verify(self.g, plan, {'task_id': 7}))
        self.g.task['result']['items'][0]['status'] = 'pending'
        self.assertFalse(m.verify(self.g, plan, {'task_id': 7}))
        self.assertFalse(m.verify(self.g, plan, {}))

    def test_attributes_are_bounded_and_not_raw_requests(self):
        with tempfile.TemporaryDirectory(prefix='listing-test-') as directory:
            path = Path(directory) / 'attrs.json'
            attrs = [{'id': 10, 'complex_id': 0, 'values': [{'value': 'Synthetic'}]}]
            path.write_text(json.dumps(attrs), encoding='utf-8')
            opts = dict(self.opts, attributes_file=str(path))
            self.assertEqual(m.prepare(self.g, 'listing update', opts)['expected']['attributes'], attrs)
            for value in ['{"items":[]}', '[{"id":10,"values":[{"url":"secret"}]}]',
                          '[{"id":10,"id":11,"values":[]}]']:
                path.write_text(value, encoding='utf-8')
                with self.assertRaises(ValueError):
                    m.prepare(self.g, 'listing update', opts)
            path.write_text('private synthetic marker', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '^Listing request rejected$'):
                m.prepare(self.g, 'listing update', opts)

    def test_contract_failure_and_transport_errors_are_sanitized(self):
        with patch.object(self.g, 'call', side_effect=RuntimeError('synthetic secret')):
            with self.assertRaisesRegex(ValueError, '^Listing request rejected$'):
                m.read(self.g, 'listing status', {'task_id': '7'})
        with patch.object(m, '_require', side_effect=ValueError('description private')):
            with self.assertRaisesRegex(ValueError, '^Listing request rejected$'):
                m.prepare(self.g, 'listing update', self.opts)

    def test_reentry_and_concurrency_have_exact_read_counts(self):
        original = copy.deepcopy(self.opts)
        with ThreadPoolExecutor(max_workers=4) as pool:
            plans = list(pool.map(lambda _: m.prepare(self.g, 'listing update', self.opts), range(12)))
        self.assertEqual(self.opts, original)
        self.assertTrue(all(plan == plans[0] for plan in plans))
        self.assertEqual(len(self.g.calls), 36)
        for op in (m.INFO, m.ATTRIBUTES, m.PICTURES):
            self.assertEqual(sum(called == op for called, _ in self.g.calls), 12)
        self.assertEqual(len(self.g.descriptions), 48)
        plans[0]['params']['items'][0]['images'].append(C)
        self.assertEqual(plans[1]['params']['items'][0]['images'], [B])


if __name__ == '__main__':
    unittest.main()
