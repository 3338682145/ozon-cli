"""Small, fail-closed advertising plans. This module never submits writes."""
from __future__ import annotations

import copy
import re

from read_status import read_failed

READS = frozenset({'ads list', 'ads products', 'ads objects'})
WRITES = frozenset('ads ' + verb for verb in
                   ('create', 'add', 'remove', 'bid', 'budget', 'activate', 'deactivate'))
_STRATEGIES = {'MAX_CLICKS', 'TOP_MAX_CLICKS', 'TARGET_BIDS', 'TOP_PROMOTION', 'TARGET_CIR'}
_PLACEMENTS = {'PLACEMENT_SEARCH_AND_CATEGORY', 'PLACEMENT_TOP_PROMOTION'}
_EDITABLE = {'CAMPAIGN_STATE_RUNNING', 'CAMPAIGN_STATE_PLANNED',
             'CAMPAIGN_STATE_STOPPED', 'CAMPAIGN_STATE_INACTIVE'}
_AUTO = _STRATEGIES - {'TARGET_BIDS'}
_OPTIONS = {
    'ads list': set(),
    'ads products': {'campaign_id'}, 'ads objects': {'campaign_id'},
    'ads create': {'title', 'placement', 'strategy', 'daily_budget', 'weekly_budget'},
    'ads add': {'campaign_id', 'sku', 'bid'},
    'ads remove': {'campaign_id', 'sku'},
    'ads bid': {'campaign_id', 'sku', 'bid'},
    'ads budget': {'campaign_id', 'daily_budget', 'weekly_budget'},
    'ads activate': {'campaign_id'}, 'ads deactivate': {'campaign_id'},
}


def _fail():
    raise ValueError('Advertising request rejected') from None


def _options(command, opts, allowed):
    if command not in allowed or type(opts) is not dict or set(opts) - _OPTIONS[command]:
        _fail()


def _id(value):
    if type(value) is not str or not re.fullmatch(r'[1-9][0-9]{0,19}', value):
        _fail()
    return value


def _remote_id(value):
    if type(value) is int:
        value = str(value)
    return _id(value)


def _money(value):
    # String arithmetic: no float rounding, decimal context or exponent notation.
    if type(value) is not str or not re.fullmatch(r'(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?', value):
        _fail()
    whole, _, fraction = value.partition('.')
    amount = int(whole) * 1_000_000 + int(fraction.ljust(6, '0') or '0')
    if not 0 < amount <= 2**63 - 1:
        _fail()
    return str(amount)


def _micro(value):
    if type(value) is not str or not re.fullmatch(r'(?:0|[1-9][0-9]{0,18})', value):
        _fail()
    if int(value) > 2**63 - 1:
        _fail()
    return int(value)


def _require(g, op):
    import contracts
    contracts.require(op, g.describe(op))


def _call(g, op, params):
    _require(g, op)
    result = g.call(op, params)
    if read_failed(result):
        _fail()
    return result


def _fetch(g, op, params):
    import paging
    _require(g, op)
    result = paging.fetch(g, op, params)
    if (type(result) is not dict or type(result.get('complete')) is not bool
            or type(result.get('items')) is not list or type(result.get('errors')) is not list
            or type(result.get('meta')) is not dict):
        _fail()
    return result


def _all(g, op, params):
    result = _fetch(g, op, params)
    if not result['complete'] or result['errors']:
        _fail()
    return result['items']


def _unique(rows, key):
    found = {}
    for row in rows:
        if type(row) is not dict:
            _fail()
        ident = _remote_id(row.get(key))
        if ident in found:
            _fail()
        found[ident] = row
    return found


def _campaign(g, ident, flexible=False):
    # Filter by the actual ID, never by a title or an unfiltered first page.
    result = _call(g, 'ListCampaigns', {'campaignIds': [ident]})
    rows = result.get('list')
    if type(rows) is not list or len(rows) != 1:
        _fail()
    row = rows[0]
    if type(row) is not dict or _remote_id(row.get('id')) != ident:
        _fail()
    payments = [row[key] for key in ('PaymentType', 'paymentType') if key in row]
    if row.get('advObjectType') != 'SKU' or not payments or any(value != 'CPC' for value in payments):
        _fail()
    if not flexible and (row.get('paymentType') != 'CPC'
                         or type(row.get('placement')) is not str):
        _fail()
    _placement(row)
    return row


def _placement(campaign):
    value = campaign.get('placement')
    if type(value) is list:
        if len(value) != 1:
            _fail()
        value = value[0]
    if type(value) is not str or value not in _PLACEMENTS:
        _fail()
    return value


def _budget(campaign, switching=False):
    strategy = campaign.get('productAutopilotStrategy')
    if strategy not in _STRATEGIES:
        _fail()
    key = 'weeklyBudget' if strategy in _AUTO else 'dailyBudget'
    amount = _micro(campaign.get(key))
    if amount <= 0:
        # Legacy weekly-funded TARGET_BIDS is valid only for state switches.
        if not (switching and strategy == 'TARGET_BIDS'
                and amount == 0 and _micro(campaign.get('weeklyBudget')) > 0):
            _fail()
        key = 'weeklyBudget'
    return key


def _editable(campaign, switching=False):
    if campaign.get('state') not in _EDITABLE:
        _fail()
    _budget(campaign, switching)
    _placement(campaign)


def _members(g, ident):
    return _unique(_all(g, 'GetProductsV2', {'campaignId': ident}), 'sku')


def _skus(value):
    values = value if type(value) is list else [value]
    if not values or len(values) > 100:
        _fail()
    ids = [_id(item) for item in values]
    if len(set(ids)) != len(ids):
        _fail()
    return ids


def _owned(g, skus):
    result = _call(g, 'ProductAPI_GetProductInfoList', {'sku': skus})
    rows = result.get('items')
    if type(rows) is not list:
        _fail()
    products = _unique(rows, 'sku')
    if set(products) != set(skus):
        _fail()
    for row in products.values():
        if row.get('is_archived') is not False or row.get('is_autoarchived') is not False:
            _fail()


def _title(value):
    if (type(value) is not str or not value.strip() or value != value.strip()
            or len(value) > 255 or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)):
        _fail()
    return value


def _new_budget(opts, strategy):
    key = 'weekly_budget' if strategy in _AUTO else 'daily_budget'
    other = 'daily_budget' if key == 'weekly_budget' else 'weekly_budget'
    if key not in opts or other in opts:
        _fail()
    return {'weekly_budget': 'weeklyBudget', 'daily_budget': 'dailyBudget'}[key], _money(opts[key])


def read(g, command, opts):
    try:
        _options(command, opts, READS)
        if command == 'ads list':
            return _fetch(g, 'ListCampaigns', {})
        ident = _id(opts.get('campaign_id'))
        _campaign(g, ident, flexible=command == 'ads products')
        if command == 'ads products':
            return _fetch(g, 'GetProductsV2', {'campaignId': ident})
        result = _call(g, 'ListCampaignObjects', {'campaignId': ident})
        rows = result.get('list')
        if type(rows) is not list:
            _fail()
        _unique(rows, 'id')
        return {'complete': True, 'items': rows, 'errors': [], 'meta': {}}
    except Exception:
        _fail()


def prepare(g, command, opts):
    try:
        return _prepare(g, command, opts)
    except Exception:
        _fail()


def _prepare(g, command, opts):
    _options(command, opts, WRITES)
    if command == 'ads create':
        title = _title(opts.get('title'))
        placement, strategy = opts.get('placement'), opts.get('strategy')
        if placement not in _PLACEMENTS or strategy not in _STRATEGIES:
            _fail()
        key, amount = _new_budget(opts, strategy)
        rows = _all(g, 'ListCampaigns', {})
        _unique(rows, 'id')
        for row in rows:
            existing = _title(row.get('title'))
            if existing.casefold() == title.casefold():
                _fail()
        params = {'title': title, 'placement': placement,
                  'productAutopilotStrategy': strategy, key: amount}
        op = 'CreateProductCampaignCPCV2'
        _require(g, op)
        return {'op': op, 'params': params, 'target': 'ads:title:' + title.casefold(),
                'before': {'title_available': True}, 'expected': dict(params),
                'command': command}

    ident = _id(opts.get('campaign_id'))
    switching = command in {'ads activate', 'ads deactivate'}
    campaign = _campaign(g, ident, flexible=switching)
    _editable(campaign, switching)
    before = {key: campaign[key] for key in
              ('id', 'state', 'title', 'paymentType', 'advObjectType', 'placement',
               'productAutopilotStrategy') if key in campaign}
    budget_key = _budget(campaign, switching)
    before[budget_key] = campaign[budget_key]
    if switching:
        # Bind all returned settings, including optional/novel spending controls
        # and their exact presence. Never infer a missing cap to be zero.
        before = copy.deepcopy(campaign)
    params = {'campaignId': ident}
    expected = {}
    if command in {'ads add', 'ads remove', 'ads bid'}:
        # Automatic SKU enrollment cannot be changed safely as manual membership.
        if campaign.get('productCampaignMode') != 'PRODUCT_CAMPAIGN_MODE_MANUAL':
            _fail()
        autopilot = campaign.get('autopilot', {})
        if type(autopilot) is not dict or autopilot.get('skuAddMode') == 'PRODUCT_CAMPAIGN_SKU_ADD_MODE_AUTO':
            _fail()
        skus = _skus(opts.get('sku'))
        manual_bids = campaign['productAutopilotStrategy'] == 'TARGET_BIDS'
        amount = None
        if command == 'ads bid' or (command == 'ads add' and manual_bids):
            amount = _money(opts.get('bid'))
        elif 'bid' in opts:
            _fail()
        if amount is not None and not manual_bids:
            _fail()
        if amount is not None and int(amount) > _micro(campaign[budget_key]):
            _fail()
        members = _members(g, ident)
        _owned(g, skus)
        present = set(skus) & set(members)
        if (command == 'ads add' and present) or (command != 'ads add' and present != set(skus)):
            _fail()
        before['products'] = []
        # Bind the full campaign to confirmation, but only submit requested SKUs.
        snapshot_skus = sorted(members, key=int) if command == 'ads bid' else skus
        for sku in snapshot_skus:
            if sku in members:
                row = members[sku]
                if command == 'ads bid':
                    _id(row['sku'])
                _micro(row.get('bid'))
                before['products'].append({'sku': sku, 'bid': row['bid']})
        if command == 'ads remove':
            op = 'DeleteProducts'
            params['sku'] = skus
            expected = {'absent': skus}
        else:
            op = 'AddProducts' if command == 'ads add' else 'UpdateProducts'
            params['bids'] = [{'sku': sku, **({'bid': amount} if amount is not None else {})}
                              for sku in skus]
            expected = {'bids': params['bids']}
    elif command == 'ads budget':
        key, amount = _new_budget(opts, campaign['productAutopilotStrategy'])
        op = 'PatchProductCampaign'
        params[key] = amount
        expected = {key: amount}
    elif command == 'ads activate':
        if campaign['state'] not in {'CAMPAIGN_STATE_STOPPED', 'CAMPAIGN_STATE_INACTIVE', 'CAMPAIGN_STATE_PLANNED'}:
            _fail()
        members = _members(g, ident)
        if not members:
            _fail()
        # Bind approval to all current membership and bidding settings, not just
        # the campaign state. Keep every returned product field (including bid
        # and targetCir) so automatic strategies are covered too.
        skus = sorted(members, key=int)
        before['products'] = [copy.deepcopy({**members[sku], 'sku': sku}) for sku in skus]
        # Schedule and every budget cap also affect the spending approved here.
        # Preserve presence and exact values, including unset/empty dates.
        for key in ('fromDate', 'toDate', 'targetCir', 'bid', 'autopilot',
                    'productCampaignMode', 'dailyBudget', 'weeklyBudget', 'budget'):
            if key in campaign:
                before[key] = copy.deepcopy(campaign[key])
        for start in range(0, len(skus), 100):
            _owned(g, skus[start:start + 100])
        op = 'ActivateCampaign'
        expected = {'state': 'CAMPAIGN_STATE_RUNNING'}
    else:
        if campaign['state'] != 'CAMPAIGN_STATE_RUNNING':
            _fail()
        op = 'DeactivateCampaign'
        expected = {'state': 'CAMPAIGN_STATE_STOPPED'}
    _require(g, op)
    return {'op': op, 'params': params, 'target': 'ads:campaign:' + ident,
            'before': before, 'expected': expected, 'command': command}


def _receipt_failed(value):
    # Inspect the raw receipt, including per-item errors; even an empty error
    # field is not affirmative evidence of an accepted write.
    if type(value) is list:
        return any(_receipt_failed(item) for item in value)
    if type(value) is not dict:
        return False
    for key, item in value.items():
        if key in {'_raw', 'error', 'errors'}:
            return True
        if key in {'success', 'accepted', 'ok'} and item is False:
            return True
        if key == 'rejected' and item:
            return True
        if (key in {'status', 'state'} and type(item) is str
                and item.casefold() in {'rejected', 'denied', 'failed', 'failure',
                                        'error', 'declined', 'refused', 'cancelled',
                                        'canceled', 'pending', 'processing', 'queued',
                                        'in_progress', 'unknown'}):
            return True
        if _receipt_failed(item):
            return True
    return False


def verify(g, plan, receipt):
    """One logical read-back; no polling, writes or inference from a receipt alone."""
    try:
        if type(plan) is not dict or type(receipt) is not dict or _receipt_failed(receipt):
            return False
        command = plan['command']
        if command not in WRITES:
            return False
        expected = plan['expected']
        if command == 'ads create':
            # The create endpoint returns campaignId, NOT id.
            ident = _remote_id(receipt.get('campaignId'))
        else:
            ident = _id(plan['params']['campaignId'])
            for key in ('id', 'campaignId'):
                if key in receipt and _remote_id(receipt[key]) != ident:
                    return False
        if command in {'ads add', 'ads bid', 'ads remove'}:
            members = _members(g, ident)
            if command == 'ads remove':
                return bool(expected['absent']) and all(sku not in members for sku in expected['absent'])
            if command == 'ads bid':
                desired = _unique(plan['before']['products'], 'sku')
                changes = _unique(expected['bids'], 'sku')
                if not changes or not changes.keys() <= desired.keys():
                    return False
                desired.update(changes)
                return desired.keys() == members.keys() and all(
                    members[sku].get('sku') == sku and members[sku].get('bid') == row['bid']
                    for sku, row in desired.items())
            return bool(expected['bids']) and all(
                row['sku'] in members and all(members[row['sku']].get(key) == value
                                             for key, value in row.items())
                for row in expected['bids'])
        campaign = _campaign(g, ident, flexible=command in {'ads activate', 'ads deactivate'})
        return bool(expected) and all(campaign.get(key) == value for key, value in expected.items())
    except Exception:
        return False
