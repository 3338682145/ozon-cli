"""Small, fail-closed trade plans; all writes belong to guard/Gateway."""
from decimal import Decimal, InvalidOperation
import re

from read_status import read_failed

READS = {'warehouse list', 'stock warehouse', 'promo list', 'promo candidates', 'promo members'}
WRITES = {'price set', 'stock set', 'promo join', 'promo update', 'promo leave'}
INFO = 'ProductAPI_GetProductInfoList'
PRICES = 'ProductAPI_GetProductInfoPrices'
STOCKS = 'ProductAPI_GetProductInfoStocksByWarehouseFbsV2'
WAREHOUSES = 'WarehouseListV2'
ACTIONS = 'Promos'
CANDIDATES = 'ActionsCandidates'
MEMBERS = 'ActionsProducts'
OPS = {'price set': 'ProductAPI_ImportProductsPrices', 'stock set': 'ProductAPI_ProductsStocksV2',
       'promo join': 'ActionsProductsUpdate', 'promo update': 'ActionsProductsUpdate'}
PROMO_WARNING = '加入或更新活动可能改变商品卡限价；价格超过活动上限可能导致商品退出活动。'
LEAVE_REJECTION = ('拒绝退出活动：v1 退出接口已停用，v2 ActionsProductsDeactivate 仅适用于促销码；'
                   '活动类型无可靠枚举，且普通活动退出时限价调整方向的文档自相矛盾。')
CURRENCIES = {'RUB', 'CNY', 'BYN', 'KZT', 'EUR', 'USD'}


def _fail():
    raise ValueError('Trade request rejected') from None


def _options(opts, required, optional=()):
    if type(opts) is not dict or not set(required) <= opts.keys() or not opts.keys() <= set(required) | set(optional):
        _fail()
    if any(type(v) is not str or not v or len(v) > 256 or any(ord(c) < 32 for c in v) for v in opts.values()):
        _fail()


def _integer(value, zero=False):
    if type(value) is not str or not re.fullmatch(r'0|[1-9][0-9]{0,18}', value):
        _fail()
    n = int(value)
    if n > 2**63 - 1 or n < (0 if zero else 1):
        _fail()
    return n


def _money(value, zero=False):
    if type(value) is not str or not re.fullmatch(r'(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?', value):
        _fail()
    d = Decimal(value)
    if d < 0 or (not zero and d == 0):
        _fail()
    return format(d, 'f')


def _decimal(value):
    if type(value) not in (str, int, float) or isinstance(value, bool):
        _fail()
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        _fail()
    if not d.is_finite() or d < 0:
        _fail()
    return d


def _id(value, wanted):
    return type(value) is int and value == wanted or type(value) is str and value == str(wanted)


def _request(g, op, params, members=False):
    import contracts
    contracts.require(op, g.describe(op))
    result = g.members(op, params) if members else g.call(op, params)
    if read_failed(result):
        from machine import report_failure
        report_failure('upstream_failed')
        _fail()
    return result


def _pages(g, op, params, key, cursor='cursor', members=False):
    rows, seen = [], set()
    params = dict(params, limit=100)
    for _ in range(20):
        data = _request(g, op, params, members)
        page = data.get(key)
        if type(page) is not list or any(type(row) is not dict for row in page):
            _fail()
        rows.extend(page)
        token = data.get(cursor, '')
        if type(token) is not str or type(data.get('has_next', False)) is not bool:
            _fail()
        if op == STOCKS:
            if not page and (data.get('has_next') is not False or token):
                _fail()
            totals = [data[k] for k in ('total', 'total_items') if k in data]
            if any(type(n) is not int or n < len(rows) or n != totals[0] for n in totals):
                _fail()
        if data.get('has_next') is False or not token:
            if not token and data.get('has_next') is True:
                _fail()
            # A declared total must agree before claiming completion.
            total = data.get('total', data.get('total_items'))
            if total is not None and (type(total) is not int or total != len(rows)):
                _fail()
            return rows
        if token in seen or not page:
            _fail()
        seen.add(token)
        params[cursor] = token
    _fail()


def _one(rows, field, ident):
    found = [r for r in rows if _id(r.get(field), ident)]
    if len(found) != 1:
        _fail()
    return found[0]


def _product(g, pid):
    data = _request(g, INFO, {'product_id': [str(pid)]})
    rows = data.get('items')
    if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
        _fail()
    row = _one(rows, 'id', pid)
    if type(row.get('offer_id')) is not str or not row['offer_id'] or row.get('currency_code') not in CURRENCIES:
        _fail()
    if row.get('is_archived') is True or row.get('is_autoarchived') is True:
        _fail()
    return {'product_id': pid, 'offer_id': row['offer_id'], 'currency': row['currency_code'],
            'price': str(_decimal(row.get('price'))), 'stocks': row.get('stocks')}


def _price(g, pid, offer):
    row = _one(_pages(g, PRICES, {'filter': {'product_id': [str(pid)], 'visibility': 'ALL'}}, 'items'), 'product_id', pid)
    if row.get('offer_id') != offer or type(row.get('price')) is not dict:
        _fail()
    price = row['price']
    if type(price.get('price')) not in (int, float) or price.get('currency_code') not in CURRENCIES:
        _fail()
    result = {'price': str(_decimal(price['price'])), 'currency': price['currency_code']}
    for name in ('old_price', 'min_price'):
        if name in price:
            result[name] = str(_decimal(price[name]))
    return result


def _stock(g, pid, offer, wid, *, initial=False):
    rows = _pages(g, STOCKS, {'offer_id': [offer]}, 'products')
    if initial and not rows:
        # Absence is a distinct precondition. A subsequent row invalidates confirmation.
        return {'product_id': pid, 'offer_id': offer, 'warehouse_id': wid, 'row_present': False}
    matches = [r for r in rows if _id(r.get('product_id'), pid) and _id(r.get('warehouse_id'), wid) and r.get('offer_id') == offer]
    if len(matches) != 1:
        _fail()
    row = matches[0]
    for key in ('free_stock', 'present', 'reserved'):
        if type(row.get(key)) is not int or row[key] < 0:
            _fail()
    return {k: row[k] for k in ('product_id', 'offer_id', 'warehouse_id', 'free_stock', 'present', 'reserved')}


def _actions(g):
    rows = _request(g, ACTIONS, {}).get('result')
    if type(rows) is not list or any(type(r) is not dict for r in rows):
        _fail()
    return rows


def _members(g, aid, candidates=False):
    rows = _pages(g, CANDIDATES if candidates else MEMBERS, {'action_id': aid}, 'products', 'last_id', True)
    ids = [r.get('id') for r in rows]
    if any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids):
        _fail()
    return rows


def read(g, command, opts):
    try:
        if command == 'warehouse list':
            _options(opts, ())
            rows = _pages(g, WAREHOUSES, {}, 'warehouses')
        elif command == 'stock warehouse':
            _options(opts, ('offer',))
            rows = _pages(g, STOCKS, {'offer_id': [opts['offer']]}, 'products')
            if any(r.get('offer_id') != opts['offer'] for r in rows):
                _fail()
        elif command == 'promo list':
            _options(opts, ())
            rows = _actions(g)
        elif command in ('promo candidates', 'promo members'):
            _options(opts, ('action_id',))
            aid = _integer(opts['action_id'])
            _one(_actions(g), 'id', aid)
            rows = _members(g, aid, command == 'promo candidates')
        else:
            _fail()
        return {'complete': True, 'items': rows, 'errors': [], 'meta': {}}
    except Exception:
        raise ValueError('Trade read rejected') from None


def prepare(g, command, opts):
    if command == 'promo leave':
        raise ValueError(LEAVE_REJECTION) from None
    try:
        return _prepare(g, command, opts)
    except Exception:
        raise ValueError('Trade preparation rejected') from None


def _prepare(g, command, opts):
    if command not in OPS:
        _fail()
    required = {'product_id'}
    optional = set()
    if command == 'price set':
        required |= {'price', 'currency'}
        optional = {'old_price', 'min_price'}
    elif command == 'stock set':
        required |= {'warehouse_id', 'quantity'}
    else:
        required.add('action_id')
        required |= {'price', 'currency'}
        optional = {'stock'}
    _options(opts, required, optional)
    pid = _integer(opts['product_id'])
    aid = _integer(opts['action_id']) if 'action_id' in opts else None
    wid = _integer(opts['warehouse_id']) if 'warehouse_id' in opts else None
    desired = {}
    if 'price' in opts:
        desired = {'price': _money(opts['price']), 'currency': opts['currency']}
        if desired['currency'] not in CURRENCIES:
            _fail()
    for key in ('old_price', 'min_price'):
        if key in opts:
            desired[key] = _money(opts[key], zero=True)
    if 'old_price' in desired and Decimal(desired['old_price']) != 0 and Decimal(desired['old_price']) < Decimal(desired['price']):
        _fail()
    if 'min_price' in desired and Decimal(desired['min_price']) > Decimal(desired['price']):
        _fail()
    for key in ('quantity', 'stock'):
        if key in opts:
            desired[key] = _integer(opts[key], zero=True)
    # Validate all user syntax before reading any service data.
    product = _product(g, pid)
    if 'currency' in desired and product['currency'] != desired['currency']:
        _fail()
    before = {'product': product}
    if command == 'price set':
        before['price'] = _price(g, pid, product['offer_id'])
        if before['price']['currency'] != desired['currency']:
            _fail()
        entry = {'product_id': pid, 'price': desired['price'], 'currency_code': desired['currency']}
        entry.update({k: desired[k] for k in ('old_price', 'min_price') if k in desired})
        params = {'prices': [entry]}
        target = 'listing:offer:' + product['offer_id']
    elif command == 'stock set':
        _one(_pages(g, WAREHOUSES, {}, 'warehouses'), 'warehouse_id', wid)
        snapshot = product['stocks']
        initial = (type(snapshot) is dict and snapshot.get('has_stock') is False
                   and snapshot.get('stocks') == [] and desired['quantity'] > 0)
        before['stock'] = _stock(g, pid, product['offer_id'], wid, initial=initial)
        params = {'stocks': [{'product_id': pid, 'offer_id': product['offer_id'], 'warehouse_id': wid, 'stock': desired['quantity']}]}
        target = f'product:{pid}:warehouse:{wid}'
    else:
        before['action'] = _one(_actions(g), 'id', aid)
        candidates = command == 'promo join'
        before['member'] = _one(_members(g, aid, candidates), 'id', pid)
        # Join must not overwrite an existing membership.
        if candidates and any(_id(r.get('id'), pid) for r in _members(g, aid)):
            _fail()
        before['price'] = _price(g, pid, product['offer_id'])
        if before['price']['currency'] != product['currency']:
            _fail()
        params = {'action_id': aid}
        entry = {'product_id': pid,
                 'action_price': {'amount': desired['price'], 'currency': desired['currency']}}
        if 'stock' in desired:
            entry['stock'] = desired['stock']
        params['products'] = [entry]
        target = f'action:{aid}:product:{pid}'
    import contracts
    contracts.require(OPS[command], g.describe(OPS[command]))
    plan = {'op': OPS[command], 'params': params, 'target': target, 'before': before,
            'command': command, 'desired': desired, 'product_id': pid, 'warehouse_id': wid, 'action_id': aid}
    if command in ('promo join', 'promo update'):
        plan['warning'] = PROMO_WARNING
    return plan


def _receipt(plan, receipt):
    if type(receipt) is not dict or any(key in receipt for key in ('error', 'errors', '_raw')):
        return False
    command, pid = plan['command'], plan['product_id']
    if command in ('price set', 'stock set'):
        rows = receipt.get('result')
        if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
            return False
        row = rows[0]
        return (_id(row.get('product_id'), pid) and row.get('updated') is True and row.get('errors') == []
                and row.get('offer_id') == plan['before']['product']['offer_id']
                and (command != 'stock set' or _id(row.get('warehouse_id'), plan['warehouse_id'])))
    if command in ('promo join', 'promo update'):
        return (receipt.get('active_product_ids') == [str(pid)] and receipt.get('deactivated_product_ids') == []
                and receipt.get('rejected') == [] and receipt.get('warnings') == [])
    return False


def verify(g, plan, receipt):
    try:
        if not _receipt(plan, receipt):
            return False
        command, pid, wanted = plan['command'], plan['product_id'], plan['desired']
        product = _product(g, pid)
        if product['offer_id'] != plan['before']['product']['offer_id'] or product['currency'] != plan['before']['product']['currency']:
            return False
        if command == 'price set':
            actual = _price(g, pid, product['offer_id'])
            return actual['currency'] == wanted['currency'] and all(
                k in actual and _decimal(actual[k]) == _decimal(v) for k, v in wanted.items() if k != 'currency')
        if command == 'stock set':
            return _stock(g, pid, product['offer_id'], plan['warehouse_id'])['free_stock'] == wanted['quantity']
        rows = _members(g, plan['action_id'])
        matches = [r for r in rows if _id(r.get('id'), pid)]
        if len(matches) != 1:
            return False
        row = matches[0]
        price = row.get('action_price')
        return (type(price) is dict and price.get('currency') == wanted['currency']
                and _decimal(price.get('amount')) == _decimal(wanted['price'])
                and ('stock' not in wanted or type(row.get('stock')) is int and row['stock'] == wanted['stock']))
    except Exception:
        return False
