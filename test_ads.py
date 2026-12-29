"""Offline synthetic tests only; no transport, credentials or write submission."""
import copy
from concurrent.futures import ThreadPoolExecutor
import sys
import types
import unittest
from unittest.mock import patch

import ads


def campaign(ident='7', **changes):
    row = {'id': ident, 'title': 'Synthetic campaign', 'paymentType': 'CPC',
           'advObjectType': 'SKU', 'state': 'CAMPAIGN_STATE_STOPPED',
           'dailyBudget': '500000000', 'weeklyBudget': '3500000000',
           'placement': 'PLACEMENT_SEARCH_AND_CATEGORY',
           'productAutopilotStrategy': 'TARGET_BIDS',
           'productCampaignMode': 'PRODUCT_CAMPAIGN_MODE_MANUAL'}
    row.update(changes)
    return row


class Fake:
    def __init__(self):
        self.campaigns = [campaign()]
        self.products = [{'sku': '11', 'bid': '1000000'}]
        self.owned = {'11', '12'}
        self.calls = []
        self.pages = []
        self.complete = True
        self.errors = []
        self.bad_description = None
        self.explode = False

    def describe(self, op):
        return {'operation_id': op, 'synthetic': op != self.bad_description}

    def call(self, op, params):
        self.calls.append((op, copy.deepcopy(params)))
        if self.explode:
            raise RuntimeError('synthetic-secret-not-for-output')
        if op == 'ListCampaigns':
            rows = self.campaigns
            if params:
                if set(params) != {'campaignIds'} or type(params['campaignIds']) is not list:
                    raise AssertionError('Expected campaignIds array query')
                rows = [r for r in rows if str(r['id']) in params['campaignIds']]
            return {'list': copy.deepcopy(rows)}
        if op == 'ListCampaignObjects':
            return {'list': [{'id': '11'}]}
        if op == 'ProductAPI_GetProductInfoList':
            return {'items': [{'sku': int(sku), 'is_archived': False, 'is_autoarchived': False}
                              for sku in params['sku'] if sku in self.owned]}
        raise AssertionError('Unapproved fake read')

    def submit(self, *_):
        raise AssertionError('ads must never submit')


def require(op, desc):
    if desc != {'operation_id': op, 'synthetic': True}:
        raise ValueError('contract rejected')


def fetch(g, op, params, max_pages=20):
    g.pages.append((op, copy.deepcopy(params)))
    if g.explode:
        raise RuntimeError('synthetic-secret-not-for-output')
    if op == 'ListCampaigns':
        rows = g.campaigns
    elif op == 'GetProductsV2':
        rows = g.products
    else:
        raise AssertionError('unexpected paging')
    return {'complete': g.complete, 'items': copy.deepcopy(rows),
            'errors': list(g.errors), 'meta': {}}


class AdsTests(unittest.TestCase):
    def setUp(self):
        self.modules = patch.dict(sys.modules, {
            'contracts': types.SimpleNamespace(require=require),
            'paging': types.SimpleNamespace(fetch=fetch),
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.g = Fake()

    def plan(self, verb, **opts):
        return ads.prepare(self.g, 'ads ' + verb, {'campaign_id': '7', **opts})

    def create(self, **changes):
        opts = {'title': 'New synthetic', 'placement': 'PLACEMENT_SEARCH_AND_CATEGORY',
                'strategy': 'TARGET_BIDS', 'daily_budget': '100'}
        opts.update(changes)
        return ads.prepare(self.g, 'ads create', opts)

    def real_shape(self, strategy, state, placement):
        row = campaign(productAutopilotStrategy=strategy, state=state,
                       placement=[placement], dailyBudget='0', budget='0',
                       weeklyBudget=('6000000000' if strategy == 'MAX_CLICKS'
                                     else '3500000000'),
                       productCampaignMode='PRODUCT_CAMPAIGN_MODE_AUTO',
                       PaymentType='CPC', autoIncrease={'enabled': False},
                       fromDate='', toDate=None)
        del row['paymentType']
        self.g.campaigns = [row]
        self.g.products = [{'sku': '11', 'bid': '4000000'}]
        return row

    def test_real_shapes_switch_and_readback(self):
        for strategy, state, placement, verb in [
            ('MAX_CLICKS', 'CAMPAIGN_STATE_RUNNING',
             'PLACEMENT_SEARCH_AND_CATEGORY', 'deactivate'),
            ('TARGET_BIDS', 'CAMPAIGN_STATE_STOPPED',
             'PLACEMENT_TOP_PROMOTION', 'activate'),
        ]:
            with self.subTest(strategy=strategy):
                row = self.real_shape(strategy, state, placement)
                self.assertTrue(ads.read(self.g, 'ads products',
                                         {'campaign_id': '7'})['complete'])
                plan = self.plan(verb)
                self.assertEqual(plan['params'], {'campaignId': '7'})
                for key, value in row.items():
                    self.assertEqual(plan['before'][key], value)
                self.assertFalse(ads.verify(self.g, plan, {}))
                row.update(plan['expected'])
                self.g.calls.clear()
                self.assertTrue(ads.verify(self.g, plan, {}))
                self.assertEqual(self.g.calls,
                                 [('ListCampaigns', {'campaignIds': ['7']})])
                self.assertFalse(ads.verify(self.g, plan, {'errors': []}))

    def test_real_shape_rejects_ambiguous_metadata(self):
        for changes in [
            {'paymentType': 'CPM'}, {'PaymentType': 'CPM'},
            {'PaymentType': None}, {'placement': []},
            {'placement': ['PLACEMENT_TOP_PROMOTION', 'PLACEMENT_SEARCH_AND_CATEGORY']},
            {'placement': ['UNKNOWN']}, {'placement': None},
        ]:
            self.real_shape('MAX_CLICKS', 'CAMPAIGN_STATE_RUNNING',
                            'PLACEMENT_SEARCH_AND_CATEGORY').update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.plan('deactivate')
        del self.g.campaigns[0]['PaymentType']
        with self.assertRaises(ValueError):
            ads.read(self.g, 'ads products', {'campaign_id': '7'})

    def test_new_metadata_is_products_and_switch_only(self):
        for shape in ('payment', 'placement', 'both'):
            self.g = Fake()
            row = self.g.campaigns[0]
            if shape in {'payment', 'both'}:
                row['PaymentType'] = row.pop('paymentType')
            if shape in {'placement', 'both'}:
                row['placement'] = [row['placement']]
            with self.subTest(shape=shape):
                self.assertTrue(ads.read(self.g, 'ads products',
                                         {'campaign_id': '7'})['complete'])
                with self.assertRaises(ValueError):
                    ads.read(self.g, 'ads objects', {'campaign_id': '7'})
                for verb, opts in [('budget', {'daily_budget': '10'}),
                                   ('add', {'sku': '12', 'bid': '1'}),
                                   ('bid', {'sku': '11', 'bid': '1'}),
                                   ('remove', {'sku': '11'})]:
                    with self.subTest(verb=verb), self.assertRaises(ValueError):
                        self.plan(verb, **opts)
                plan = self.plan('activate')
                row.update(plan['expected'])
                self.assertTrue(ads.verify(self.g, plan, {}))
                plan = self.plan('deactivate')
                row.update(plan['expected'])
                self.assertTrue(ads.verify(self.g, plan, {}))
                budget = {'command': 'ads budget', 'params': {'campaignId': '7'},
                          'expected': {'dailyBudget': row['dailyBudget']}}
                self.assertFalse(ads.verify(self.g, budget, {}))

    def test_legacy_weekly_exception_is_switch_only(self):
        row = self.real_shape('TARGET_BIDS', 'CAMPAIGN_STATE_STOPPED',
                              'PLACEMENT_TOP_PROMOTION')
        self.plan('activate')
        for verb, opts in [('budget', {'daily_budget': '10'}),
                           ('add', {'sku': '12', 'bid': '1'}),
                           ('bid', {'sku': '11', 'bid': '1'}),
                           ('remove', {'sku': '11'})]:
            with self.subTest(verb=verb), self.assertRaises(ValueError):
                self.plan(verb, **opts)
        for field in ('dailyBudget', 'weeklyBudget'):
            saved = row[field]
            for value in (None, '', 'unknown', '-1', 0):
                row[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.plan('activate')
            row[field] = saved
        row['weeklyBudget'] = '0'
        with self.assertRaises(ValueError):
            self.plan('activate')

    def test_switch_snapshots_optional_controls_without_aliasing(self):
        for verb, state in [('activate', 'CAMPAIGN_STATE_STOPPED'),
                            ('deactivate', 'CAMPAIGN_STATE_RUNNING')]:
            row = self.real_shape('TARGET_BIDS', state, 'PLACEMENT_TOP_PROMOTION')
            original = self.plan(verb)
            row['autoIncrease']['enabled'] = True
            self.assertNotEqual(original['before'], self.plan(verb)['before'])
            self.assertEqual(original['before']['autoIncrease'], {'enabled': False})
            row['autoIncrease'] = None
            present = self.plan(verb)
            del row['autoIncrease']
            self.assertNotEqual(present['before'], self.plan(verb)['before'])
            self.g.owned.clear()
            if verb == 'activate':
                with self.assertRaises(ValueError):
                    self.plan(verb)

    def test_command_sets(self):
        self.assertFalse(ads.READS & ads.WRITES)
        self.assertEqual(ads.WRITES, {
            'ads create', 'ads add', 'ads remove', 'ads bid', 'ads budget',
            'ads activate', 'ads deactivate',
        })

    def test_money_exact(self):
        for value, expected in [('0.000001', '1'), ('1.000001', '1000001'),
                                ('123.456789', '123456789'), ('1', '1000000')]:
            with self.subTest(value=value):
                self.assertEqual(ads._money(value), expected)

    def test_money_rejects_ambiguous_or_nonpositive(self):
        for value in ['0', '0.000000', '-1', '+1', '01', '.1', '1.', '1e3',
                      'NaN', 'Infinity', '1,2', ' 1', '1 ', '1.0000001',
                      '1000000000000', 1, 1.1, True, ['1'], None]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                ads._money(value)

    def test_reads(self):
        for command, opts in [('ads list', {}), ('ads products', {'campaign_id': '7'}),
                              ('ads objects', {'campaign_id': '7'})]:
            with self.subTest(command=command):
                result = ads.read(self.g, command, opts)
                self.assertTrue(result['complete'])
                self.assertTrue(result['items'])

    def test_read_preserves_partial_not_complete(self):
        self.g.complete = False
        result = ads.read(self.g, 'ads list', {})
        self.assertFalse(result['complete'])

    def test_unknown_options_and_invalid_targets(self):
        for opts in [{'campaign_id': '7', 'store': 'elsewhere'},
                     {'campaign_id': '7', 'body': '{}'}, {'campaign_id': ['7']},
                     {'campaign_id': '../7'}, {'campaign_id': 7},
                     {'campaign_id': '0'}, {}]:
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                ads.prepare(self.g, 'ads deactivate', opts)
        with self.assertRaises(ValueError):
            ads.read(self.g, 'ads list', {'campaign_id': '7'})

    def test_create_exact_request_and_campaignid_readback(self):
        plan = self.create(daily_budget='12.345678')
        self.assertEqual(plan['params']['dailyBudget'], '12345678')
        self.assertEqual(plan['op'], 'CreateProductCampaignCPCV2')
        self.g.campaigns.append(campaign('99', **plan['expected']))
        self.g.calls.clear()
        self.assertTrue(ads.verify(self.g, plan, {'campaignId': '99'}))
        self.assertEqual(self.g.calls, [('ListCampaigns', {'campaignIds': ['99']})])
        self.assertFalse(ads.verify(self.g, plan, {'id': '99'}))

    def test_create_requires_all_pages_and_no_duplicate_title(self):
        self.g.complete = False
        with self.assertRaises(ValueError):
            self.create()
        self.g.complete = True
        self.g.campaigns.append(campaign('8', title='NEW SYNTHETIC'))
        with self.assertRaises(ValueError):
            self.create()

    def test_auto_strategy_requires_weekly(self):
        with self.assertRaises(ValueError):
            self.create(strategy='MAX_CLICKS')
        opts = {'title': 'Auto', 'placement': 'PLACEMENT_SEARCH_AND_CATEGORY',
                'strategy': 'MAX_CLICKS', 'weekly_budget': '1000.000001'}
        plan = ads.prepare(self.g, 'ads create', opts)
        self.assertEqual(plan['params']['weeklyBudget'], '1000000001')
        self.assertNotIn('dailyBudget', plan['params'])
        with self.assertRaises(ValueError):
            self.create(weekly_budget='100')

    def test_create_bad_options(self):
        for changes in [{'title': ''}, {'title': ' a'}, {'title': 'x\n'},
                        {'placement': 'PLACEMENT_INVALID'}, {'strategy': 'NO_AUTO_STRATEGY'},
                        {'sku': '11'}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.create(**changes)

    def test_add(self):
        plan = self.plan('add', sku='12', bid='2.5')
        self.assertEqual(plan['params'], {'campaignId': '7',
                                         'bids': [{'sku': '12', 'bid': '2500000'}]})
        self.assertFalse(ads.verify(self.g, plan, {}))
        self.g.products.append({'sku': '12', 'bid': '2500000'})
        self.assertTrue(ads.verify(self.g, plan, {}))
        self.g.products[-1]['bid'] = '2500001'
        self.assertFalse(ads.verify(self.g, plan, {}))

    def test_bid_and_remove_and_target_stability(self):
        bid = self.plan('bid', sku=['11'], bid='3')
        remove = self.plan('remove', sku='11')
        budget = self.plan('budget', daily_budget='100')
        self.assertEqual(bid['target'], remove['target'])
        self.assertEqual(bid['target'], budget['target'])
        self.assertEqual(remove['params'], {'campaignId': '7', 'sku': ['11']})
        self.assertEqual(bid['before']['products'], [{'sku': '11', 'bid': '1000000'}])
        self.assertFalse(ads.verify(self.g, remove, {}))
        self.g.products.clear()
        self.assertTrue(ads.verify(self.g, remove, {}))

    def test_membership_must_match(self):
        for verb, opts in [('add', {'sku': '11', 'bid': '1'}),
                           ('bid', {'sku': '12', 'bid': '1'}),
                           ('remove', {'sku': '12'}),
                           ('add', {'sku': ['12', '12'], 'bid': '1'})]:
            with self.subTest(verb=verb), self.assertRaises(ValueError):
                self.plan(verb, **opts)

    def test_missing_seller_product_rejected(self):
        self.g.owned.remove('12')
        with self.assertRaises(ValueError):
            self.plan('add', sku='12', bid='1')
        self.g.owned.remove('11')
        with self.assertRaises(ValueError):
            self.plan('remove', sku='11')

    def test_partial_members_not_treated_as_absence(self):
        self.g.complete = False
        with self.assertRaises(ValueError):
            self.plan('add', sku='12', bid='1')
        self.g.complete = True
        plan = self.plan('remove', sku='11')
        self.g.products = []
        self.g.complete = False
        self.assertFalse(ads.verify(self.g, plan, {}))

    def test_duplicate_remote_members_rejected(self):
        self.g.products *= 2
        with self.assertRaises(ValueError):
            self.plan('remove', sku='11')

    def test_budget_and_bid_state_validation(self):
        for field, value in [('dailyBudget', '0'), ('dailyBudget', None),
                             ('state', 'CAMPAIGN_STATE_ARCHIVED'),
                             ('paymentType', 'CPM'), ('advObjectType', 'BANNER'),
                             ('productCampaignMode', 'PRODUCT_CAMPAIGN_MODE_AUTO')]:
            self.g.campaigns = [campaign(**{field: value})]
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.plan('bid', sku='11', bid='1')
        self.g.campaigns = [campaign()]
        with self.assertRaises(ValueError):
            self.plan('bid', sku='11', bid='501')

    def test_current_bid_required_for_remove(self):
        del self.g.products[0]['bid']
        with self.assertRaises(ValueError):
            self.plan('remove', sku='11')

    def test_budget_verify_exact(self):
        plan = self.plan('budget', daily_budget='42.000001')
        self.assertEqual(plan['params']['dailyBudget'], '42000001')
        self.assertFalse(ads.verify(self.g, plan, {'campaignId': '8'}))
        self.assertFalse(ads.verify(self.g, plan, {'campaignId': '7'}))
        self.g.campaigns[0]['dailyBudget'] = '42000001'
        self.assertTrue(ads.verify(self.g, plan, {'campaignId': '7'}))

    def test_weekly_budget_existing_auto_campaign(self):
        self.g.campaigns[0]['productAutopilotStrategy'] = 'MAX_CLICKS'
        with self.assertRaises(ValueError):
            self.plan('budget', daily_budget='10')
        plan = self.plan('budget', weekly_budget='123')
        self.assertEqual(plan['params']['weeklyBudget'], '123000000')
        with self.assertRaises(ValueError):
            self.plan('bid', sku='11', bid='1')

    def test_auto_add_without_manual_bid(self):
        self.g.campaigns[0]['productAutopilotStrategy'] = 'MAX_CLICKS'
        plan = self.plan('add', sku='12')
        self.assertEqual(plan['params']['bids'], [{'sku': '12'}])
        self.assertFalse(ads.verify(self.g, plan, {}))
        self.g.products.append({'sku': '12'})
        self.assertTrue(ads.verify(self.g, plan, {}))
        with self.assertRaises(ValueError):
            self.plan('add', sku='12', bid='1')

    def test_activate_deactivate_strict_state(self):
        plan = self.plan('activate')
        self.assertFalse(ads.verify(self.g, plan, {'id': '7'}))
        self.g.campaigns[0]['state'] = 'CAMPAIGN_STATE_RUNNING'
        self.assertTrue(ads.verify(self.g, plan, {'id': '7'}))
        stop = self.plan('deactivate')
        self.g.campaigns[0]['state'] = 'CAMPAIGN_STATE_INACTIVE'
        self.assertFalse(ads.verify(self.g, stop, {'id': '7'}))
        self.g.campaigns[0]['state'] = 'CAMPAIGN_STATE_STOPPED'
        self.assertTrue(ads.verify(self.g, stop, {'id': '7'}))
        with self.assertRaises(ValueError):
            self.plan('deactivate')

    def test_activate_snapshot_binds_all_members_and_delivery_settings(self):
        self.g.owned.add('2')
        self.g.products = [{'sku': '11', 'bid': '1000000', 'targetCir': '10'},
                           {'sku': '2', 'bid': '2000000', 'targetCir': '12'}]
        self.g.campaigns[0].update(targetCir='15', autopilot={'maxBid': '3000000'})
        original = self.plan('activate')
        self.assertEqual(original['before']['products'], [self.g.products[1], self.g.products[0]])
        self.assertEqual(original['before']['targetCir'], '15')
        self.assertEqual(original['params'], {'campaignId': '7'})
        self.g.products.reverse()
        self.assertEqual(self.plan('activate'), original)
        # Guard compares re-prepared plans; each mutation must invalidate approval.
        changes = [
            lambda: self.g.products[0].update(bid='2000001'),
            lambda: self.g.products[0].update(targetCir='13'),
            lambda: self.g.products.pop(),
            lambda: self.g.products.append({'sku': '12', 'bid': '1000000'}),
            lambda: self.g.products[0].update(sku='12'),
            lambda: self.g.campaigns[0].update(targetCir='16'),
            lambda: self.g.campaigns[0]['autopilot'].update(maxBid='4000000'),
            lambda: self.g.campaigns[0].update(weeklyBudget='4000000000'),
        ]
        products = copy.deepcopy(self.g.products)
        campaigns = copy.deepcopy(self.g.campaigns)
        for change in changes:
            self.g.products = copy.deepcopy(products)
            self.g.campaigns = copy.deepcopy(campaigns)
            change()
            revised = self.plan('activate')
            self.assertEqual(revised['target'], original['target'])
            self.assertEqual(revised['params'], original['params'])
            self.assertNotEqual(revised['before'], original['before'])
        # Previously returned plans must not alias mutable service data.
        self.assertEqual(original['before']['autopilot'], {'maxBid': '3000000'})
        self.assertEqual(original['before']['products'][0]['bid'], '2000000')

    def test_activate_snapshot_binds_schedule_and_spending_fields(self):
        baseline = {
            'fromDate': '2026-07-01', 'toDate': '2026-07-31',
            'budget': '9000000000', 'dailyBudget': '500000000',
            'weeklyBudget': '3500000000', 'bid': '1000000',
            'targetCir': '15', 'autopilot': {'maxBid': '3000000'},
            'productCampaignMode': 'PRODUCT_CAMPAIGN_MODE_MANUAL',
            'productAutopilotStrategy': 'TARGET_BIDS',
            'placement': 'PLACEMENT_SEARCH_AND_CATEGORY',
        }
        changes = {
            'fromDate': '2026-07-02', 'toDate': '2026-08-01',
            'budget': '10000000000', 'dailyBudget': '600000000',
            'weeklyBudget': '4000000000', 'bid': '2000000',
            'targetCir': '16', 'autopilot': {'maxBid': '4000000'},
            'productCampaignMode': 'PRODUCT_CAMPAIGN_MODE_AUTO',
            'productAutopilotStrategy': 'MAX_CLICKS',
            'placement': 'PLACEMENT_TOP_PROMOTION',
        }
        self.g.campaigns[0].update(copy.deepcopy(baseline))
        original = self.plan('activate')
        for key, value in baseline.items():
            self.assertEqual(original['before'][key], value)
        self.assertEqual(self.plan('activate'), original)
        for key, value in changes.items():
            with self.subTest(field=key):
                self.g.campaigns = [campaign(**copy.deepcopy(baseline))]
                self.g.campaigns[0][key] = copy.deepcopy(value)
                revised = self.plan('activate')
                self.assertEqual(revised['target'], original['target'])
                self.assertEqual(revised['params'], original['params'])
                self.assertNotEqual(revised['before'], original['before'])
        self.assertEqual(original['before']['autopilot'], baseline['autopilot'])

    def test_activate_snapshot_tracks_optional_spending_field_presence(self):
        for key, value in [('fromDate', '2026-07-01'), ('toDate', '2026-07-31'),
                           ('budget', '9000000000')]:
            with self.subTest(field=key):
                self.g = Fake()
                absent = self.plan('activate')
                self.assertNotIn(key, absent['before'])
                for current in (None, '', value):
                    self.g.campaigns[0][key] = current
                    present = self.plan('activate')
                    self.assertIn(key, present['before'])
                    self.assertEqual(present['before'][key], current)
                    self.assertNotEqual(present['before'], absent['before'])
                del self.g.campaigns[0][key]
                self.assertEqual(self.plan('activate'), absent)

    def test_activate_snapshot_includes_auto_strategy_products(self):
        self.g.campaigns[0]['productAutopilotStrategy'] = 'TARGET_CIR'
        self.g.products = [{'sku': '11', 'targetCir': '10'}]
        original = self.plan('activate')
        self.g.products[0]['targetCir'] = '20'
        self.assertNotEqual(original['before'], self.plan('activate')['before'])

    def test_activate_needs_members_and_owned_products(self):
        self.g.products = []
        with self.assertRaises(ValueError):
            self.plan('activate')
        self.g.products = [{'sku': '13', 'bid': '1'}]
        with self.assertRaises(ValueError):
            self.plan('activate')

    def test_contract_rejection_on_read_and_write(self):
        self.g.bad_description = 'ListCampaigns'
        with self.assertRaises(ValueError):
            self.plan('budget', daily_budget='10')
        self.g.bad_description = 'PatchProductCampaign'
        with self.assertRaises(ValueError):
            self.plan('budget', daily_budget='10')

    def test_campaign_missing_or_ambiguous_and_receipt_mismatch(self):
        with self.assertRaises(ValueError):
            ads.prepare(self.g, 'ads activate', {'campaign_id': '8'})
        plan = self.plan('bid', sku='11', bid='1')
        self.assertFalse(ads.verify(self.g, plan, {'id': '8'}))
        self.g.campaigns *= 2
        with self.assertRaises(ValueError):
            self.plan('activate')

    def test_partial_errors_and_malformed_verification(self):
        plan = self.plan('remove', sku='11')
        self.g.products.clear()
        self.g.errors = [{'code': 'partial'}]
        self.assertFalse(ads.verify(self.g, plan, {}))
        with self.assertRaises(ValueError):
            self.create()
        for bad in [None, {}, {'command': 'ads remove'}, {'command': 'ads unknown'}]:
            self.assertFalse(ads.verify(self.g, bad, {}))

    def test_error_or_rejected_receipt_never_verifies_any_write(self):
        for verb in ('create', 'add', 'remove', 'bid', 'budget', 'activate', 'deactivate'):
            self.g = Fake()
            if verb == 'create':
                plan = self.create()
                self.g.campaigns.append(campaign('99', **plan['expected']))
                receipt = {'campaignId': '99'}
            else:
                if verb == 'deactivate':
                    self.g.campaigns[0]['state'] = 'CAMPAIGN_STATE_RUNNING'
                opts = {'add': {'sku': '12', 'bid': '2'},
                        'remove': {'sku': '11'}, 'bid': {'sku': '11', 'bid': '2'},
                        'budget': {'daily_budget': '42'}}.get(verb, {})
                plan = self.plan(verb, **opts)
                receipt = {'campaignId': '7'}
                if verb in {'activate', 'deactivate', 'budget'}:
                    self.g.campaigns[0].update(plan['expected'])
                elif verb == 'remove':
                    self.g.products = []
                else:
                    self.g.products = copy.deepcopy(plan['expected']['bids'])
            self.assertTrue(ads.verify(self.g, plan, receipt), verb)
            for failure in [
                {'error': None}, {'error': ''}, {'errors': []},
                {'error': 'synthetic-secret-not-for-output'},
                {'result': {'errors': [{'code': 'denied'}]}},
                {'items': [{'error': 'rejected'}]},
                {'status': 'REJECTED'}, {'state': 'failed'},
                {'status': 'denied'}, {'success': False}, {'accepted': False},
                {'ok': False}, {'rejected': True}, {'rejected': ['11']},
                {'rejected': {'sku': '11'}}, {'rejected': 'denied'},
                {'result': {'rejected': ['11']}}, {'result': {'success': False}},
                {'_raw': ''}, {'_raw': 'unparsed'}, {'result': {'_raw': None}},
                {'status': 'pending'},
                {'status': 'processing'}, {'status': 'queued'},
                {'status': 'in_progress'}, {'status': 'cancelled'},
                *[{key: value} for key in ('status', 'state')
                  for value in ('unknown', 'UNKNOWN', 'UnKnOwN')],
                {'result': {'items': [{'state': 'UNKNOWN'}]}}, 

            ]:
                self.g.calls.clear()
                self.g.pages.clear()
                with self.subTest(verb=verb, failure=failure):
                    self.assertFalse(ads.verify(self.g, plan, {**receipt, **failure}))
                    self.assertEqual(self.g.calls, [])
                    self.assertEqual(self.g.pages, [])

    def test_bid_readback_requires_exact_string_microrubles(self):
        plan = self.plan('bid', sku='11', bid='1.000001')
        for value in [1000001, 1.000001, '1.000001', '01000001', None, True, '1000000']:
            self.g.products[0]['bid'] = value
            with self.subTest(value=value):
                self.assertFalse(ads.verify(self.g, plan, {}))
        self.g.products[0]['bid'] = '1000001'
        self.g.pages.clear()
        self.assertTrue(ads.verify(self.g, plan, {}))
        self.assertEqual(self.g.pages, [('GetProductsV2', {'campaignId': '7'})])

    def test_bid_all_members_bound_before_and_after(self):
        other = {'sku': '12', 'bid': '2500000'}
        self.g.products.insert(0, other)
        plan = self.plan('bid', sku='11', bid='2')
        target = {'sku': '11', 'bid': '2000000'}
        self.assertEqual(plan['params'], {'campaignId': '7', 'bids': [target]})
        self.assertEqual(plan['before']['products'], [{'sku': '11', 'bid': '1000000'}, other])
        self.g.products.reverse()
        self.assertEqual(plan, self.plan('bid', sku='11', bid='2'))
        self.g.products = [target, other]
        self.assertTrue(ads.verify(self.g, plan, {}))
        for rows in ([], [dict(other, bid='2500001')], [dict(other, bid=2500000)],
                     [{'sku': '12'}], [dict(other, sku='13')], [other, other],
                     [other, dict(other, sku='13')]):
            with self.subTest(rows=rows):
                self.g.products = [target, *rows]
                self.assertFalse(ads.verify(self.g, plan, {}))
        self.g.products = [target, other]
        self.g.complete = False
        self.assertFalse(ads.verify(self.g, plan, {}))

    def test_bid_requires_valid_non_target_bid_at_preview(self):
        invalid = [{'sku': 12, 'bid': '2500000'}, {'sku': '12'}]
        invalid.extend({'sku': '12', 'bid': bad} for bad in
                       (None, True, 2500000, '2.5', '', '02500000', str(2**63)))
        for row in invalid:
            self.g.products[1:] = [row]
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.plan('bid', sku='11', bid='2')

    def test_bid_multiple_targets_only_update_requested_members(self):
        other = {'sku': '13', 'bid': '1'}
        self.g.products.extend([{'sku': '12', 'bid': '123'}, other])
        plan = self.plan('bid', sku=['12', '11'], bid='2')
        bids = [{'sku': '12', 'bid': '2000000'}, {'sku': '11', 'bid': '2000000'}]
        self.assertEqual(plan['params']['bids'], bids)
        self.g.products = [other, *bids]
        self.assertTrue(ads.verify(self.g, plan, {}))
        self.g.products[1]['bid'] = '123'
        self.assertFalse(ads.verify(self.g, plan, {}))

    def test_budgets_readback_requires_exact_string_microrubles(self):
        for strategy, option, field in [('TARGET_BIDS', 'daily_budget', 'dailyBudget'),
                                         ('MAX_CLICKS', 'weekly_budget', 'weeklyBudget')]:
            self.g = Fake()
            self.g.campaigns[0]['productAutopilotStrategy'] = strategy
            plan = self.plan('budget', **{option: '42.000001'})
            for value in [42000001, 42.000001, '42.000001', '042000001', None, '42000000']:
                self.g.campaigns[0][field] = value
                with self.subTest(strategy=strategy, value=value):
                    self.assertFalse(ads.verify(self.g, plan, {}))
            self.g.campaigns[0][field] = '42000001'
            self.g.calls.clear()
            self.assertTrue(ads.verify(self.g, plan, {}))
            self.assertEqual(self.g.calls, [('ListCampaigns', {'campaignIds': ['7']})])

    def test_state_readback_uses_campaignids_and_never_first_unfiltered_row(self):
        self.g.campaigns.insert(0, campaign('8', state='CAMPAIGN_STATE_RUNNING'))
        plan = self.plan('activate')
        self.assertFalse(ads.verify(self.g, plan, {}))
        self.g.campaigns[1]['state'] = 'CAMPAIGN_STATE_RUNNING'
        self.g.calls.clear()
        self.assertTrue(ads.verify(self.g, plan, {}))
        self.assertEqual(self.g.calls, [('ListCampaigns', {'campaignIds': ['7']})])
        stop = self.plan('deactivate')
        self.g.campaigns[0]['state'] = 'CAMPAIGN_STATE_STOPPED'
        self.assertFalse(ads.verify(self.g, stop, {}))
        self.g.campaigns[1]['state'] = 'CAMPAIGN_STATE_STOPPED'
        self.g.calls.clear()
        self.assertTrue(ads.verify(self.g, stop, {}))
        self.assertEqual(self.g.calls, [('ListCampaigns', {'campaignIds': ['7']})])

    def test_failure_does_not_leak(self):
        self.g.explode = True
        with self.assertRaises(ValueError) as caught:
            self.plan('activate')
        self.assertNotIn('secret', str(caught.exception))
        self.assertFalse(ads.verify(self.g, {'command': 'ads create'}, {}))

    def test_no_shared_state_and_bounded_read_counts(self):
        def worker(_):
            fake = Fake()
            plan = ads.prepare(fake, 'ads bid', {'campaign_id': '7', 'sku': '11', 'bid': '1'})
            self.assertEqual(len(fake.calls), 2)  # campaign + seller ownership
            self.assertEqual(len(fake.pages), 1)  # complete membership
            fake.calls.clear()
            fake.pages.clear()
            self.assertTrue(ads.verify(fake, plan, {}))
            self.assertEqual(fake.calls, [])
            self.assertEqual(fake.pages, [('GetProductsV2', {'campaignId': '7'})])
            return plan
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(worker, range(12)))
        self.assertTrue(all(plan == results[0] for plan in results))
        results[0]['params']['bids'][0]['bid'] = '9'
        self.assertEqual(results[1]['params']['bids'][0]['bid'], '1000000')


if __name__ == '__main__':
    unittest.main()
