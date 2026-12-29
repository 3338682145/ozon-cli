"""Synthetic unittest coverage only; no network, credentials, or gateway imports."""
from copy import deepcopy
from datetime import datetime
import json
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import business as b


class SyntheticGateway:
    def __init__(self, responses=(), handler=None):
        self.responses = list(responses)
        self.handler = handler
        self.calls = []

    def call(self, op, params):
        self.calls.append((op, deepcopy(params)))
        if self.handler:
            response = self.handler(op, params)
        else:
            if not self.responses:
                raise AssertionError('Unexpected synthetic call')
            response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return deepcopy(response)


def product(pid=1, offer='000123', sku=101):
    return {'id': pid, 'offer_id': offer, 'sources': [{'sku': sku}], 'images': ['image']}


def posting_page(number='p1', cursor='', more=False, wrapped=False):
    body = {'postings': [{'posting_number': number}], 'cursor': cursor, 'has_next': more}
    return {'result': body} if wrapped else body


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.clock = patch.object(b, '_now', return_value=datetime(
            2025, 5, 20, 12, 30, tzinfo=ZoneInfo('Europe/Moscow')))
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def assert_shape(self, result):
        self.assertEqual(set(result), {'items', 'complete', 'errors', 'meta'})
        self.assertIs(type(result['complete']), bool)
        self.assertIsInstance(result['items'], list)
        self.assertIsInstance(result['errors'], list)
        self.assertIsInstance(result['meta'], dict)

    def test_basic_identifiers_and_leading_zero_offer(self):
        for key, value, field in [('offer', '000123', 'offer_id'),
                                  ('sku', '00101', 'sku'),
                                  ('product_id', '0001', 'product_id')]:
            with self.subTest(key=key):
                g = SyntheticGateway([{'items': [product()]}])
                result = b.run(g, 'product get', {'ids': [{key: value}]})
                self.assert_shape(result)
                self.assertTrue(result['complete'])
                self.assertEqual(result['items'][0]['offer_id'], '000123')
                self.assertEqual(result['items'][0]['sources'][0]['sku'], 101)
                self.assertEqual(g.calls, [(b.OPS['product'], {field: [value]})])

    def test_no_coercion_of_offer(self):
        g = SyntheticGateway([{'items': [product(offer='123')]}])
        result = b.run(g, 'product get', {'ids': [{'offer': '000123'}]})
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'], [])

    def test_duplicate_input_one_request(self):
        g = SyntheticGateway([{'items': [product()]}])
        ids = [{'sku': '101'}, {'sku': '00101'}, {'sku': '101'}]
        result = b.run(g, 'product get', {'ids': ids})
        self.assertTrue(result['complete'])
        self.assertEqual(result['meta']['requested'], 1)
        self.assertEqual(len(g.calls), 1)
        self.assertEqual(g.calls[0][1], {'sku': ['101']})

    def test_mixed_ids_deduplicate_resolved_product(self):
        g = SyntheticGateway([{'items': [product()]}] * 3)
        result = b.run(g, 'product get', {'ids': [
            {'sku': '101'}, {'offer': '000123'}, {'product_id': '1'}]})
        self.assertTrue(result['complete'])
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(len(g.calls), 3)

    def test_batch_real_identifiers(self):
        def handler(op, params):
            self.assertEqual(op, b.OPS['product'])
            self.assertEqual(set(params), {'product_id'})
            return {'items': [product(int(p), str(p), int(p) + 1000) for p in params['product_id']]}
        g = SyntheticGateway(handler=handler)
        result = b.run(g, 'product get', {'ids': [{'product_id': str(i)} for i in range(1, 206)]})
        self.assertTrue(result['complete'])
        self.assertEqual(len(result['items']), 205)
        self.assertEqual([len(p['product_id']) for _, p in g.calls], [100, 100, 5])

    def test_ambiguity_not_arbitrary_selection(self):
        g = SyntheticGateway([{'items': [product(), product(2)]}])
        result = b.run(g, 'product get', {'ids': [{'offer': '000123'}]})
        self.assertFalse(result['complete'])
        self.assertIn('Ambiguous product match', result['errors'])
        self.assertEqual(result['items'], [])

    def test_missing_product_partial(self):
        g = SyntheticGateway([{'items': [product()]}])
        result = b.run(g, 'product get', {'ids': [{'product_id': '1'}, {'product_id': '2'}]})
        self.assertFalse(result['complete'])
        self.assertEqual(len(result['items']), 1)

    def test_missing_images_full_is_partial(self):
        row = product()
        del row['images']
        g = SyntheticGateway([{'items': [row]}])
        result = b.run(g, 'product get', {'ids': [{'product_id': '1'}], 'include': ['images']})
        self.assertFalse(result['complete'])
        self.assertIn('Requested product images missing', result['errors'])
        self.assertEqual(len(g.calls), 1)

    def test_full_joins_all_details_using_product_ids(self):
        g = SyntheticGateway([
            {'items': [product()]},
            {'result': [{'id': 1, 'attributes': []}], 'last_id': 'unused', 'total': 1},
            {'items': [{'product_id': 1, 'price': {'price': '10'}}], 'cursor': ''},
            {'items': [{'product_id': 1, 'stocks': []}], 'cursor': ''},
        ])
        result = b.run(g, 'product get', {'ids': [{'offer': '000123'}], 'full': True})
        self.assertTrue(result['complete'])
        self.assertEqual(result['meta']['include'], ['attributes', 'images', 'price', 'stock'])
        self.assertEqual(set(result['items'][0]),
                         {'id', 'offer_id', 'sources', 'images', 'attributes', 'price', 'stock'})
        self.assertEqual([op for op, _ in g.calls], [b.OPS[k] for k in ('product', 'attributes', 'price', 'stock')])
        self.assertEqual(g.calls[1][1]['last_id'], '')
        self.assertEqual(g.calls[2][1]['cursor'], '')
        self.assertEqual(g.calls[3][1]['cursor'], '')
        for _, params in g.calls[1:]:
            self.assertEqual(params['filter'], {'product_id': ['1']})

    def test_price_and_stock_independent(self):
        for command, kind, row in [
            ('price get', 'price', {'product_id': 1, 'price': {'price': '2.0'}}),
            ('stock get', 'stock', {'product_id': 1, 'stocks': []}),
        ]:
            with self.subTest(command=command):
                g = SyntheticGateway([{'items': [product()]}, {'items': [row], 'cursor': ''}])
                result = b.run(g, command, {'ids': [{'sku': '101'}]})
                self.assertTrue(result['complete'])
                self.assertEqual([op for op, _ in g.calls], [b.OPS['product'], b.OPS[kind]])
                self.assertEqual(result['items'][0][kind], row)

    def test_detail_offer_must_match_exactly_when_present(self):
        for offer in ('1', '001 ', 1, None, ''):
            with self.subTest(offer=offer):
                base = product(offer='001')
                g = SyntheticGateway([
                    {'items': [base]},
                    {'result': [{'id': 1, 'offer_id': offer, 'attributes': []}]},
                    {'items': [{'product_id': 1, 'offer_id': offer, 'price': {'price': '1'}}]},
                    {'items': [{'product_id': 1, 'offer_id': offer, 'stocks': []}]},
                ])
                result = b.run(g, 'product get', {'ids': [{'sku': '101'}], 'full': True})
                self.assertFalse(result['complete'])
                self.assertTrue(result['errors'])
                self.assertEqual(result['items'], [base])

    def test_conflicting_detail_does_not_hide_valid_later_page(self):
        correct = {'product_id': 1, 'offer_id': '001', 'stocks': []}
        g = SyntheticGateway([
            {'items': [product(offer='001')]},
            {'items': [dict(correct, offer_id='1')], 'cursor': 'next', 'has_next': True},
            {'items': [correct], 'has_next': False},
        ])
        result = b.run(g, 'stock get', {'ids': [{'offer': '001'}]})
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'][0]['stock'], correct)
        self.assertEqual(g.calls[-1][1]['cursor'], 'next')

    def test_missing_details_not_success(self):
        g = SyntheticGateway([{'items': [product()]}, {'items': [], 'cursor': ''}])
        result = b.run(g, 'price get', {'ids': [{'product_id': '1'}]})
        self.assertFalse(result['complete'])
        self.assertNotIn('price', result['items'][0])

    def test_base_price_is_separate_from_optional_price_details(self):
        for command, extra in [
            ('product get', {}),
            ('product get', {'include': ['price']}),
            ('product get', {'full': True}),
            ('price get', {}),
        ]:
            for missing in (False, True):
                with self.subTest(command=command, extra=extra, missing=missing):
                    base = product()
                    base['price'] = '10.00'
                    detail = {'product_id': 1, 'price': {'price': '9.00'}}
                    requested = command == 'price get' or bool(extra)
                    responses = [{'items': [base]}]
                    if extra.get('full'):
                        responses.append({'result': [{'id': 1, 'attributes': []}]})
                    if requested:
                        responses.append({'items': [] if missing else [detail], 'cursor': ''})
                    if extra.get('full'):
                        responses.append({'items': [{'product_id': 1, 'stocks': []}], 'cursor': ''})
                    g = SyntheticGateway(responses)
                    result = b.run(g, command, {'ids': [{'product_id': '1'}], **extra})
                    item = result['items'][0]
                    self.assertEqual(item['base_price'], '10.00')
                    self.assertEqual(result['complete'], not (requested and missing))
                    if requested and not missing:
                        self.assertEqual(item['price'], detail)
                        self.assertIsInstance(item['price'], dict)
                    else:
                        self.assertNotIn('price', item)
                    if requested and missing:
                        self.assertIn('Requested product detail missing', result['errors'])
                    self.assertEqual(len(g.calls), len(responses))

    def test_detail_pagination_and_matching(self):
        g = SyntheticGateway([
            {'items': [product(), product(2, '02', 102)]},
            {'items': [{'product_id': 1, 'stocks': []}], 'cursor': 'next'},
            {'items': [{'product_id': 2, 'stocks': []}], 'cursor': ''},
        ])
        result = b.run(g, 'stock get', {'ids': [{'product_id': '1'}, {'product_id': '2'}]})
        self.assertTrue(result['complete'])
        self.assertEqual(g.calls[2][1]['cursor'], 'next')
        self.assertEqual(len(g.calls), 3)

    def test_repeated_detail_cursor_stops(self):
        g = SyntheticGateway([
            {'items': [product(), product(2, '02', 102), product(3, '03', 103)]},
            {'items': [{'product_id': 1, 'stocks': []}], 'cursor': 'x'},
            {'items': [{'product_id': 2, 'stocks': []}], 'cursor': 'x'},
        ])
        result = b.run(g, 'stock get', {'ids': [
            {'product_id': '1'}, {'product_id': '2'}, {'product_id': '3'}]})
        self.assertFalse(result['complete'])
        self.assertIn('Repeated or missing pagination cursor', result['errors'])
        self.assertEqual(len(g.calls), 3)

    def test_unmatched_details_are_not_joined(self):
        g = SyntheticGateway([{'items': [product()]},
                              {'items': [{'product_id': 2, 'stocks': []}], 'cursor': ''}])
        result = b.run(g, 'stock get', {'ids': [{'product_id': '1'}]})
        self.assertFalse(result['complete'])
        self.assertNotIn('stock', result['items'][0])

    def test_order_default_fbs_and_moscow_today(self):
        g = SyntheticGateway([posting_page(wrapped=True)])
        result = b.run(g, 'order list', {'days': 2})
        self.assertTrue(result['complete'])
        self.assertEqual(result['meta']['scheme'], 'fbs')
        r = result['meta']['range']
        self.assertTrue(r['unfinished'])
        self.assertEqual((r['from'], r['to']), ('2025-05-19', '2025-05-20'))
        self.assertEqual(r['since'], '2025-05-18T21:00:00Z')
        self.assertEqual(r['until'], '2025-05-20T09:30:00Z')
        self.assertEqual(g.calls[0][0], b.OPS['fbs'])
        self.assertEqual(g.calls[0][1]['cursor'], '')
        self.assertEqual(g.calls[0][1]['filter'], {'since': r['since'], 'to': r['until']})

    def test_order_fbo_and_inclusive_dates(self):
        g = SyntheticGateway([posting_page()])
        result = b.run(g, 'order list', {'scheme': 'fbo', 'from': '2025-05-01',
                                       'to': '2025-05-02', 'status': 'delivered'})
        self.assertTrue(result['complete'])
        r = result['meta']['range']
        self.assertFalse(r['unfinished'])
        self.assertTrue(r['inclusive_dates'])
        self.assertEqual(r['since'], '2025-04-30T21:00:00Z')
        self.assertEqual(r['until'], '2025-05-02T20:59:59.999999Z')
        self.assertEqual(g.calls[0][0], b.OPS['fbo'])
        self.assertEqual(g.calls[0][1]['filter']['status'], ['delivered'])

    def test_one_page_truncation_and_resume(self):
        g = SyntheticGateway([posting_page(cursor='next', more=True)])
        first = b.run(g, 'order list', {'limit': 1})
        self.assertFalse(first['complete'])
        self.assertEqual(first['meta']['next_cursor'], 'next')
        g2 = SyntheticGateway([posting_page('p2')])
        second = b.run(g2, 'order list', {'cursor': first['meta']['next_cursor']})
        self.assertTrue(second['complete'])
        self.assertEqual(g2.calls[0][1]['cursor'], 'next')

    def test_all_pages(self):
        g = SyntheticGateway([posting_page(cursor='a', more=True), posting_page('p2')])
        result = b.run(g, 'order list', {'all': True, 'limit': 5})
        self.assertTrue(result['complete'])
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(result['meta']['pages'], 2)
        self.assertEqual(g.calls[1][1]['cursor'], 'a')

    def test_repeated_order_cursor(self):
        g = SyntheticGateway([posting_page(cursor='a', more=True), posting_page('p2', 'a', True)])
        result = b.run(g, 'order list', {'all': True})
        self.assertFalse(result['complete'])
        self.assertEqual(len(g.calls), 2)
        self.assertIn('Repeated or missing pagination cursor', result['errors'])

    def test_order_page_cap_retains_resume_cursor(self):
        def handler(op, params):
            n = len(g.calls)
            return posting_page(str(n), str(n), True)
        g = SyntheticGateway(handler=handler)
        result = b.run(g, 'order list', {'all': True})
        self.assertFalse(result['complete'])
        self.assertEqual(len(g.calls), b.MAX_PAGES)
        self.assertEqual(result['meta']['next_cursor'], str(b.MAX_PAGES))
        self.assertIn('Page limit reached', result['errors'])

    def test_duplicate_order_not_returned_twice(self):
        g = SyntheticGateway([posting_page(cursor='a', more=True), posting_page()])
        result = b.run(g, 'order list', {'all': True})
        self.assertFalse(result['complete'])
        self.assertEqual(len(result['items']), 1)

    def test_missing_has_next_is_not_success(self):
        g = SyntheticGateway([{'postings': [], 'cursor': ''}])
        result = b.run(g, 'order list', {})
        self.assertFalse(result['complete'])

    def test_supply_pending_maps_and_fetches_details(self):
        detail = {'order_id': 8, 'state': 'DATA_FILLING', 'supplies': []}
        g = SyntheticGateway([{'order_ids': [8], 'last_id': ''}, {'orders': [detail]}])
        result = b.run(g, 'fbo list', {'status': 'pending'})
        self.assertTrue(result['complete'])
        self.assertEqual(result['items'], [detail])
        self.assertEqual(result['meta']['kind'], 'supply_orders')
        self.assertEqual(result['meta']['status_mapping'], {'pending': 'DATA_FILLING'})
        self.assertEqual(g.calls, [
            (b.OPS['supply_list'], {'limit': 100, 'last_id': '', 'sort_by': 'ORDER_CREATION',
                                    'filter': {'states': ['DATA_FILLING']}}),
            (b.OPS['supply_get'], {'order_ids': ['8']}),
        ])

    def test_supply_get_batched_and_missing_is_partial(self):
        ids = list(range(1, 101))
        def handler(op, params):
            if op == b.OPS['supply_list']:
                return {'order_ids': ids, 'last_id': ''}
            return {'orders': [{'order_id': int(i)} for i in params['order_ids'] if i != '100']}
        g = SyntheticGateway(handler=handler)
        result = b.run(g, 'fbo list', {'limit': 100})
        self.assertFalse(result['complete'])
        self.assertEqual(len(result['items']), 99)
        self.assertEqual([len(p['order_ids']) for op, p in g.calls if op == b.OPS['supply_get']], [50, 50])
        for op, params in g.calls:
            if op == b.OPS['supply_get']:
                self.assertTrue(all(isinstance(i, str) for i in params['order_ids']))

    def test_supply_list_is_not_mistaken_for_order_details(self):
        g = SyntheticGateway([{'order_ids': [8], 'last_id': ''}, ValueError('private upstream')])
        result = b.run(g, 'fbo list', {})
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'], [])
        self.assertNotIn('private upstream', json.dumps(result))

    def test_completed_supply_numeric_ids_use_string_details(self):
        g = SyntheticGateway([
            {'order_ids': [123], 'last_id': 'continue'},
            {'orders': [{'order_id': 123, 'state': 'COMPLETED'}]},
        ])
        result = b.run(g, 'fbo list', {'status': 'COMPLETED', 'limit': 1})
        self.assertFalse(result['complete'])
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['errors'], ['More pages available'])
        self.assertEqual(result['meta']['next_cursor'], 'continue')
        self.assertEqual(g.calls[0][1]['filter'], {'states': ['COMPLETED']})
        self.assertEqual(g.calls[1][1], {'order_ids': ['123']})

    def test_default_supply_paginates_and_requires_all_states(self):
        g = SyntheticGateway([
            {'order_ids': [1], 'last_id': 'next'}, {'orders': [{'order_id': 1}]},
            {'order_ids': [2], 'last_id': ''}, {'orders': [{'order_id': 2}]},
        ])
        result = b.run(g, 'fbo list', {})
        self.assertTrue(result['complete'])
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(g.calls[2][1]['last_id'], 'next')
        for op, params in g.calls:
            if op == b.OPS['supply_list']:
                self.assertEqual(set(params['filter']['states']), b.SUPPLY_STATES)
                self.assertEqual(params['limit'], 100)

    def test_default_orders_paginate_even_with_all_false(self):
        for opts in ({}, {'all': False}):
            with self.subTest(opts=opts):
                g = SyntheticGateway([posting_page(cursor='next', more=True), posting_page('p2')])
                result = b.run(g, 'order list', opts)
                self.assertTrue(result['complete'])
                self.assertEqual(len(g.calls), 2)

    def test_empty_supply_page_ends_without_cursor_loop(self):
        g = SyntheticGateway([{'order_ids': [], 'last_id': 'same'}])
        result = b.run(g, 'fbo list', {'cursor': 'same'})
        self.assertTrue(result['complete'])
        self.assertIsNone(result['meta']['next_cursor'])
        self.assertEqual(len(g.calls), 1)

    def test_empty_order_page_repeated_or_missing_cursor_is_partial(self):
        for scheme in ('fbs', 'fbo'):
            for cursor_fields in ({'cursor': 'same'}, {'cursor': ''}, {}):
                with self.subTest(scheme=scheme, cursor_fields=cursor_fields):
                    g = SyntheticGateway([{'postings': [], 'has_next': True, **cursor_fields}])
                    result = b.run(g, 'order list', {'scheme': scheme, 'cursor': 'same'})
                    self.assertFalse(result['complete'])
                    self.assertEqual(result['errors'], ['Repeated or missing pagination cursor'])
                    self.assertEqual(len(g.calls), 1)

    def test_empty_order_page_new_cursor_continues(self):
        for scheme in ('fbs', 'fbo'):
            with self.subTest(scheme=scheme):
                g = SyntheticGateway([
                    {'result': {'postings': [], 'cursor': 'next', 'has_next': True}},
                    posting_page(),
                ])
                result = b.run(g, 'order list', {'scheme': scheme})
                self.assertTrue(result['complete'])
                self.assertEqual(result['items'], [{'posting_number': 'p1'}])
                self.assertEqual(result['meta']['pages'], 2)
                self.assertEqual(g.calls[1][1]['cursor'], 'next')
                self.assertEqual(len(g.calls), 2)

    def test_empty_order_page_without_next_is_complete(self):
        g = SyntheticGateway([{'postings': [], 'cursor': 'same', 'has_next': False}])
        result = b.run(g, 'order list', {'cursor': 'same'})
        self.assertTrue(result['complete'])
        self.assertIsNone(result['meta']['next_cursor'])
        self.assertEqual(len(g.calls), 1)

    def test_empty_order_page_explicit_limit_retains_continuation(self):
        g = SyntheticGateway([{'postings': [], 'cursor': 'next', 'has_next': True}])
        result = b.run(g, 'order list', {'limit': 1})
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'], ['More pages available'])
        self.assertEqual(result['meta']['next_cursor'], 'next')
        self.assertEqual(len(g.calls), 1)

    def test_repeated_supply_cursor_blocks(self):
        g = SyntheticGateway([
            {'order_ids': [1], 'last_id': 'x'}, {'orders': [{'order_id': 1}]},
            {'order_ids': [2], 'last_id': 'x'}, {'orders': [{'order_id': 2}]},
        ])
        result = b.run(g, 'fbo list', {})
        self.assertFalse(result['complete'])
        self.assertIn('Repeated or missing pagination cursor', result['errors'])
        self.assertEqual(len(g.calls), 4)

    def test_attributes_top_level_array_preserves_pagination(self):
        g = SyntheticGateway([
            {'items': [product(), product(2, '02', 102)]},
            {'result': [{'id': 1, 'attributes': []}], 'last_id': '123', 'total': 2},
            {'result': [{'id': 2, 'attributes': []}], 'last_id': '456', 'total': 2},
        ])
        result = b.run(g, 'product get', {'ids': [
            {'product_id': '1'}, {'product_id': '2'}], 'include': ['attributes']})
        self.assertTrue(result['complete'])
        self.assertEqual(len(g.calls), 3)
        self.assertEqual(g.calls[2][1]['last_id'], '123')
        self.assertTrue(all('attributes' in row for row in result['items']))

    def test_all_requested_stock_ids_stop_without_extra_page(self):
        g = SyntheticGateway([
            {'items': [product()]},
            {'items': [{'product_id': 1, 'stocks': []}], 'cursor': 'unused', 'has_next': True},
        ])
        result = b.run(g, 'stock get', {'ids': [{'product_id': '1'}]})
        self.assertTrue(result['complete'])
        self.assertEqual(len(g.calls), 2)

    def test_empty_attributes_page_ends_as_missing_not_cursor_error(self):
        g = SyntheticGateway([
            {'items': [product()]}, {'result': [], 'last_id': 'unused', 'total': 1},
        ])
        result = b.run(g, 'product get', {'ids': [{'product_id': '1'}], 'include': ['attributes']})
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'], ['Requested product detail missing'])
        self.assertEqual(len(g.calls), 2)

    def test_product_base_preserves_real_fields(self):
        row = product()
        row.update({'name': 'Synthetic item', 'barcode': '123', 'visible': True,
                    'statuses': {'status': 'processed'}, 'description_category_id': 7})
        g = SyntheticGateway([{'items': [row]}])
        result = b.run(g, 'product get', {'ids': [{'product_id': '1'}]})
        self.assertTrue(result['complete'])
        self.assertEqual(result['items'], [row])

    def test_ads_real_dated_statistics(self):
        row = {'date': '2025-05-20', 'campaignId': 7, 'views': '0', 'clicks': 0}
        g = SyntheticGateway([{'rows': [row]}])
        result = b.run(g, 'ads stats', {'days': 1})
        self.assertTrue(result['complete'])
        self.assertEqual(result['items'], [row])
        self.assertEqual(g.calls, [(b.OPS['ads'], {'dateFrom': '2025-05-20', 'dateTo': '2025-05-20'})])
        self.assertEqual(result['meta']['endpoint'], '/api/client/statistics/daily/json')

    def test_ads_no_campaign_list_fallback(self):
        cases = [ValueError('secret'), {'campaigns': [{'id': 1}]},
                 {'rows': [{'id': 1, 'name': 'plan'}]}, {'rows': []},
                 {'rows': [{'date': '2025-05-20', 'clicks': 'NaN'}]},
                 {'rows': [{'date': '2025-05-19', 'clicks': 3}]}]
        for response in cases:
            with self.subTest(response=response):
                g = SyntheticGateway([response])
                result = b.run(g, 'ads stats', {'days': 1})
                self.assertFalse(result['complete'])
                self.assertEqual(result['items'], [])
                self.assertEqual(len(g.calls), 1)
                self.assertEqual(g.calls[0][0], b.OPS['ads'])

    def test_invalid_options_zero_requests(self):
        cases = [
            ('delete', {}), ('product get', {}), ('product get', {'ids': []}),
            ('product get', {'ids': [{'sku': '0'}]}),
            ('product get', {'ids': [{'sku': 123}]}),
            ('product get', {'ids': [{'sku': '１２３'}]}),
            ('product get', {'ids': [{'sku': '1', 'offer': 'x'}]}),
            ('product get', {'ids': [{'offer': ' x'}]}),
            ('product get', {'ids': [{'offer': 'x\n'}]}),
            ('product get', {'ids': [{'offer': 'x'}], 'full': 1}),
            ('product get', {'ids': [{'offer': 'x'}], 'include': ['unknown']}),
            ('product get', {'ids': [{'offer': 'x'}], 'store': 'other'}),
            ('product get', {'ids': [{'sku': '1'}]} | {'ids': [{'sku': '1'}] * 1001}),
            ('price get', {'ids': [{'sku': '1'}], 'full': True}),
            ('stock get', {'ids': [{'sku': '1'}], 'days': 1}),
            ('order list', {'limit': True}), ('order list', {'limit': 0}),
            ('order list', {'limit': 101}), ('fbo list', {'limit': 101}),
            ('order list', {'all': 1}),
            ('order list', {'cursor': 1}), ('order list', {'cursor': 'x' * 4097}),
            ('order list', {'days': True}), ('order list', {'days': 0}),
            ('order list', {'days': 367}), ('order list', {'from': '2025-05-01'}),
            ('order list', {'from': '2025-05-01', 'to': '2025-05-02', 'days': 2}),
            ('order list', {'from': '2025-05-02', 'to': '2025-05-01'}),
            ('order list', {'from': '2025-05-21', 'to': '2025-05-21'}),
            ('order list', {'from': '2025-02-30', 'to': '2025-05-01'}),
            ('order list', {'from': '2024-01-01', 'to': '2025-05-01'}),
            ('order list', {'scheme': []}), ('order list', {'scheme': 'FBS'}),
            ('order list', {'status': 'pending'}), ('order list', {'status': None}),
            ('order list', {'scheme': 'fbo', 'status': 'awaiting_registration'}),
            ('fbo list', {'scheme': 'fbo'}), ('fbo list', {'days': 1}),
            ('fbo list', {'status': 'bad'}), ('fbo list', {'status': []}),
            ('ads stats', {'all': True}), ('ads stats', {'status': 'active'}),
            ('ads stats', {'ids': [{'product_id': '1'}]}),
        ]
        for command, opts in cases:
            with self.subTest(command=command, opts=opts):
                g = SyntheticGateway()
                with self.assertRaisesRegex(ValueError, '^Invalid business options$'):
                    b.run(g, command, opts)
                self.assertEqual(g.calls, [])

    def test_shared_window_delegation_keeps_unfinished(self):
        window = {'from': '2025-05-19', 'to': '2025-05-19',
                  'timezone': 'Europe/Moscow', 'since': 'start', 'until': 'end',
                  'inclusive_dates': True, 'today_partial': False}
        opts = {'complete_days': '1', 'tz': 'Europe/Moscow',
                'as_of': '2025-05-20T12:30:00+03:00', 'scheme': 'fbo'}
        with patch.object(b.windows, 'window', return_value=window) as shared:
            result = b.run(SyntheticGateway([posting_page()]), 'order list', opts)
        shared.assert_called_once_with(
            {k: v for k, v in opts.items() if k != 'scheme'}, now=b._now())
        self.assertFalse(result['meta']['range']['unfinished'])
        self.assertNotIn('unfinished', window)

    def test_complete_days_and_replay_order_window(self):
        g = SyntheticGateway([posting_page()])
        result = b.run(g, 'order list', {
            'complete_days': '2', 'as_of': '2025-05-10T12:00:00+03:00'})
        r = result['meta']['range']
        self.assertEqual((r['from'], r['to']), ('2025-05-08', '2025-05-09'))
        self.assertFalse(r['unfinished'])
        self.assertEqual(g.calls[0][1]['filter'], {'since': r['since'], 'to': r['until']})

    def test_order_timezone_shared_window(self):
        result = b.run(SyntheticGateway([posting_page()]), 'order list', {
            'days': '1', 'tz': 'UTC', 'as_of': '2025-05-10T01:00:00Z'})
        r = result['meta']['range']
        self.assertEqual(r['timezone'], 'UTC')
        self.assertEqual(r['since'], '2025-05-10T00:00:00Z')
        self.assertEqual(r['until'], '2025-05-10T01:00:00Z')
        self.assertTrue(r['unfinished'])

    def test_ads_rejects_unsupported_timezone_before_call(self):
        for zone in ('UTC', 'America/New_York'):
            g = SyntheticGateway()
            with self.assertRaises(ValueError):
                b.run(g, 'ads stats', {'days': 1, 'tz': zone})
            self.assertEqual(g.calls, [])

    def test_ads_complete_days_platform_window(self):
        row = {'date': '2025-05-19', 'clicks': 1}
        g = SyntheticGateway([{'rows': [row]}])
        result = b.run(g, 'ads stats', {'complete_days': 1, 'tz': 'Europe/Moscow'})
        self.assertTrue(result['complete'])
        self.assertFalse(result['meta']['range']['unfinished'])
        self.assertEqual(g.calls[0][1], {'dateFrom': '2025-05-19', 'dateTo': '2025-05-19'})

    def test_order_filters_match_same_product_line_without_mutation(self):
        source = {'posting_number': 'p1', 'products': [
            {'offer_id': '000123', 'sku': 101, 'quantity': 2},
            {'offer_id': 'other', 'sku': 102}]}
        for scheme in ('fbs', 'fbo'):
            g = SyntheticGateway([{'postings': [source], 'has_next': False}])
            result = b.run(g, 'order list', {
                'offer_id': '000123', 'sku': '00101', 'scheme': scheme})
            self.assertTrue(result['complete'])
            self.assertEqual(result['items'], [dict(source, products=source['products'][:1])])
            self.assertNotIn('offer_id', g.calls[0][1]['filter'])
            self.assertEqual(len(source['products']), 2)
        g = SyntheticGateway([{'postings': [source], 'has_next': False}])
        result = b.run(g, 'order list', {'offer_id': '000123', 'sku': 102})
        self.assertTrue(result['complete'])
        self.assertEqual(result['items'], [])

    def test_filtered_empty_pages_do_not_imply_complete(self):
        def page(number, cursor, more):
            return {'postings': [{'posting_number': number, 'products': [
                {'offer_id': 'other', 'sku': 102}]}], 'cursor': cursor, 'has_next': more}
        g = SyntheticGateway([page('p1', 'next', True), page('p2', '', False)])
        result = b.run(g, 'order list', {'offer_id': 'wanted', 'max_pages': 1})
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'], [])
        self.assertEqual(result['meta']['next_cursor'], 'next')
        self.assertEqual(result['meta']['page_limit'], 1)
        self.assertEqual(len(g.calls), 1)
        g = SyntheticGateway([page('p1', 'next', True), page('p2', '', False)])
        result = b.run(g, 'order list', {'sku': '101', 'max_pages': 2, 'limit': 1})
        self.assertTrue(result['complete'])
        self.assertEqual(len(g.calls), 2)

    def test_invalid_order_filter_evidence_retains_matches_and_continues(self):
        line = {'offer_id': '001', 'sku': 101}
        for scheme in ('fbs', 'fbo'):
            for opts, invalid in [
                ({'sku': '101'}, [{'offer_id': '001'}, *[{'sku': v} for v in
                                 (None, 0, -1, False, 101.0, ' 101', '１０１')]]),
                ({'offer_id': '001'}, [{'sku': 101}, *[{'offer_id': v} for v in
                                      (None, '', ' ', ' 001', 'A\nB', 1, True, 'a' * 256)]]),
                ({'sku': '101', 'offer_id': '001'}, [{'sku': 102}, {'offer_id': '1'}, None]),
            ]:
                for bad in invalid:
                    with self.subTest(scheme=scheme, opts=opts, bad=bad):
                        g = SyntheticGateway([
                            {'postings': [{'posting_number': '1', 'products': [bad, line]}],
                             'has_next': True, 'cursor': 'next'},
                            {'postings': [{'posting_number': '2', 'products': [line]}],
                             'has_next': False},
                        ])
                        result = b.run(g, 'order list', {'scheme': scheme, **opts})
                        self.assertFalse(result['complete'])
                        self.assertTrue(result['errors'])
                        self.assertEqual(result['items'], [
                            {'posting_number': n, 'products': [line]} for n in ('1', '2')])
                        self.assertEqual(g.calls[1][1]['cursor'], 'next')

    def test_only_filtered_order_identifiers_required(self):
        for opts, match, other in [
            ({'sku': '101'}, {'sku': '00101'}, {'sku': 99}),
            ({'offer_id': '001'}, {'offer_id': '001'}, {'offer_id': '1'}),
        ]:
            row = {'posting_number': '1', 'products': [match, other]}
            g = SyntheticGateway([{'postings': [row], 'has_next': False}])
            result = b.run(g, 'order list', opts)
            self.assertTrue(result['complete'])
            self.assertEqual(result['items'], [dict(row, products=[match])])

    def test_filter_requires_product_lines_and_valid_options(self):
        for fields in ({}, {'products': []}):
            page = posting_page()
            page['postings'][0].update(fields)
            result = b.run(SyntheticGateway([page]), 'order list', {'sku': '101'})
            self.assertFalse(result['complete'])
            self.assertEqual(result['items'], [])
        for opts in ({'sku': True}, {'sku': '0'}, {'offer_id': ''},
                     {'offer_id': ' x'}, {'max_pages': True}, {'max_pages': 0},
                     {'max_pages': b.MAX_PAGES + 1},
                     {'days': 1, 'complete_days': 1},
                     {'as_of': '2025-05-10T12:00:00'}):
            g = SyntheticGateway()
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                b.run(g, 'order list', opts)
            self.assertEqual(g.calls, [])

    def test_safe_exceptions_and_platform_errors(self):
        secret = 'OZON_API_KEY=synthetic-private-token platform-raw'
        for response in [ValueError(secret), RuntimeError(secret), {'error': secret},
                         {'errors': [secret]}, {'result': secret}, None]:
            with self.subTest(response=type(response).__name__):
                g = SyntheticGateway([response])
                result = b.run(g, 'product get', {'ids': [{'offer': secret}]})
                self.assertFalse(result['complete'])
                self.assertNotIn(secret, json.dumps(result))
                self.assertNotIn('synthetic-private-token', json.dumps(result))
                self.assertEqual(len(g.calls), 1)

    def test_no_input_or_response_mutation(self):
        opts = {'ids': [{'offer': '000123'}], 'include': ['images']}
        original = deepcopy(opts)
        source = {'items': [product()]}
        g = SyntheticGateway([source])
        result = b.run(g, 'product get', opts)
        self.assertEqual(opts, original)
        result['items'][0]['sources'][0]['sku'] = 999
        self.assertEqual(source['items'][0]['sources'][0]['sku'], 101)


if __name__ == '__main__':
    unittest.main()
