"""Bounded automatic pagination for explicitly contracted read operations."""
from copy import deepcopy

from read_status import read_failed

import gateway


# operation: (request position, response collection). Gateway owns authorization
# and validates the route and contract on every call.
_SPECS = {
    'ProductAPI_GetProductAttributesV4': ('last_id', 'result'),
    'ProductAPI_GetProductInfoStocks': ('cursor', 'items'),
    'ProductAPI_GetProductInfoPrices': ('cursor', 'items'),
    'SupplyOrderList': ('last_id', 'order_ids'),
    'PostingFbsList': ('cursor', 'postings'),
    'PostingFboList': ('cursor', 'postings'),
    'ProductAPI_GetProductList': ('last_id', 'items'),
    'ListCampaigns': ('page', 'list'),
    'GetProductsV2': ('page', 'products'),
    'ProductAPI_GetProductInfoStocksByWarehouseFbsV2': ('cursor', 'products'),
    'WarehouseListV2': ('cursor', 'warehouses'),
}


def _page(response, collection):
    if read_failed(response):
        raise ValueError('Invalid page')
    fields = dict(response)
    for _ in range(4):
        nested = fields.get('result')
        if type(nested) is not dict:
            break
        fields.update(nested)
        # Prevent repeatedly descending into the same envelope.
        if 'result' not in nested:
            fields.pop('result', None)
    items = fields.get(collection)
    if type(items) is not list:
        raise ValueError('Invalid page')
    return items, fields


def _total(fields):
    value = fields.get('total_items', fields.get('total'))
    if value is None:
        return None
    if type(value) is str and value.isascii() and value.isdecimal() and len(value) <= 18:
        value = int(value)
    if type(value) is not int or value < 0:
        raise ValueError('Invalid total')
    return value


def fetch(g, op, params, max_pages=20):
    """Aggregate pages; failures retain items and sanitized continuation metadata.

    Unsupported/unapproved operations and invalid input raise ValueError before
    any call. Runtime failures return complete=False, never exception text.
    meta.next_params can be supplied unchanged to fetch to resume; consult
    meta.resumable (false for inconsistent server pagination).
    """
    if type(op) is not str or op not in _SPECS or not gateway.approved(op):
        raise ValueError('Pagination operation rejected')
    if type(params) is not dict or type(max_pages) is not int or not 1 <= max_pages <= 1000:
        raise ValueError('Pagination parameters rejected')
    position, collection = _SPECS[op]
    try:
        request = deepcopy(params)
        size_key = 'pageSize' if position == 'page' else 'limit'
        request.setdefault(size_key, 100)
        size = request[size_key]
        if type(size) is not int or not 1 <= size <= 1000:
            raise ValueError()
        if position == 'page':
            request.setdefault(position, 1)
            if type(request[position]) is not int or not 1 <= request[position] <= 2**63 - 1:
                raise ValueError()
        elif position in request and type(request[position]) is not str:
            raise ValueError()
    except Exception:
        raise ValueError('Pagination parameters rejected') from None

    result = {'complete': False, 'items': [], 'errors': [], 'meta': {
        'operation_id': op, 'pages': 0, 'next_params': deepcopy(request),
        'next_cursor': request.get(position), 'resumable': True,
    }}
    meta = result['meta']
    seen = {request.get(position, '')}
    start = request.get(position, '')

    def stop(reason, complete=False, resumable=True):
        result['complete'] = complete
        meta['stop_reason'] = reason
        meta['resumable'] = not complete and resumable
        if complete:
            meta['next_params'] = None
            meta['next_cursor'] = None
        else:
            if reason != 'call_failed':
                from machine import report_failure
                report_failure('pagination_incomplete')
            result['errors'].append({'code': reason})
        return result

    for _ in range(max_pages):
        try:
            response = g.call(op, deepcopy(request))
        except Exception:
            return stop('call_failed')
        try:
            items, fields = _page(response, collection)
            result['items'].extend(deepcopy(items))
            meta['pages'] += 1
            total = _total(fields)
            if total is not None:
                if 'total' in meta and total != meta['total']:
                    return stop('inconsistent_total', resumable=False)
                meta['total'] = total
            total = meta.get('total')
            has_next = fields.get('has_next')
            if has_next is not None and type(has_next) is not bool:
                raise ValueError()
        except Exception:
            return stop('invalid_page', resumable=False)
        # Totals refer to the entire collection, not a cursor-resumed suffix.
        consumed = len(result['items'])
        if position == 'page':
            consumed += (start - 1) * size
        total_applies = total is not None and (position == 'page' or not start)
        outstanding = total_applies and consumed < total
        if total_applies and (consumed > total or
                              (has_next is True and consumed == total) or
                              (has_next is False and outstanding)):
            return stop('inconsistent_total', resumable=False)
        if has_next is False:
            return stop('has_next_false', complete=True)
        if not items and has_next is not True:
            return stop('empty_page', complete=not outstanding, resumable=False)
        if total_applies and consumed == total:
            return stop('total_reached', complete=True)
        if position == 'page':
            if len(items) < size and has_next is not True and total is None:
                return stop('short_page', complete=True)
            following = request[position] + 1
        else:
            following = fields.get(position)
            if following is None or following == '':
                if has_next is True or (total is not None and total_applies and consumed < total):
                    return stop('missing_cursor', resumable=False)
                return stop('cursor_exhausted', complete=True)
            if type(following) is not str:
                return stop('invalid_cursor', resumable=False)
        request[position] = following
        meta['next_params'] = deepcopy(request)
        meta['next_cursor'] = following
        if following in seen:
            return stop('repeated_cursor', resumable=False)
        seen.add(following)
    return stop('max_pages')
