"""Only synthetic listing drafts, catalog evidence and contracted read responses."""
import copy
import json
import unittest
from pathlib import Path

import preflight
import trade


def draft():
    return dict(offer_id='O1', name='demo', price='100', currency_code='RUB', vat='0',
                dimension_unit='mm', weight_unit='g', weight=120, width=12, height=13, depth=14,
                description_category_id=7, type_id=8, primary_image='https://cdn.example.org/1.jpg',
                images=[], attributes=[{'id': 11, 'values': [{'dictionary_value_id': 20}]}])


def catalog():
    return dict(complete=True, description_category_id=7, type_id=8,
                attributes=[dict(id=11, is_required=True, dictionary_value_ids=[20, 21])],
                qualification={'offer_id': 'O1', 'status': 'not_required'})


class ValidateTest(unittest.TestCase):
    def test_replay_and_no_draft_or_qualification_echo(self):
        item, evidence = draft(), catalog()
        item['name'] = 'sensitive'
        evidence['qualification']['status'] = 'verified'
        original = copy.deepcopy((item, evidence))
        result = preflight.validate(item, evidence)
        self.assertTrue(result['complete'], result)
        self.assertEqual(result, preflight.validate(item, evidence))
        self.assertEqual((item, evidence), original)
        for text in ('sensitive', 'cdn.example', 'O1'):
            self.assertNotIn(text, json.dumps(result))

    def test_cannot_pass_without_matched_catalog_and_qualification(self):
        for evidence in [None, {}, dict(catalog(), partial=True, errors=['missing_page']),
                         dict(catalog(), complete=1), dict(catalog(), type_id=9),
                         dict(catalog(), description_category_id=7.0),
                         dict(catalog(), qualification={'offer_id': 'other', 'status': 'verified'}),
                         dict(catalog(), qualification={'offer_id': 'O1', 'status': 'pending'}),
                         dict(catalog(), qualification=None)]:
            with self.subTest(evidence=evidence):
                result = preflight.validate(draft(), evidence)
                self.assertFalse(result['complete'])
                self.assertTrue(result['errors'] or result['unverified'])

    def test_snapshot_cannot_be_a_page_or_projection(self):
        item = dict(draft(), attributes=[])
        evidence = dict(catalog(), attributes=[])
        self.assertTrue(preflight.validate(item, evidence)['complete'])
        for flags in ({'has_next': True, 'next_cursor': 'page2'}, {'projected': True},
                      {'meta': {'next_params': {'offset': 10}}}, {'has_more': True},
                      {'next_cursor': 'page2'}, {'total': 1}):
            for target in (dict(evidence, **flags),
                           dict(evidence, qualification=dict(evidence['qualification'], **flags))):
                with self.subTest(target=target):
                    result = preflight.validate(item, target)
                    self.assertFalse(result['complete'])
                    self.assertTrue(result['unverified'])

    def test_invalid_fields_and_unsupported_input(self):
        for key, value in [('name', ' '), ('offer_id', True), ('weight', 0), ('depth', 2**31),
                           ('width', True), ('dimension_unit', 'cm'), ('weight_unit', 'kg'),
                           ('price', '0'), ('price', 'NaN'), ('vat', '1'), ('currency_code', []),
                           ('type_id', '8'), ('old_price', '99'), ('primary_image', 'http://cdn.example.org/a'),
                           ('images', [draft()['primary_image']]), ('images', 'https://cdn.example.org/b'),
                           ('unexpected', 'sensitive')]:
            with self.subTest(key=key, value=value):
                result = preflight.validate(dict(draft(), **{key: value}), catalog())
                self.assertFalse(result['complete'])
                self.assertNotIn('sensitive', json.dumps(result))

    def test_attribute_gaps_and_mismatches(self):
        attrs = draft()['attributes']
        for bad in [None, [], attrs * 2, [{'id': 12, 'values': [{'dictionary_value_id': 20}]}],
                    {'id': 11}, [{'id': 11, 'values': []}], [{'id': 11, 'values': [{'value': 'label'}]}],
                    [{'id': 11, 'values': [{}]}]]:
            with self.subTest(bad=bad):
                self.assertFalse(preflight.validate(dict(draft(), attributes=bad), catalog())['complete'])
        for n in (1, 0, True, '20', 22):
            values = [{'dictionary_value_id': n}]
            self.assertFalse(preflight.validate(dict(draft(), attributes=[dict(id=11, values=values)]),
                                                catalog())['complete'])

    def test_malformed_attribute_rules_and_valid_free_text(self):
        rules = catalog()['attributes']
        for bad in [rules * 2, [], [dict(id=11, is_required=True)],
                    [dict(rules[0], is_required=1)], [dict(rules[0], dictionary_value_ids=[20, True])]]:
            self.assertFalse(preflight.validate(draft(), dict(catalog(), attributes=bad))['complete'])
        evidence = dict(catalog(), attributes=[dict(id=11, is_required=True, dictionary_value_ids=[])])
        text = dict(draft(), attributes=[dict(id=11, values=[dict(value='text')])])
        self.assertTrue(preflight.validate(text, evidence)['complete'])
        self.assertFalse(preflight.validate(draft(), evidence)['complete'])

    def test_newlines_only_for_description(self):
        for ident, text, expected in [(4191, 'one\ntwo', True), (4191, 'one\r\ntwo', True),
                                      (4191, 'one\rtwo', False), (12, 'one\ntwo', False)]:
            evidence = dict(catalog(), attributes=[dict(id=ident, is_required=True, dictionary_value_ids=[])])
            item = dict(draft(), attributes=[dict(id=ident, values=[dict(value=text)])])
            self.assertEqual(preflight.validate(item, evidence)['complete'], expected)

    def test_hidden_line_breaks_and_controls_never_pass(self):
        evidence = dict(catalog(), attributes=[dict(id=4191, is_required=True, dictionary_value_ids=[])])
        for control in ('\x7f', '\x80', '\x85', '\x9f', '\u2028', '\u2029'):
            bad = 'one' + control + 'two'
            for key in ('name', 'description'):
                with self.subTest(control=repr(control), key=key):
                    value = bad if key == 'description' else 'one\ntwo'
                    item = dict(draft(), attributes=[dict(id=4191, values=[dict(value=value)])])
                    if key == 'name':
                        item['name'] = bad
                    self.assertFalse(preflight.validate(item, evidence)['complete'])


AUTO = 'ActionsAutoAddProductsListV2'
SWITCH = 'auto_add_to_ozon_actions_list_enabled'
DATE = '2026-12-01T09:00:00Z'


def scheduled(pid):
    return dict(product_id=pid, price=dict(amount='21', currency='RUB'),
                action_price_to_auto_add=dict(amount='19', currency='RUB'))


def switches(*ids):
    return dict(items=[{'product_id': n, 'price': {SWITCH: n == 7}} for n in ids],
                total=len(ids), cursor='')


def product(pid, **extra):
    return dict(id=pid, price=dict(amount='100.05', currency='RUB'),
                action_price=dict(amount='90.1', currency='RUB'), **extra)


class ReadOnly:
    def __init__(self):
        self.methods = json.loads(Path(__file__).with_name('contracts.json').read_text())['methods']
        self.action = {'id': 9, 'auto_add_dates': ['2026-12-01T09:00:00Z'], 'title': 'sensitive'}
        self.auto = {(DATE, 0): dict(total=0, products=[])}
        self.prices = {}
        self.pages = {
            (trade.MEMBERS, None): dict(total=1, last_id='', products=[product(7, add_mode='AUTO')]),
            (trade.CANDIDATES, None): dict(total=1, last_id='', products=[product(8)]),
        }
        self.calls = []

    def describe(self, op):
        return self.methods[op]

    def call(self, op, params):
        self.calls.append(('call', op, params))
        if op == AUTO:
            return self.auto[params['auto_add_date'], params['offset']]
        if op == trade.PRICES:
            if self.prices:
                return self.prices[params.get('cursor')]
            return switches(*map(int, params['filter']['product_id']))
        if op != trade.ACTIONS:
            raise AssertionError
        return {'result': [self.action]}

    def members(self, op, params):
        self.calls.append(('members', op, dict(params)))
        return self.pages[op, params.get('last_id')]


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.g = ReadOnly()
        self.page = self.g.pages[trade.MEMBERS, None]
        self.member = self.page['products'][0]

    def audit(self):
        return preflight.audit(self.g, {'action_id': '9'})

    def test_no_guessing_auto_join_and_no_write_or_raw_data(self):
        self.member['private'] = 'sensitive'
        result = self.audit()
        self.assertTrue(result['complete'], result)
        self.assertEqual(result['meta']['auto_add_dates'], self.g.action['auto_add_dates'])
        self.assertEqual(result['meta']['member_count'], 1)
        self.assertEqual(result['meta']['candidate_count'], 1)
        member, candidate = result['items']
        self.assertEqual((member['product_id'], member['scope'], member['add_mode']), (7, 'member', 'AUTO'))
        self.assertEqual((candidate['product_id'], candidate['scope']), (8, 'candidate'))
        self.assertNotIn('add_mode', candidate)
        self.assertEqual(member['action_price_delta'], '-9.95')
        self.assertNotIn('sensitive', json.dumps(result))
        self.assertEqual(result, self.audit())
        self.assertEqual((member[SWITCH], candidate[SWITCH]), (True, False))
        self.assertCountEqual(self.g.calls, [('call', trade.ACTIONS, {}),
            ('call', AUTO, dict(action_id=9, limit=100, offset=0, auto_add_date=DATE)),
            ('call', trade.PRICES, dict(limit=100, filter=dict(product_id=['7', '8'], visibility='ALL')))] * 2 + [
            ('members', op, {'action_id': 9, 'limit': 100})
            for op in [trade.MEMBERS, trade.CANDIDATES]] * 2)

    def test_pages_and_explicit_zero(self):
        self.page.update(total=2, last_id='p2')
        self.g.pages[trade.MEMBERS, 'p2'] = dict(total=2, last_id='', products=[product(6, add_mode='SELLER')])
        self.g.pages[trade.CANDIDATES, None].update(total=0, products=[])
        self.g.action['auto_add_dates'] = []
        result = self.audit()
        self.assertTrue(result['complete'], result)
        self.assertEqual([r['product_id'] for r in result['items']], [7, 6])
        self.assertEqual(result['meta']['candidate_count'], 0)

    def test_missing_cursor_or_inconsistent_total(self):
        del self.page['last_id']
        self.assertFalse(self.audit()['complete'])
        for changes in [dict(last_id='', total=2), dict(last_id='', total=True),
                        dict(last_id=None), dict(last_id='', total=1, has_next=True)]:
            self.page.update(changes)
            self.assertFalse(self.audit()['complete'])

    def test_repeated_cursor_or_product_and_total_drift(self):
        self.page.update(total=3, last_id='p2')
        for total, pid, token in [(3, 6, 'p2'), (3, 7, 'p3'), (2, 6, '')]:
            self.g.pages[trade.MEMBERS, 'p2'] = dict(total=total, last_id=token,
                                                    products=[product(pid, add_mode='AUTO')])
            self.assertFalse(self.audit()['complete'])

    def test_partial_and_invalid_prices_do_not_emit_deltas(self):
        for bad in [None, {}, dict(amount='0', currency='RUB'), dict(amount='10', currency='CNY'),
                    dict(amount='NaN', currency='RUB'), dict(amount=10, currency='RUB')]:
            self.member['price'] = bad
            result = self.audit()
            self.assertFalse(result['complete'])
            self.assertTrue(result['unverified'])
            self.assertNotIn('action_price_delta', result['items'][0])

    def test_action_and_mode_evidence(self):
        self.member.pop('add_mode')
        self.assertFalse(self.audit()['complete'])
        self.member['add_mode'] = 'sensitive'
        result = self.audit()
        self.assertFalse(result['complete'])
        self.assertNotIn('sensitive', json.dumps(result))
        self.member['add_mode'] = 'AUTO'
        for dates in (None, ['2026-12-29'], ['sensitive'], [True]):
            self.g.action['auto_add_dates'] = dates
            self.assertFalse(self.audit()['complete'])
        del self.g.action['auto_add_dates']
        self.assertFalse(self.audit()['complete'])

    def test_invalid_options_and_action_rejected_before_member_access(self):
        for opts in ({}, {'action_id': True}, {'action_id': '0'}, {'action_id': '9', 'apply': True}):
            with self.assertRaises(ValueError):
                preflight.audit(self.g, opts)
        self.assertEqual(self.g.calls, [])
        self.g.action['id'] = 8
        self.assertFalse(self.audit()['complete'])
        self.assertEqual(self.g.calls, [('call', trade.ACTIONS, {})])

    def test_rejected_contract_and_incomplete_response(self):
        self.g.methods[trade.MEMBERS]['path'] = '/changed'
        result = self.audit()
        self.assertFalse(result['complete'])
        self.assertFalse(any(call[1] == trade.MEMBERS for call in self.g.calls))
        self.assertEqual(result['meta']['candidate_count'], 1)
        self.assertIsNone(result['meta']['member_count'])
        self.g = ReadOnly()
        self.g.pages[trade.CANDIDATES, None]['errors'] = ['sensitive']
        result = self.audit()
        self.assertFalse(result['complete'])
        self.assertNotIn('sensitive', json.dumps(result))

    def test_scheduled_identity_paging_and_price(self):
        second = '2026-12-15T09:00:00+03:00'
        self.g.action['auto_add_dates'].append(second)
        self.g.auto = {(DATE, 0): dict(total=2, products=[scheduled(8)]),
                       (DATE, 1): dict(total=2, products=[scheduled(9)]),
                       (second, 0): dict(total=1, products=[scheduled(9)])}
        self.g.prices = {None: dict(switches(9), cursor='p2', total=3),
                         'p2': dict(switches(8, 7), total=3)}
        result = self.audit()
        self.assertTrue(result['complete'], result)
        self.assertEqual(result['meta']['auto_add_counts'], [
            dict(auto_add_date=DATE, count=2), dict(auto_add_date=second, count=1)])
        planned = [r for r in result['items'] if r['scope'] == 'auto_add']
        self.assertEqual([r['product_id'] for r in planned], [8, 9, 9])
        self.assertEqual(planned[0]['action_price_to_auto_add'], '19')
        self.assertEqual(planned[0]['action_price_delta'], '-2')
        self.assertNotIn('action_price', planned[0])
        self.assertFalse(planned[0][SWITCH])

    def test_incomplete_and_duplicate_schedule(self):
        self.g.action['auto_add_dates'].append(DATE)
        self.assertFalse(self.audit()['complete'])
        self.g.action['auto_add_dates'] = [DATE]
        for page in [dict(products=[]), dict(total=1, products=[]), dict(total=1, products=[product(7)]),
                     dict(total=2, products=[scheduled(8), scheduled(8)])]:
            self.g.auto[DATE, 0] = page
            self.assertFalse(self.audit()['complete'])
        self.g.auto[DATE, 0] = dict(total=1, products=[dict(scheduled(8), offer_id='other')])
        self.g.prices[None] = switches(7, 8)
        self.g.prices[None]['items'][1]['offer_id'] = 'expected'
        self.assertFalse(self.audit()['complete'])

    def test_invalid_identity_or_ambiguous_switch(self):
        for response in [switches(7), switches(7, 7), switches(7, 10), dict(switches(7, 8), cursor=None),
                         dict(switches(7, 8), total_items=3), dict(switches(7, 8), total=True)]:
            self.g.prices[None] = response
            self.assertFalse(self.audit()['complete'])
        for invalid in [{SWITCH: 1}, {SWITCH: 'false'}, {'auto_action_enabled': True}]:
            self.g.prices[None] = switches(7, 8)
            self.g.prices[None]['items'][0]['price'] = invalid
            result = self.audit()
            self.assertFalse(result['complete'])
            self.assertNotIn(SWITCH, result['items'][0])

    def test_overlap_and_member_count_conflict(self):
        self.member['id'] = 8
        self.assertFalse(self.audit()['complete'])
        self.member['id'] = 7
        self.g.action['participating_products_count'] = 0
        self.assertFalse(self.audit()['complete'])

    def test_explicit_empty_no_switch_query(self):
        for page in self.g.pages.values():
            page.update(total=0, products=[])
        self.assertTrue(self.audit()['complete'])
        self.assertNotIn(trade.PRICES, [op for _, op, _ in self.g.calls])

    def test_failed_envelope_is_never_empty_success(self):
        for flag in (dict(success=False), dict(isError=True), dict(partial=True)):
            self.g.auto[DATE, 0] = dict(total=0, products=[], **flag)
            self.assertFalse(self.audit()['complete'])

    def test_ambiguous_offer_on_two_products(self):
        self.g.prices[None] = switches(7, 8)
        for r in self.g.prices[None]['items']:
            r['offer_id'] = 'same-offer'
        result = self.audit()
        self.assertFalse(result['complete'])
        self.assertFalse(any(SWITCH in r for r in result['items']))
        self.assertNotIn('same-offer', json.dumps(result))

    def test_batch_boundaries_and_nonempty_date_limit(self):
        self.g.pages[trade.CANDIDATES, None] = dict(total=100, last_id='',
            products=[product(i) for i in range(8, 108)])
        self.assertTrue(self.audit()['complete'])
        batches = [params['filter']['product_id'] for _, op, params in self.g.calls if op == trade.PRICES]
        self.assertEqual(list(map(len, batches)), [100, 1])
        self.assertEqual({pid for batch in batches for pid in batch}, set(map(str, range(7, 108))))
        self.g.action['auto_add_dates'] = [f'2026-12-{i:02}T00:00:00Z' for i in range(1, 22)]
        self.g.calls.clear()
        self.assertFalse(self.audit()['complete'])
        self.assertFalse(any(op == AUTO for _, op, _ in self.g.calls))
