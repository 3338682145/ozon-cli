"""Read-only business logic; transport and credential handling belong to Gateway."""
from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

from read_status import read_failed

import windows

MAX_IDS = 1000
BATCH = 100
MAX_PAGES = 20
MAX_ITEMS = 20000
OPS = {
    'product': 'ProductAPI_GetProductInfoList',
    'attributes': 'ProductAPI_GetProductAttributesV4',
    'stock': 'ProductAPI_GetProductInfoStocks',
    'price': 'ProductAPI_GetProductInfoPrices',
    'fbs': 'PostingFbsList', 'fbo': 'PostingFboList',
    'supply_list': 'SupplyOrderList', 'supply_get': 'SupplyOrderGet',
    'ads': 'GetCampaignDailyStats',
}
COMMON = {'limit', 'cursor', 'all'}
DATE_OPTIONS = {'days', 'complete_days', 'from', 'to', 'tz', 'as_of'}
ALLOWED = {
    'product get': {'ids', 'full', 'include'},
    'price get': {'ids'}, 'stock get': {'ids'},
    'order list': COMMON | DATE_OPTIONS | {'status', 'scheme', 'offer_id', 'sku', 'max_pages'},
    'fbo list': COMMON | {'status'}, 'ads stats': DATE_OPTIONS,
}
FBS_STATES = {
    'awaiting_registration', 'acceptance_in_progress', 'awaiting_approve',
    'awaiting_packaging', 'awaiting_deliver', 'arbitration',
    'client_arbitration', 'delivering', 'driver_pickup', 'delivered',
    'cancelled', 'not_accepted', 'sent_by_seller',
}
FBO_STATES = {'awaiting_packaging', 'awaiting_deliver', 'delivering',
              'delivered', 'cancelled', 'arbitration', 'client_arbitration'}
SUPPLY_STATES = {
    'DATA_FILLING', 'READY_TO_SUPPLY', 'ACCEPTED_AT_SUPPLY_WAREHOUSE',
    'IN_TRANSIT', 'ACCEPTANCE_AT_STORAGE_WAREHOUSE', 'REPORTS_CONFIRMATION_AWAITING',
    'REPORT_REJECTED', 'COMPLETED', 'REJECTED_AT_SUPPLY_WAREHOUSE', 'CANCELLED', 'OVERDUE',
}


def _fail():
    raise ValueError('Invalid business options')


def _now():
    return datetime.now(ZoneInfo('Europe/Moscow'))


def _date(value):
    if not isinstance(value, str) or len(value) != 10:
        _fail()
    try:
        result = datetime.strptime(value, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        _fail()
    if result.isoformat() != value:
        _fail()
    return result


def _range(opts):
    try:
        result = dict(windows.window(
            {key: value for key, value in opts.items() if key in DATE_OPTIONS}, now=_now()))
    except (ValueError, TypeError, OverflowError):
        _fail()
    # Keep the legacy business response key alongside the shared window metadata.
    result['unfinished'] = result['today_partial']
    return result


def _valid_identifier(value):
    return (isinstance(value, str) and 1 <= len(value) <= 255 and value == value.strip()
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _ids(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_IDS:
        _fail()
    seen, result = set(), []
    for item in value:
        if not isinstance(item, dict) or len(item) != 1:
            _fail()
        kind, ident = next(iter(item.items()))
        if kind not in {'sku', 'offer', 'product_id'}:
            _fail()
        if not _valid_identifier(ident):
            _fail()
        if kind != 'offer' and (not ident.isascii() or not ident.isdigit() or int(ident) <= 0):
            _fail()
        key = (kind, ident if kind == 'offer' else str(int(ident)))
        if key not in seen:
            seen.add(key)
            result.append((kind, ident))
    return result


def _validate(command, opts):
    if not isinstance(command, str) or command not in ALLOWED or not isinstance(opts, dict):
        _fail()
    if not set(opts) <= ALLOWED[command]:
        _fail()
    if 'limit' in opts and (type(opts['limit']) is not int or not 1 <= opts['limit'] <= 100):
        _fail()
    for name in ('full', 'all'):
        if name in opts and type(opts[name]) is not bool:
            _fail()
    if 'cursor' in opts and (not isinstance(opts['cursor'], str) or len(opts['cursor']) > 4096):
        _fail()
    if 'include' in opts:
        inc = opts['include']
        if not isinstance(inc, list) or len(inc) > 4 or any(not isinstance(x, str) or x not in
                {'price', 'stock', 'attributes', 'images'} for x in inc):
            _fail()
    if command in {'product get', 'price get', 'stock get'}:
        return {'ids': _ids(opts.get('ids'))}
    if command == 'order list':
        if 'max_pages' in opts and (type(opts['max_pages']) is not int or
                                   not 1 <= opts['max_pages'] <= MAX_PAGES):
            _fail()
        if 'offer_id' in opts:
            _ids([{'offer': opts['offer_id']}])
        if 'sku' in opts and _num(opts['sku']) is None:
            _fail()
        scheme = opts.get('scheme', 'fbs')
        if not isinstance(scheme, str) or scheme not in {'fbs', 'fbo'}:
            _fail()
        if 'status' in opts:
            status = opts['status']
            states = FBS_STATES if scheme == 'fbs' else FBO_STATES
            if not isinstance(status, str) or status not in states:
                _fail()
        return {'scheme': scheme, 'range': _range(opts)}
    if command == 'fbo list':
        status = opts.get('status')
        if 'status' in opts and (not isinstance(status, str) or
                (status != 'pending' and status not in SUPPLY_STATES)):
            _fail()
        return {'kind': 'supply_orders', 'status': 'DATA_FILLING' if status == 'pending' else status,
                'status_mapping': {'pending': 'DATA_FILLING'} if status == 'pending' else {}}
    r = _range(opts)
    # Daily advertising dates are interpreted by the platform in Moscow time.
    # A different requested zone cannot be represented by this endpoint.
    if r['timezone'] != 'Europe/Moscow':
        _fail()
    return {'range': r}


class _Work:
    def __init__(self, gateway, meta):
        self.gateway = gateway
        self.result = {'items': [], 'complete': True, 'errors': [], 'meta': meta}

    def pagination_error(self, message):
        from machine import report_failure
        report_failure('pagination_incomplete')
        self.error(message)

    def error(self, message):
        self.result['complete'] = False
        if message not in self.result['errors']:
            self.result['errors'].append(message)

    def call(self, op, params):
        try:
            response = self.gateway.call(op, params)
        except Exception:
            self.error('Upstream request failed')
            return None
        if not isinstance(response, dict):
            self.error('Invalid upstream response')
            return None
        if read_failed(response):
            self.error('Upstream request failed')
            return None
        body = response.get('result', response)
        if not isinstance(body, (dict, list)):
            self.error('Invalid upstream response')
            return None
        return response if isinstance(body, list) and 'result' in response else body

    def rows(self, body, names=('items',)):
        if body is None:
            return None
        if isinstance(body, dict) and isinstance(body.get('result'), list):
            body = body['result']
        rows = body if isinstance(body, list) else next((body[n] for n in names if n in body), None)
        if not isinstance(rows, list) or len(rows) > MAX_ITEMS or any(not isinstance(x, dict) for x in rows):
            self.error('Invalid upstream response')
            return None
        return rows


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    try:
        text = str(value)
    except ValueError:
        return None
    if not 1 <= len(text) <= 255:
        return None
    return str(int(text)) if text.isascii() and text.isdigit() and int(text) > 0 else None


def _product_id(row):
    return _num(row.get('id', row.get('product_id')))


def _matches(row, kind, ident):
    if kind == 'offer':
        return row.get('offer_id') == ident
    if kind == 'product_id':
        return _product_id(row) == _num(ident)
    sources = row.get('sources', [])
    values = [row.get('sku')]
    if isinstance(sources, list):
        values += [s.get('sku') for s in sources if isinstance(s, dict)]
    return _num(ident) in {_num(s) for s in values}


def _base(work, ids, need_images):
    found = {}
    for kind in ('sku', 'offer', 'product_id'):
        selected = [ident for k, ident in ids if k == kind]
        for offset in range(0, len(selected), BATCH):
            batch = selected[offset:offset + BATCH]
            field = 'offer_id' if kind == 'offer' else kind
            rows = work.rows(work.call(OPS['product'], {field: batch}))
            if rows is None:
                continue
            for ident in batch:
                matches = [row for row in rows if _matches(row, kind, ident)]
                if not matches:
                    work.error('Requested product not found')
                    continue
                if len(matches) != 1:
                    work.error('Ambiguous product match')
                    continue
                row = matches[0]
                pid = _product_id(row)
                sources, images = row.get('sources', []), row.get('images', [])
                if (pid is None or not isinstance(row.get('offer_id'), str)
                        or not isinstance(sources, list) or any(not isinstance(s, dict) for s in sources)
                        or not isinstance(images, list)):
                    work.error('Invalid product response')
                    continue
                if need_images and 'images' not in row:
                    work.error('Requested product images missing')
                sources = [dict(s) for s in sources]
                if row.get('sku') is not None and not any(s.get('sku') == row['sku'] for s in sources):
                    sources.append({'sku': row['sku']})
                if not sources or any(_num(s.get('sku')) is None for s in sources):
                    work.error('Product SKU sources missing')
                normalized = dict(row)
                if 'price' in normalized:
                    normalized['base_price'] = normalized.pop('price')
                normalized.update({'id': row.get('id', row.get('product_id')),
                                   'sources': sources, 'images': images})
                if pid in found and found[pid] != normalized:
                    work.error('Inconsistent product match')
                    continue
                found[pid] = normalized
    return found


def _details(work, kind, products):
    output = {}
    product_ids = list(products)
    cursor_key = 'last_id' if kind == 'attributes' else 'cursor'
    field = {'attributes': 'attributes', 'price': 'price', 'stock': 'stocks'}[kind]
    expected = dict if kind == 'price' else list
    for start in range(0, len(product_ids), BATCH):
        batch = product_ids[start:start + BATCH]
        cursor, seen = '', set()
        for _ in range(MAX_PAGES):
            params = {'filter': {'product_id': batch}, 'limit': BATCH, cursor_key: cursor}
            body = work.call(OPS[kind], params)
            rows = work.rows(body, ('items', 'products', 'result'))
            if rows is None:
                break
            for row in rows:
                pid = _num(row.get('product_id', row.get('id')))
                if pid not in batch or ('offer_id' in row and row['offer_id'] != products[pid]['offer_id']):
                    work.error('Unmatched product detail')
                    continue
                if pid in output:
                    work.error('Duplicate product detail')
                    continue
                if not isinstance(row.get(field), expected) or (kind == 'price' and not row[field]):
                    work.error('Requested product detail missing')
                    continue
                output[pid] = row
            if not rows or set(batch) <= output.keys():
                break
            next_cursor = body.get(cursor_key, '') if isinstance(body, dict) else ''
            if not isinstance(next_cursor, (str, int)) or isinstance(next_cursor, bool):
                work.pagination_error('Invalid pagination response')
                break
            next_cursor = str(next_cursor) if next_cursor else ''
            has_next = body.get('has_next') if isinstance(body, dict) else None
            if has_next is not None and type(has_next) is not bool:
                work.pagination_error('Invalid pagination response')
                break
            if has_next is False or (not next_cursor and has_next is not True):
                if len(rows) >= BATCH and has_next is None and not next_cursor and not set(batch) <= output.keys():
                    work.pagination_error('Product detail pagination unavailable')
                break
            if not next_cursor or next_cursor == cursor or next_cursor in seen:
                work.pagination_error('Repeated or missing pagination cursor')
                break
            seen.add(next_cursor)
            cursor = next_cursor
        else:
            work.pagination_error('Product detail page limit reached')
            work.result['meta'].setdefault('detail_continuations', []).append(
                {'include': kind, 'filter': {'product_id': batch}, cursor_key: cursor})
    if set(products) - set(output):
        work.error('Requested product detail missing')
    return output


def _products(work, command, opts, ids):
    includes = set(opts.get('include', []))
    if opts.get('full'):
        includes |= {'price', 'stock', 'attributes', 'images'}
    if command != 'product get':
        includes = {command.split()[0]}
    products = _base(work, ids, 'images' in includes)
    for kind in ('attributes', 'price', 'stock'):
        if kind in includes and products:
            for pid, row in _details(work, kind, products).items():
                products[pid][kind] = row
    work.result['items'] = list(products.values())
    work.result['meta'].update({'requested': len(ids), 'include': sorted(includes)})


def _order_lines(work, row, opts):
    if 'offer_id' not in opts and 'sku' not in opts:
        return row
    products = row.get('products')
    if not isinstance(products, list) or not products:
        work.error('Invalid order product lines')
        return None
    matched = []
    offer, sku = opts.get('offer_id'), _num(opts.get('sku'))
    for line in products:
        if not isinstance(line, dict):
            work.error('Invalid order product lines')
            continue
        line_offer, line_sku = line.get('offer_id'), _num(line.get('sku'))
        if ((offer is not None and not _valid_identifier(line_offer))
                or (sku is not None and line_sku is None)):
            work.error('Invalid order product identifier')
            continue
        if (offer is None or offer == line_offer) and (sku is None or sku == line_sku):
            matched.append(line)
    if not matched:
        return None
    return dict(row, products=matched)


def _orders(work, command, opts):
    supply = command == 'fbo list'
    limit, cursor = opts.get('limit', 100), opts.get('cursor', '')
    seen_cursors, seen_items = {cursor}, set()
    meta = work.result['meta']
    page_limit = opts.get('max_pages', MAX_PAGES)
    meta.update({'pages': 0, 'next_cursor': None, 'page_limit': page_limit})
    paginate = opts.get('all', False) or 'limit' not in opts or 'max_pages' in opts
    for _ in range(page_limit if paginate else 1):
        if supply:
            params = {'limit': limit, 'last_id': cursor, 'sort_by': 'ORDER_CREATION',
                      'filter': {'states': [meta['status']] if meta['status'] else sorted(SUPPLY_STATES)}}
            body = work.call(OPS['supply_list'], params)
        else:
            r = meta['range']
            filters = {'since': r['since'], 'to': r['until']}
            if 'status' in opts:
                filters['status'] = [opts['status']]
            body = work.call(OPS[meta['scheme']], {'limit': limit, 'cursor': cursor, 'filter': filters})
        if body is None:
            meta['next_cursor'] = cursor
            break
        if not isinstance(body, dict):
            work.pagination_error('Invalid pagination response')
            break
        meta['pages'] += 1
        if supply:
            order_ids = body.get('order_ids')
            if (not isinstance(order_ids, list) or len(order_ids) > limit or
                    any(_num(i) is None for i in order_ids)):
                work.error('Invalid supply list response')
                break
            normalized = [_num(i) for i in order_ids]
            if len(set(normalized)) != len(normalized):
                work.error('Duplicate supply order')
            rows = []
            for offset in range(0, len(normalized), 50):
                chunk = normalized[offset:offset + 50]
                detail = work.rows(work.call(OPS['supply_get'], {'order_ids': chunk}), ('orders', 'items'))
                if detail is None:
                    continue
                for ident in chunk:
                    matches = [r for r in detail if _num(r.get('order_id', r.get('id'))) == _num(ident)]
                    if len(matches) != 1:
                        work.error('Missing or ambiguous supply detail')
                    else:
                        rows.append(matches[0])
            next_cursor = body.get('last_id', '')
            has_next = bool(next_cursor)
        else:
            rows = work.rows(body, ('postings',))
            if rows is None:
                break
            if len(rows) > limit:
                work.pagination_error('Invalid pagination response')
                break
            next_cursor, has_next = body.get('cursor', ''), body.get('has_next')
            if type(has_next) is not bool:
                work.pagination_error('Missing pagination indicator')
                break
        if supply and not order_ids:
            meta['next_cursor'] = None
            break
        if not isinstance(next_cursor, (str, int)) or isinstance(next_cursor, bool):
            work.pagination_error('Invalid pagination response')
            break
        next_cursor = str(next_cursor) if next_cursor else ''
        for row in rows:
            ident = (_num(row.get('order_id', row.get('id'))) if supply else row.get('posting_number'))
            if not isinstance(ident, str) or not ident:
                work.error('Missing order identity')
                continue
            if ident in seen_items:
                work.pagination_error('Duplicate order across pages')
                continue
            seen_items.add(ident)
            selected = row if supply else _order_lines(work, row, opts)
            if selected is not None:
                work.result['items'].append(selected)
        if len(work.result['items']) >= MAX_ITEMS and has_next:
            work.pagination_error('Item limit reached')
            meta['next_cursor'] = next_cursor or None
            break
        if not has_next:
            meta['next_cursor'] = None
            break
        meta['next_cursor'] = next_cursor or None
        if not next_cursor or next_cursor in seen_cursors:
            work.pagination_error('Repeated or missing pagination cursor')
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        work.pagination_error('Page limit reached' if paginate else 'More pages available')


def _ads(work):
    r = work.result['meta']['range']
    # Gateway must bind this operation to GET /api/client/statistics/daily/json.
    body = work.call(OPS['ads'], {'dateFrom': r['from'], 'dateTo': r['to']})
    if body is None:
        return
    rows = work.rows(body, ('rows', 'statistics', 'data'))
    if rows is None:
        return
    metrics = {'views', 'impressions', 'clicks', 'moneySpent', 'spent', 'orders',
               'revenue', 'cost', 'sum', 'ctr', 'cpc', 'sales'}
    for row in rows:
        try:
            d = _date(row.get('date', row.get('day')))
        except ValueError:
            work.error('Advertising statistics unavailable')
            continue
        if not (r['from'] <= d.isoformat() <= r['to']):
            work.error('Advertising statistics outside requested range')
            continue
        valid = False
        for key in metrics & row.keys():
            value = row[key]
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                continue
            try:
                valid = isfinite(float(value))
            except (ValueError, OverflowError):
                pass
            if valid:
                break
        if not valid:
            work.error('Advertising statistics unavailable')
            continue
        work.result['items'].append(row)
    if not rows:
        work.error('Advertising statistics unavailable')
    work.result['meta']['endpoint'] = '/api/client/statistics/daily/json'


def run(g, command, opts):
    """Validate before gateway access; upstream failures become safe partial results."""
    meta = _validate(command, opts)
    ids = meta.pop('ids', None)
    work = _Work(g, meta)
    if ids is not None:
        _products(work, command, opts, ids)
    elif command in {'order list', 'fbo list'}:
        _orders(work, command, opts)
    else:
        _ads(work)
    return work.result
