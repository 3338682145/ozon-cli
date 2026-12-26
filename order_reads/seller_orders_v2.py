"""Allowlisted Seller posting reads. No transport, credentials, or raw output."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .line_identity import quantity, identify_posting, enrich_returns

COMMAND_SET = {'order list', 'order show', 'order unfulfilled', 'order export',
               'return list', 'return reconcile', 'case list', 'case show', 'case deadlines'}
OPS = {'fbo_list': 'PostingFboList',
       'fbo_get': 'PostingAPI_GetFboPosting',
       'fbs_list': 'PostingFbsList',
       'fbs_get': 'PostingAPI_GetFbsPostingV3',
       'unfulfilled': 'PostingAPI_GetFbsPostingUnfulfilledList',
       'returns': 'returnsList'}


_READ_FAILURE_REASONS = frozenset({
    'method_metadata_not_approved', 'seller_schema_rejected',
    'seller_denied_or_incomplete', 'seller_operation_not_allowlisted',
    'invalid_seller_params', 'protocol_version_unsupported',
    'seller_http_400', 'seller_http_401', 'seller_http_403', 'seller_http_404',
    'seller_http_405', 'seller_http_408', 'seller_http_409', 'seller_http_410',
    'seller_http_415', 'seller_http_422', 'seller_http_429', 'seller_http_500',
    'seller_http_502', 'seller_http_503', 'seller_http_504',
})


def _scalar(o, key, required=False):
    v = o.get(key)
    if v is not None and (not isinstance(v, str) or not v.strip() or
                          len(v) > 256 or any(ord(c) < 32 for c in v)):
        raise ValueError(key + ': expected one nonempty string')
    if required and v is None:
        raise ValueError(key + ': required')
    return v


def _number(v, name, lower=0, upper=1000000):
    if isinstance(v, bool) or not isinstance(v, (int, str)) or not str(v).isascii() or not str(v).isdigit():
        raise ValueError(name + ': expected integer')
    n = int(v)
    if not lower <= n <= upper:
        raise ValueError(name + ': outside allowed range')
    return n


def _id(v):
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        return None
    s = str(v)
    return s if s.strip() and len(s) <= 256 and not any(ord(c) < 32 for c in s) else None


def _utc(v):
    if not isinstance(v, str):
        return None
    try:
        d = datetime.fromisoformat(v.replace('Z', '+00:00'))
        return d.astimezone(timezone.utc).isoformat() if d.tzinfo else None
    except ValueError:
        return None


def _posting(p, store, scheme, gaps):
    """Positive projection; customer, address, analytics and arbitrary text omitted."""
    posting = _id(p.get('posting_number'))
    if not posting:
        gaps.append('posting_identity_missing')
        return None
    out = {'store': store, 'scheme': scheme, 'posting': posting}
    status = p.get('status')
    if isinstance(status, str) and status.replace('_', '').isascii() and status.replace('_', '').isalnum():
        out['status'] = status
    for key in ('created_at', 'in_process_at', 'shipment_date', 'delivering_date', 'delivered_at', 'cancelled_at'):
        value = _utc(p.get(key))
        if value:
            out[key] = value
    # shipment_date is a shipping deadline, never an actual shipped/delivered event.
    if out.get('shipment_date'):
        out['promised_at'] = out['shipment_date']
    else:
        gaps.append('deadline_unknown')
    products = p.get('products')
    out['items'] = []
    if not isinstance(products, list):
        gaps.append('product_lines_missing')
        return out
    for item in products:
        if not isinstance(item, dict):
            gaps.append('product_line_invalid')
            continue
        line = {}
        for key in ('sku', 'offer_id', 'product_id', 'line_id'):
            value = _id(item.get(key))
            if value is not None:
                line[key] = value
        q = item.get('quantity')
        if quantity(q) is not None:
            line['quantity'] = q
        else:
            gaps.append('item_quantities_unknown')
        out['items'].append(line)
    identify_posting(out, gaps)
    return out


def _return(p, store, gaps):
    rid = _id(p.get('id', p.get('return_id')))
    posting = _id(p.get('posting_number'))
    if not rid or not posting:
        gaps.append('return_identity_missing')
    # Preserve incomplete rows: their identity cannot safely be deduplicated.
    out = {'store': store}
    if rid is not None:
        out['return_id'] = rid
    if posting is not None:
        out['posting'] = posting
    product = p.get('product')
    if not isinstance(product, dict):
        product = {}
    for key in ('sku', 'offer_id', 'product_id', 'line_id'):
        value = _id(product.get(key))
        if value is not None:
            out[key] = value
    schema = p.get('schema')
    if schema in ('Fbo', 'Fbs', 'fbo', 'fbs'):
        out['scheme'] = schema.lower()
    kind = p.get('type')
    if (isinstance(kind, str) and 0 < len(kind) <= 64 and
            kind.replace('_', '').isascii() and kind.replace('_', '').isalnum()):
        out['type'] = kind
    q = quantity(product.get('quantity'))
    if q is not None:
        out['quantity'] = q
    else:
        gaps.append('return_quantity_unknown')
    if out.get('line_id'):
        out.update(line_identity_source='platform:line_id', line_identity_derived=False)
    # No inferred receipt, refund, category or resale state from service fees/status.
    gaps.extend(['return_category_unverified', 'reconciliation_evidence_unavailable'])
    return out


def collect(command, options, row):
    if command not in COMMAND_SET:
        raise ValueError('unsupported order read command')
    if not isinstance(options, dict) or not isinstance(row, dict):
        raise ValueError('options/row must be objects')
    o = {**options, **row}
    if any(o.get(k) for k in ('apply', 'simulate', 'confirm_stdin', 'plan', 'fixture', 'source')):
        raise ValueError('live reads cannot mix fixture/source or execution flags')
    if o.get('live') != 'seller':
        raise ValueError('explicit live=seller required')
    store = _scalar(o, 'store', True)
    now = datetime.now(timezone.utc).isoformat()
    meta = {'source': 'seller:readonly_mcp', 'status': 'blocked', 'missing_reasons': [],
            'observed_at': now, 'pages': 0, 'store': store}
    gaps = meta['missing_reasons']
    if o.get('as_of'):
        gaps.append('history_unavailable')
        return {}, meta
    if command.startswith('case '):
        # Returns API does not prove customer-case deadlines, owners or correspondence.
        gaps.append('case_read_operation_not_allowlisted')
        return {}, meta
    is_return = command.startswith('return ')
    include = o.get('include')
    if include is None:
        posting_lines = False
    else:
        values = include if isinstance(include, list) else [include]
        if (not values or any(not isinstance(v, str) for v in values)
                or any(part != 'posting-lines' for v in values for part in v.split(','))):
            raise ValueError('include: only posting-lines supported')
        posting_lines = True
        if not is_return:
            raise ValueError('include posting-lines is only for return list/reconcile')
    scheme = None if is_return else _scalar(o, 'scheme', True)
    if scheme is not None and scheme not in {'fbo', 'fbs'}:
        raise ValueError('scheme must be fbo/fbs')
    if command == 'order unfulfilled' and scheme != 'fbs':
        gaps.append('fbo_unfulfilled_operation_not_allowlisted')
        return {}, meta
    posting = _scalar(o, 'posting', command == 'order show')
    for key in ('sku', 'offer_id', 'product_id', 'return_id', 'status', 'reason'):
        _scalar(o, key)
    if o.get('reason'):
        gaps.append('reason_filter_not_verified')
        return {}, meta
    limit = _number(o.get('limit', '100'), 'limit', 1, 1000)
    max_pages = _number(o.get('max_pages', '1'), 'max_pages', 1, 100)
    cursor_list = command in {'order list', 'order export'}
    if cursor_list:
        cursor = o.get('cursor', '')
        if (not isinstance(cursor, str) or len(cursor) > 4096 or
                any(ord(c) < 32 for c in cursor)):
            raise ValueError('cursor: expected an opaque string (empty for first page)')
    else:
        cursor = _number(o.get('cursor', '0'), 'cursor',
                         upper=2**63 - 1 if is_return else 1000000)
    # Reaching the tail from a continuation does not cover earlier pages.
    starts_at_first_page = command == 'order show' or cursor in ('', 0)
    if not starts_at_first_page:
        gaps.append('earlier_pages_not_requested')
    seen_cursors = {cursor}
    filt = {}
    window = None
    if command == 'order unfulfilled' and any(o.get(k) for k in ('from', 'to', 'tz', 'date_field')):
        gaps.append('unfulfilled_date_filter_not_verified')
        return {}, meta
    if command not in {'order show', 'order unfulfilled'} and not is_return:
        if not all(o.get(k) for k in ('from', 'to', 'tz')):
            gaps.append('explicit_date_window_required')
            return {}, meta
        field = o.get('date_field', 'created_at')
        if field not in ({'created_at', 'in_process_at'} if scheme == 'fbs' else {'created_at'}):
            gaps.append('date_field_not_supported_by_verified_filter')
            return {}, meta
        try:
            zone = ZoneInfo(_scalar(o, 'tz', True))
            start = datetime.combine(date.fromisoformat(o['from']), time.min, zone)
            end = datetime.combine(date.fromisoformat(o['to']) + timedelta(days=1), time.min, zone)
        except (ValueError, TypeError, ZoneInfoNotFoundError):
            raise ValueError('invalid date window/timezone') from None
        if end <= start:
            raise ValueError('reversed date window')
        since = start.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
        until = end.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
        filt = {'since': since, 'to': until}
        window = {'date_field': field, 'start_inclusive': since, 'end_exclusive': until, 'tz': o['tz']}
    elif is_return and any(o.get(k) for k in ('from', 'to', 'tz')):
        gaps.append('return_date_filter_not_verified')
        return {}, meta
    if o.get('status') and not is_return:
        filt['status'] = [o['status']] if cursor_list else o['status']
    op = OPS['returns'] if is_return else OPS[scheme + ('_get' if command == 'order show' else '_list')]
    if command == 'order unfulfilled':
        op = OPS['unfulfilled']
    records, seen, complete = [], {}, False
    try:
        from readonly_mcp import seller_read, AdapterError
    except ImportError:
        gaps.append('seller_read_dependency_unavailable')
        return {}, meta
    for _ in range(1 if command == 'order show' else max_pages):
        if command == 'order show':
            params = {'posting_number': posting}
        elif is_return:
            params = {'limit': limit, 'last_id': cursor}
        elif cursor_list:
            params = {'cursor': cursor, 'filter': dict(filt), 'limit': limit}
        else:
            params = {'filter': dict(filt), 'limit': limit, 'offset': cursor}
        try:
            response = seller_read(store, op, params)
        except AdapterError as exc:
            gaps.append('seller_read_failed')
            if (len(exc.args) == 1 and type(exc.args[0]) is str
                    and exc.args[0] in _READ_FAILURE_REASONS):
                gaps.append(exc.args[0])
            break
        meta['pages'] += 1
        if not isinstance(response, dict):
            gaps.append('invalid_response')
            break
        payload = response.get('result', response if (is_return or cursor_list or command == 'order show') else None)
        next_cursor = None
        if command == 'order show':
            if not isinstance(payload, dict):
                gaps.append('response_shape_unverified')
                break
            identity = _id(payload.get('posting_number'))
            if identity is None:
                gaps.append('posting_identity_missing')
                break
            if identity != posting:
                gaps.append('posting_identity_mismatch')
                break
            batch = [payload]
            more = False
        elif is_return:
            batch = payload.get('returns') if isinstance(payload, dict) else None
            more = payload.get('has_next') if isinstance(payload, dict) else None
        elif cursor_list:
            batch = payload.get('postings') if isinstance(payload, dict) else None
            more = payload.get('has_next') if isinstance(payload, dict) else None
            next_cursor = payload.get('cursor') if isinstance(payload, dict) else None
            if (not isinstance(next_cursor, str) or len(next_cursor) > 4096 or
                    any(ord(c) < 32 for c in next_cursor)):
                gaps.append('response_shape_unverified')
                break
        elif isinstance(payload, list):
            batch, more = payload, len(payload) >= limit
        else:
            batch = payload.get('postings') if isinstance(payload, dict) else None
            more = payload.get('has_next', len(batch) >= limit if isinstance(batch, list) else None) if isinstance(payload, dict) else None
        if not isinstance(batch, list) or any(not isinstance(x, dict) for x in batch) or type(more) is not bool:
            gaps.append('response_shape_unverified')
            break
        progress = 0
        for raw in batch:
            item = _return(raw, store, gaps) if is_return else _posting(raw, store, scheme, gaps)
            if item is None:
                continue
            key = ((item.get('scheme', ''),) + tuple(item.get(k) for k in ('return_id', 'posting', 'sku', 'line_id'))
                   if is_return else item['posting'])
            identifiable = not is_return or all(v is not None for v in key)
            if identifiable and key in seen:
                gaps.append('duplicate_or_conflicting_identity')
                continue
            if identifiable:
                seen[key] = True
            records.append(item)
            progress += 1
        if not more:
            complete = True
            break
        if not batch or not progress:
            gaps.append('pagination_no_progress')
            break
        if cursor_list:
            if not next_cursor or next_cursor in seen_cursors:
                gaps.append('pagination_no_progress')
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        elif is_return:
            try:
                next_cursor = _number(batch[-1].get('id'), 'last_id', 1, 2**63 - 1)
            except ValueError:
                gaps.append('return_cursor_unavailable')
                break
            if next_cursor <= cursor:
                gaps.append('pagination_no_progress')
                break
            cursor = next_cursor
        else:
            cursor += len(batch)
    if not complete:
        gaps.append('pages_incomplete')
    meta.update(operation_id=op, complete=complete and starts_at_first_page,
                reached_end=complete,
                next_cursor=None if complete else str(cursor), window=window)
    # Apply only filters whose normalized identity semantics are known.
    if is_return:
        records = [r for r in records if all(o.get(k) is None or r.get(k) == o[k]
                   for k in ('posting', 'return_id', 'sku', 'offer_id', 'product_id'))]
        if o.get('status'):
            gaps.append('return_status_filter_not_verified')
        # Only filtered returns authorize optional posting lookups.
        meta['posting_line_queries'] = (enrich_returns(records, store, seller_read, AdapterError, OPS, gaps)
                                        if posting_lines and not o.get('status') else 0)
        if posting_lines and o.get('status'):
            gaps.append('posting_line_lookup_filter_unverified')
        # Identity may become complete only after optional enrichment.
        normalized, identities = [], set()
        for record in records:
            identity = tuple(record.get(k) for k in ('store', 'scheme', 'return_id', 'posting', 'sku', 'line_id'))
            if all(v is not None for v in identity):
                if identity in identities:
                    gaps.append('duplicate_or_conflicting_identity')
                    continue
                identities.add(identity)
            normalized.append(record)
        records = normalized
        matched = sum(bool(r.get('sku') and r.get('line_id')) for r in records)
        meta['line_identity_counts'] = {'matched': matched, 'unresolved': len(records) - matched}
        if matched != len(records):
            gaps.append('return_line_identity_missing')
    elif posting:
        records = [r for r in records if r['posting'] == posting]
    if not records and command == 'order show':
        gaps.append('posting_not_found')
    gaps[:] = sorted(set(gaps))
    # A successful empty page is valid evidence; missing/failed response is not.
    meta['status'] = ('partial' if gaps else 'ok') if (records or complete) else 'blocked'
    if not records and not complete:
        return {}, meta
    key = 'returns' if is_return else 'orders'
    data = {key: {'source': meta['source'], 'observed_at': now,
                  'complete': complete and starts_at_first_page and not gaps, 'records': records}}
    return data, meta
