"""Dedicated trade reads. No credentials, transport, writes or synthetic fallback."""
from copy import deepcopy
from datetime import datetime, timezone

from readonly_mcp import AdapterError, seller_read

COMMAND_SET = {
    'price show', 'stock show', 'warehouse list', 'promo list',
    'promo candidates', 'promo members', 'supply list', 'supply show',
    'supply items', 'supply acceptance',
}
BASE = 'ProductAPI_GetProductInfoList'
PRICES = 'ProductAPI_GetProductInfoPrices'
STOCKS = 'ProductAPI_GetProductInfoStocks'


class _Unavailable(Exception):
    pass


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise ValueError(name + ' must be one nonempty string')
    return value


def _integer(value, name, maximum=2**63-1):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).isascii() or not str(value).isdigit():
        raise ValueError(name + ' must be a positive integer')
    number = int(value)
    if not 1 <= number <= maximum:
        raise ValueError(name + ' out of range')
    return number


def _body(response):
    if not isinstance(response, dict):
        raise _Unavailable('invalid_response')
    if response.get('error') or response.get('errors'):
        raise _Unavailable('seller_response_error')
    return response.get('result', response)


def _records(body, key):
    records = body.get(key) if isinstance(body, dict) else None
    if not isinstance(records, list) or any(not isinstance(x, dict) for x in records):
        raise _Unavailable('response_records_missing')
    return records


def _project(item, fields):
    # Deliberately no raw response: unknown fields may contain credentials/PII.
    return {key: deepcopy(item[key]) for key in fields if key in item}


def collect(command, options, row):
    """Return trade.handle-compatible data and sanitized source metadata."""
    if command not in COMMAND_SET:
        raise ValueError('unsupported trade read command')
    args = {**options, **row}
    if args.get('live') != 'seller' or any(k in options or k in row for k in ('source', 'fixture')):
        raise ValueError('explicit --live seller required; no source/fixture mixing')
    if any(args.get(k) for k in ('apply', 'simulate', 'confirm_stdin', 'plan')):
        raise ValueError('read adapter forbids execution flags')
    if any(args.get(k) for k in ('from', 'to', 'as_of')):
        raise ValueError('current Seller reads cannot satisfy historical windows')
    store = _text(args.get('store'), 'store')
    limit = _integer(args.get('limit', '100'), 'limit', 100)
    max_pages = _integer(args.get('max_pages', '1'), 'max_pages', 100)
    cursor = args.get('cursor', '')
    if not isinstance(cursor, str):
        raise ValueError('cursor must be an opaque string')
    if cursor:
        _text(cursor, 'cursor')
    for key in ('sku', 'offer_id', 'product_id', 'warehouse_id', 'action_id', 'supply_id', 'bundle_id'):
        if key in args:
            _text(args[key], key)
    if args.get('scheme') not in (None, 'fbo', 'fbs'):
        raise ValueError('scheme must be fbo/fbs')
    now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    data = {'completeness': {store: {}}}
    meta = {'source': 'seller', 'status': 'blocked', 'missing_reasons': [],
            'observed_at': now, 'pages': 0, 'operations': [], 'coverage': {},
            'next_cursor': None}

    def missing(reason):
        if reason not in meta['missing_reasons']:
            meta['missing_reasons'].append(reason)

    def fetch(operation, params):
        meta['operations'].append(operation)
        try:
            response = seller_read(store, operation, params)
        except AdapterError:
            # Never echo transport error text; it may contain sensitive context.
            raise _Unavailable('seller_read_unavailable_or_denied') from None
        meta['pages'] += 1
        return _body(response)

    def save(key, records, complete):
        data[key] = records
        data['completeness'][store][key] = bool(complete)
        meta['coverage'][key] = {'retrieved': len(records), 'complete': bool(complete)}

    def stamp(item):
        return {**item, 'store': store, 'observed_at': now}

    def pages(operation, params, key, cursor_key, has_next=False):
        output = []
        token = cursor
        seen = {token}
        complete = False
        for _ in range(max_pages):
            request = {**params, 'limit': limit}
            if token:
                request[cursor_key] = token
            try:
                body = fetch(operation, request)
                batch = _records(body, key)
            except _Unavailable as exc:
                missing(str(exc))
                break
            output.extend(batch)
            next_token = body.get(cursor_key, '')
            if not isinstance(next_token, str):
                missing('invalid_next_cursor')
                break
            if has_next:
                more = body.get('has_next')
                if type(more) is not bool:
                    missing('pagination_has_next_missing')
                    break
            else:
                total = body.get('total')
                more = bool(next_token)
                if total is not None:
                    if type(total) is not int or total < 0:
                        missing('invalid_total')
                        break
                    meta['reported_total'] = total
                    if not more and len(output) < total:
                        missing('pagination_total_mismatch')
                        break
            if not more:
                complete = True
                meta['next_cursor'] = None
                break
            meta['next_cursor'] = next_token or None
            if not batch or not next_token or next_token in seen:
                missing('pagination_empty_or_repeated_cursor')
                break
            seen.add(next_token)
            token = next_token
        else:
            missing('max_pages_reached')
        if cursor:
            complete = False
            missing('resumed_page_not_full_dataset')
        return output, complete

    try:
        if command in ('price show', 'stock show'):
            query = {}
            for key in ('sku', 'offer_id', 'product_id'):
                if key in args:
                    value = _text(args[key], key)
                    if key != 'offer_id':
                        _integer(value, key)
                    query[key] = [value]
            if not query:
                raise ValueError('at least one product identifier required')
            base = _records(fetch(BASE, query), 'items')
            products = []
            for item in base:
                p = {'product_id': str(item.get('product_id', item.get('id', ''))),
                     'sku': str(item.get('sku', '')), 'offer_id': item.get('offer_id')}
                if all(p.get(k) in values for k, values in query.items()) and p['product_id']:
                    products.append(p)
            if len(products) != 1:
                raise _Unavailable('product_missing_ambiguous_or_identifier_conflict')
            product = stamp(products[0])
            save('products', [product], True)
            key = 'prices' if command == 'price show' else 'stocks'
            operation = PRICES if key == 'prices' else STOCKS
            items = _records(fetch(operation, {'filter': {'product_id': [product['product_id']]}, 'limit': 100}), 'items')
            matches = [x for x in items if str(x.get('product_id', x.get('id', ''))) == product['product_id']]
            if len(matches) != 1:
                raise _Unavailable('requested_product_data_missing_or_ambiguous')
            item = matches[0]
            records = []
            if key == 'prices':
                price = item.get('price')
                if not isinstance(price, dict):
                    raise _Unavailable('seller_price_object_missing')
                record = {**product, 'source': 'seller', **_project(price, ('price', 'old_price', 'min_price', 'currency_code'))}
                if 'currency_code' in record:
                    record['currency'] = record.pop('currency_code')
                records.append(record)
                missing('front_green_promo_prices_not_provided')
            else:
                if args.get('scheme') not in (None, 'fbo', 'fbs'):
                    raise ValueError('scheme must be fbo/fbs')
                stocks = _records(item, 'stocks')
                for stock in stocks:
                    # Seller present/reserved are not equated to sellable/quantity.
                    record = {**product, **_project(stock, ('type', 'present', 'reserved', 'warehouse_id'))}
                    if 'warehouse_id' in record:
                        record['warehouse_id'] = str(record['warehouse_id'])
                    scheme = {'fbo': 'fbo', 'fbs': 'fbs'}.get(stock.get('type'))
                    if scheme:
                        record['scheme'] = scheme
                    if args.get('scheme') and record.get('scheme') != args['scheme']:
                        continue
                    if args.get('warehouse_id') and record.get('warehouse_id') != args['warehouse_id']:
                        continue
                    records.append(record)
                missing('warehouse_sellable_in_transit_unsellable_not_proven')
            if len(items) >= 100:
                missing('product_read_pagination_not_proven')
            save(key, records, False)
            if not records:
                raise _Unavailable('requested_data_unavailable')
        elif command == 'promo list':
            body = fetch('Promos', {})
            records = body if isinstance(body, list) else _records(body, 'actions')
            if any(not isinstance(x, dict) for x in records):
                raise _Unavailable('invalid_action_record')
            out = []
            for item in records:
                action = item.get('id', item.get('action_id'))
                if action is None:
                    missing('action_identifier_missing')
                    continue
                record = stamp(_project(item, ('title', 'description', 'date_start', 'date_end', 'potential_products_count', 'participating_products_count', 'is_participating', 'action_type', 'banned_products_count')))
                record['action_id'] = str(action)
                if not args.get('action_id') or record['action_id'] == args['action_id']:
                    out.append(record)
            save('promotions', out, not meta['missing_reasons'])
        elif command in ('promo candidates', 'promo members'):
            if not args.get('action_id'):
                raise _Unavailable('action_id_required')
            if args.get('sku') or args.get('offer_id'):
                raise _Unavailable('promo_sku_offer_mapping_unavailable_use_product_id')
            action = _text(args['action_id'], 'action_id')
            op = 'ActionsCandidates' if command.endswith('candidates') else 'ActionsProducts'
            raw, complete = pages(op, {'action_id': _integer(action, 'action_id')}, 'products', 'last_id')
            out = []
            for item in raw:
                pid = item.get('product_id', item.get('id'))
                if pid is None:
                    missing('promo_product_identifier_missing')
                    complete = False
                    continue
                record = stamp(_project(item, ('price', 'action_price', 'max_action_price', 'add_mode', 'stock', 'min_stock')))
                record.update(action_id=action, product_id=str(pid))
                if 'product_id' in args and record['product_id'] != args['product_id']:
                    continue
                out.append(record)
            save('promo_candidates' if op == 'ActionsCandidates' else 'promo_members', out, complete)
        elif command == 'warehouse list':
            raw, complete = pages('WarehouseListV2', {}, 'warehouses', 'cursor', True)
            out = []
            for item in raw:
                wid = item.get('warehouse_id', item.get('id'))
                if wid is None:
                    complete = False
                    missing('warehouse_identifier_missing')
                    continue
                record = stamp(_project(item, ('name', 'is_rfbs', 'is_kgt', 'has_entrusted_acceptance', 'is_karantin', 'status')))
                record['warehouse_id'] = str(wid)
                out.append(record)
            save('warehouses', out, complete)
        elif command == 'supply list':
            # Never invent required enums/filter schema absent from the supplied index.
            if not isinstance(args.get('filter'), dict) or not args.get('sort_by'):
                raise _Unavailable('explicit_supply_filter_and_sort_by_required')
            sort_by = _text(args['sort_by'], 'sort_by')
            params = {'filter': deepcopy(args['filter']), 'sort_by': sort_by}
            if 'sort_dir' in args:
                params['sort_dir'] = _text(args['sort_dir'], 'sort_dir')
            # List is IDs only; bounded detail retrieval is separate supply show.
            output, complete = _supply_ids(fetch, params, limit, max_pages, cursor, meta, missing)
            save('supplies', [stamp({'supply_id': str(x)}) for x in output], complete)
            missing('supply_list_ids_only_status_and_details_unavailable')
        else:
            if not args.get('supply_id'):
                raise _Unavailable('supply_id_required_bundle_only_not_supported')
            ident = _text(args['supply_id'], 'supply_id')
            order_id = _integer(ident, 'supply_id')
            orders = _records(fetch('SupplyOrderGet', {'order_ids': [order_id]}), 'orders')
            matches = [x for x in orders if str(x.get('order_id', x.get('id', ''))) == ident]
            if len(matches) != 1:
                raise _Unavailable('supply_missing_ambiguous_or_identifier_conflict')
            record = stamp(_project(matches[0], ('state', 'created_date', 'order_number')))
            record['supply_id'] = ident
            if 'state' in record:
                record['status'] = record.pop('state')
            save('supplies', [record], True)
            if command in ('supply items', 'supply acceptance'):
                missing('supply_section_not_available_in_allowlisted_get')
            if args.get('bundle_id'):
                missing('bundle_membership_not_verified')
    except _Unavailable as exc:
        missing(str(exc))
    business_keys = [k for k in data if k != 'completeness']
    usable = any(data.get(k) for k in business_keys if k != 'products')
    # A successful empty complete list is valid evidence, unlike absent data.
    empty_complete = any(data['completeness'][store].get(k) for k in business_keys if k != 'products')
    meta['status'] = ('partial' if meta['missing_reasons'] else 'ok') if usable or empty_complete else 'blocked'
    return data, meta


def _supply_ids(fetch, params, limit, max_pages, cursor, meta, missing):
    output, seen = [], {cursor}
    token, complete = cursor, False
    for _ in range(max_pages):
        request = {**params, 'limit': limit}
        if token:
            request['last_id'] = token
        try:
            body = fetch('SupplyOrderList', request)
            ids = body.get('order_ids') if isinstance(body, dict) else None
            if not isinstance(ids, list) or any(type(x) not in (str, int) or not str(x).isascii() or not str(x).isdigit() for x in ids):
                raise _Unavailable('supply_order_ids_missing_or_invalid')
        except _Unavailable as exc:
            missing(str(exc))
            break
        output.extend(x for x in ids if str(x) not in {str(y) for y in output})
        next_token = body.get('last_id', '')
        if not isinstance(next_token, str):
            missing('invalid_next_cursor')
            break
        if not next_token:
            complete = True
            meta['next_cursor'] = None
            break
        meta['next_cursor'] = next_token
        if not ids or next_token in seen:
            missing('pagination_empty_or_repeated_cursor')
            break
        seen.add(next_token)
        token = next_token
    else:
        missing('max_pages_reached')
    if cursor:
        complete = False
        missing('resumed_page_not_full_dataset')
    return output, complete
