"""Dedicated opt-in Seller catalog reads. No transport, credentials or writes here."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from readonly_mcp import seller_read, AdapterError

COMMAND_SET = {
    'product list', 'product rating', 'product errors', 'product sellability',
    'category tree', 'category attributes', 'category values', 'category search',
    'listing status',
}
TREE = 'DescriptionCategoryAPI_GetTree'
ATTRS = 'DescriptionCategoryAPI_GetAttributes'
VALUES = 'DescriptionCategoryAPI_GetAttributeValues'
SEARCH = 'DescriptionCategoryAPI_SearchAttributeValues'
LIST = 'ProductAPI_GetProductList'
RATING = 'ProductAPI_GetProductRatingBySku'
IMPORT = 'ProductAPI_GetImportProductsInfo'
BASE = 'ProductAPI_GetProductInfoList'


class _Gap(Exception):
    pass


def _one(value, name, required=False):
    if value is None or value == '':
        if required:
            raise _Gap('required:' + name)
        return None
    if not isinstance(value, str) or not value.strip() or value != value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(name + ' must be one nonempty string')
    return value


def _int(value, name, default=None, minimum=1, maximum=2**63-1):
    if value is None or value == '':
        if default is not None:
            return default
        raise _Gap('required:' + name)
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isascii() or not str(value).isdigit():
        raise ValueError(name + ' must be an integer')
    value = int(value)
    if not minimum <= value <= maximum:
        raise ValueError(name + ' out of range')
    return value


def _records(value):
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise _Gap('invalid_response_records')
    return value


def _identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or str(value) == '':
        return None
    return str(value)


def _items(response):
    result = response.get('result', response)
    return _records(result.get('items') if isinstance(result, dict) else result)


def _safe(value):
    """Retain technical product evidence, never arbitrary response envelopes."""
    allowed = {'code', 'field', 'attribute_id', 'state', 'status', 'is_error', 'level'}
    if isinstance(value, list):
        return [_safe(x) for x in value if isinstance(x, dict)]
    if isinstance(value, dict):
        return {k: copy.deepcopy(v) for k, v in value.items() if k in allowed and isinstance(v, (str, int, bool, type(None)))}
    return None


def collect(command, options, row):
    """Return catalog fixture-shaped observations plus authoritative live metadata.

    Only explicit --live seller; adapter failures are sanitized, never echoed.
    Missing required business keys block before any Seller call.
    """
    if command not in COMMAND_SET:
        raise ValueError('unsupported catalog read command')
    if not isinstance(options, dict) or not isinstance(row, dict):
        raise ValueError('options and row must be objects')
    r = {**options, **row}
    if r.get('live') != 'seller' or any(k in options or k in row for k in ('fixture', 'source')):
        raise ValueError('explicit --live seller required; no fixture/source mixing')
    if any(r.get(k) for k in ('apply', 'simulate', 'confirm_stdin')):
        raise ValueError('read-only adapter forbids execution flags')
    now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    meta = dict(source='seller', status='ok', missing_reasons=[], observed_at=now,
                operations=[], pages=0, store=None, completeness='requested_scope_only')
    data = {}

    def gap(reason):
        if reason not in meta['missing_reasons']:
            meta['missing_reasons'].append(reason)

    def fetch(op, params):
        meta['operations'].append(op)
        try:
            response = seller_read(r['store'], op, params)
        except AdapterError:
            raise _Gap('seller_read_unavailable:' + op) from None
        if not isinstance(response, dict):
            raise _Gap('invalid_seller_response:' + op)
        meta['pages'] += 1
        return response

    try:
        meta['store'] = _one(r.get('store'), 'store', True)
        if any(r.get(k) is not None for k in ('as_of', 'from', 'to', 'from_', 'date_from', 'date_to')):
            raise _Gap('history_unavailable:current_seller_read_only')
        limit = _int(r.get('limit'), 'limit', 100, maximum=1000)
        max_pages = _int(r.get('max_pages'), 'max_pages', 1, maximum=100)
        # Core removes remotely consumed product cursors from BOTH handler inputs.
        # Other commands retain local pagination and must not consume Seller tokens.
        if command == 'product list':
            _one(r.get('cursor'), 'cursor')
        elif r.get('cursor') not in (None, '', '0', 0):
            raise _Gap('resume_cursor_requires_core_snapshot_pagination_support')
        language = _one(r.get('language'), 'language')
        if language and language not in {'DEFAULT', 'RU', 'EN', 'TR', 'ZH_HANS'}:
            raise ValueError('language must be DEFAULT/RU/EN/TR/ZH_HANS')
        if command.startswith('category '):
            _category(command.split()[1], r, data, meta, fetch, gap, now, language, limit, max_pages)
        elif command == 'product list':
            _product_list(r, data, meta, fetch, gap, now, limit, max_pages)
        elif command == 'listing status':
            _import_status(r, data, meta, fetch, gap, now)
        else:
            _diagnostic(command.split()[1], r, data, meta, fetch, gap, now)
    except _Gap as exc:
        gap(str(exc))
    # Empty successful collections are usable. An absent source key is not.
    if meta['missing_reasons']:
        meta['status'] = 'partial' if data else 'blocked'
        meta['completeness'] = 'incomplete'
    return data, meta


def _category(action, r, data, meta, fetch, gap, now, language, limit, max_pages):
    lang = {'language': language} if language else {}
    if action in ('tree', 'search'):
        if action == 'search':
            _one(r.get('text'), 'text', True)
            if r.get('attribute_id') is not None:
                raise _Gap('dictionary_search_use_category_values_with_text')
        response = fetch(TREE, lang)
        roots = _records(response.get('result'))
        nodes = []
        stack = [(n, None, 0) for n in reversed(roots)]
        while stack:
            node, parent, depth = stack.pop()
            if depth > 100 or len(nodes) >= 100000:
                gap('category_tree_safety_bound')
                break
            cid = _identifier(node.get('description_category_id'))
            typ = _identifier(node.get('type_id'))
            key = cid if cid not in (None, '0') else ('type:' + typ if typ not in (None, '0') else None)
            if key is None:
                raise _Gap('category_node_identity_missing')
            record = {'category_id': key, 'parent_id': parent,
                      'name': node.get('category_name', node.get('type_name', '')),
                      'observed_at': now}
            if typ and typ != '0':
                record['type_id'] = typ
            if language:
                record['language'] = language
            if 'disabled' in node:
                record['disabled'] = node['disabled']
            nodes.append(record)
            children = _records(node.get('children', []))
            stack.extend((child, key, depth + 1) for child in reversed(children))
        data['categories'] = nodes
        return
    cid = _int(r.get('category_id'), 'category_id')
    typ = _int(r.get('type_id'), 'type_id')
    params = dict(description_category_id=cid, type_id=typ, **lang)
    aid = _int(r.get('attribute_id'), 'attribute_id') if action == 'values' else None
    text = _one(r.get('text'), 'text')
    # Check every required option before obtaining schema.
    attributes = _records(fetch(ATTRS, params).get('result'))
    normalized = []
    for item in attributes:
        ident = _identifier(item.get('id'))
        if ident is None:
            raise _Gap('attribute_identity_missing')
        entry = {k: copy.deepcopy(v) for k, v in item.items() if k in {
            'name', 'description', 'type', 'is_collection', 'is_aspect', 'max_value_count',
            'group_id', 'group_name', 'dictionary_id', 'complex_id', 'category_dependent', 'unit'}}
        entry.update(id=ident)
        if 'is_required' in item:
            entry['required'] = item['is_required']
        if 'dictionary_id' in item:
            entry['dictionary'] = bool(item['dictionary_id'])
        normalized.append(entry)
    schema = dict(category_id=str(r['category_id']), type_id=str(r['type_id']),
                  attributes=normalized, observed_at=now)
    if language:
        schema['language'] = language
    data['category_schemas'] = [schema]
    if action != 'values':
        return
    selected = [a for a in normalized if a['id'] == str(aid)]
    if len(selected) != 1:
        gap('attribute_not_in_category')
        return
    if selected[0].get('dictionary') is False:
        gap('attribute_has_no_dictionary')
        return
    values, seen, cursor = [], set(), 0
    for page in range(max_pages):
        p = dict(params, attribute_id=aid, limit=limit)
        if text:
            p.pop('language', None)  # Search schema has no language property.
            p['value'] = text
            response = fetch(SEARCH, p)
        else:
            p['last_value_id'] = cursor
            response = fetch(VALUES, p)
        records = _records(response.get('result'))
        for item in records:
            ident = _identifier(item.get('id'))
            if ident is None:
                raise _Gap('dictionary_value_identity_missing')
            if ident in seen:
                gap('dictionary_duplicate_value')
                continue
            seen.add(ident)
            values.append({k: copy.deepcopy(v) for k, v in {**item, 'id': ident}.items()
                           if k in {'id', 'value', 'info', 'picture'}})
        selected[0]['values'] = values
        if text:
            if len(records) >= limit:
                gap('dictionary_search_limit_no_cursor')
            break
        has_next = response.get('has_next')
        if type(has_next) is not bool:
            gap('dictionary_pagination_unproven')
            break
        if not has_next:
            meta.pop('next_cursor', None)
            break
        if not records:
            gap('dictionary_empty_page_with_has_next')
            break
        next_cursor = _int(records[-1].get('id'), 'response.last_value_id', minimum=0)
        meta['next_cursor'] = str(next_cursor)
        if next_cursor <= cursor:
            gap('dictionary_cursor_not_advancing')
            break
        cursor = next_cursor
        if page + 1 == max_pages:
            gap('max_pages')


def _product_list(r, data, meta, fetch, gap, now, limit, max_pages):
    if r.get('category_id') is not None or r.get('sku') is not None:
        raise _Gap('product_list_filter_not_supported:category_id_or_sku')
    filters = {}
    for key in ('offer_id', 'product_id'):
        value = _one(r.get(key), key)
        if value is not None:
            if key == 'product_id':
                _int(value, key)
            filters[key] = [value]
    visibility = _one(r.get('visibility'), 'visibility')
    allowed_visibility = {'ALL', 'VISIBLE', 'INVISIBLE', 'EMPTY_STOCK', 'NOT_MODERATED',
        'MODERATED', 'DISABLED', 'STATE_FAILED', 'READY_TO_SUPPLY', 'VALIDATION_STATE_PENDING',
        'VALIDATION_STATE_FAIL', 'VALIDATION_STATE_SUCCESS', 'TO_SUPPLY', 'IN_SALE',
        'REMOVED_FROM_SALE', 'OVERPRICED', 'CRITICALLY_OVERPRICED', 'EMPTY_BARCODE',
        'BARCODE_EXISTS', 'QUARANTINE', 'ARCHIVED', 'OVERPRICED_WITH_STOCK', 'PARTIAL_APPROVED',
        'IMAGE_ABSENT', 'MODERATION_BLOCK'}
    if visibility:
        if visibility not in allowed_visibility:
            raise ValueError('unsupported Seller visibility enum')
        filters['visibility'] = visibility
    cursor = _one(r.get('cursor'), 'cursor') or ''
    resumed = bool(cursor)
    seen, cursors = set(), {cursor}
    if resumed:
        gap('earlier_pages_not_requested')
    data['products'] = []
    try:
        for page in range(max_pages):
            response = fetch(LIST, dict(filter=filters, last_id=cursor, limit=limit))
            result = response.get('result')
            if not isinstance(result, dict):
                raise _Gap('product_list_result_missing')
            records = _records(result.get('items'))
            for item in records:
                pid = _identifier(item.get('product_id'))
                if pid is None:
                    gap('product_list_identity_missing')
                    continue
                if pid in seen:
                    gap('product_list_duplicate_product')
                    continue
                seen.add(pid)
                product = dict(store=r['store'], product_id=pid, observed_at=now)
                for key in ('sku', 'offer_id'):
                    if item.get(key) is not None:
                        product[key] = _identifier(item[key])
                if any(product.get(key) not in values for key, values in filters.items() if key != 'visibility'):
                    gap('product_list_identifier_conflict')
                    continue
                for key in ('archived', 'is_fbo_visible', 'is_fbs_visible', 'has_fbo_stocks', 'has_fbs_stocks', 'is_discounted'):
                    if key in item:
                        product[key] = copy.deepcopy(item[key])
                # Echo requested filter only as selection provenance, not an inferred
                # actual status. catalog's exact-match local filter needs this field.
                if visibility:
                    product['visibility'] = visibility
                    product['visibility_basis'] = 'seller_request_filter'
                data['products'].append(product)
            total = result.get('total')
            if type(total) is int and total >= 0:
                meta['total'] = total
                meta['total_basis'] = 'seller_response'
            next_cursor = result.get('last_id')
            if not records:
                meta.pop('next_cursor', None)
                # Seller total covers earlier pages too; resume counts cannot
                # establish a shortfall against that global denominator.
                if not resumed and type(total) is int and len(seen) < total:
                    gap('empty_page_before_reported_total')
                break
            if (not resumed and type(total) is int and len(seen) >= total) or next_cursor == '':
                meta.pop('next_cursor', None)
                if not resumed and type(total) is int and len(seen) < total:
                    gap('product_list_ended_before_reported_total')
                break
            if not isinstance(next_cursor, str) or next_cursor in cursors:
                meta.pop('next_cursor', None)
                gap('product_list_cursor_missing_or_repeated')
                break
            meta['next_cursor'] = next_cursor
            cursors.add(next_cursor)
            cursor = next_cursor
            if page + 1 == max_pages:
                gap('max_pages')
        data['products_complete'] = not meta['missing_reasons'] and not filters
    except _Gap:
        if not data['products']:
            data.pop('products', None)
        raise


def _base(r, fetch, now):
    query = {}
    for key in ('sku', 'offer_id', 'product_id'):
        value = _one(r.get(key), key)
        if value is not None:
            if key != 'offer_id':
                _int(value, key)
            query[key] = [value]
    if not query:
        raise _Gap('required:sku_or_offer_id_or_product_id')
    matches = []
    for item in _items(fetch(BASE, query)):
        p = dict(store=r['store'], observed_at=now)
        for key in ('sku', 'offer_id', 'product_id'):
            value = _identifier(item.get(key, item.get('id') if key == 'product_id' else None))
            if value is not None:
                p[key] = value
        if p.get('product_id') and all(p.get(k) in values for k, values in query.items()):
            matches.append((p, item))
    if len(matches) != 1:
        raise _Gap('product_identity_unresolved_or_ambiguous')
    return matches[0]


def _diagnostic(action, r, data, meta, fetch, gap, now):
    if r.get('warehouse_id') is not None:
        raise _Gap('warehouse_specific_diagnosis_unavailable')
    p, raw = _base(r, fetch, now)
    if action == 'rating':
        if p.get('sku') is None:
            raise _Gap('rating_requires_resolved_sku')
        records = _records(fetch(RATING, {'skus': [p['sku']]}).get('products'))
        matches = [x for x in records if _identifier(x.get('sku')) == p['sku']]
        if len(matches) != 1:
            raise _Gap('rating_missing_or_ambiguous')
        rating = matches[0]
        # Structured rating fields only. Do not copy arbitrary envelope fields.
        p['rating'] = {k: copy.deepcopy(v) for k, v in rating.items()
                       if k in {'sku', 'rating', 'score', 'groups', 'content_rating', 'scale'}}
        if not set(p['rating']) - {'sku'}:
            raise _Gap('rating_value_unavailable')
    elif action == 'errors':
        values = raw.get('errors')
        if not isinstance(values, list):
            gap('product_errors_unavailable_in_base_response')
        else:
            p['errors'] = _safe(values)
            if values:
                gap('error_text_omitted_use_platform_for_full_details')
    else:
        # Do not derive sellability from stock, visibility or a receipt.
        gap('sellability_not_proven_by_allowlisted_base_response')
    if action in ('errors', 'sellability'):
        evidence = {k: copy.deepcopy(raw[k]) for k in
                    ('is_archived', 'is_autoarchived', 'is_fbo_visible', 'is_fbs_visible')
                    if type(raw.get(k)) is bool}
        if isinstance(raw.get('statuses'), dict):
            evidence['statuses'] = {k: copy.deepcopy(v) for k, v in raw['statuses'].items()
                                    if k in {'status', 'status_name', 'moderate_status', 'validation_status',
                                             'is_created', 'status_updated_at'}
                                    and isinstance(v, (str, bool))}
        p['status'] = evidence
        meta['diagnostic_evidence'] = evidence
    data['products'] = [p]


def _import_status(r, data, meta, fetch, gap, now):
    task = _int(r.get('task_id'), 'task_id')
    # Plan-only verification and polling cannot be substituted with import receipts.
    if r.get('plan') or r.get('expected') or r.get('baseline'):
        raise _Gap('import_receipt_is_not_content_readback')
    ids = {k: _one(r.get(k), k, True) for k in ('sku', 'offer_id', 'product_id') if r.get(k) is not None}
    result = fetch(IMPORT, {'task_id': task}).get('result')
    if not isinstance(result, dict):
        raise _Gap('import_result_missing')
    records = _records(result.get('items'))
    items = []
    state_map = {'imported': 'accepted', 'pending': 'pending', 'failed': 'failed'}
    for raw in records:
        item = {k: _identifier(raw[k]) for k in ('sku', 'offer_id', 'product_id') if raw.get(k) is not None}
        if not all(item.get(k) == value for k, value in ids.items()):
            continue
        item['state'] = state_map.get(raw.get('status'), 'unknown')
        item['platform_status'] = raw.get('status') if isinstance(raw.get('status'), str) else None
        item['errors'] = _safe(raw.get('errors', []))
        items.append(item)
    data['listing_tasks'] = [dict(store=r['store'], task_id=str(r['task_id']), items=items, observed_at=now)]
    meta['receipt_items'] = items
    gap('import_receipt_only:content_readback_unavailable')
    if not items:
        gap('task_items_not_found')
    if len(items) != 1 and not ids:
        gap('task_item_identity_required_for_domain_handle')
