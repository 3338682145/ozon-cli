"""Small bounded Seller return/accrual reads; no native settlement inference."""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from gateway import Gateway

COMMANDS = {
    'return list': '--live seller --store STORE [--sku SKU | --offer-id ID] [--include posting-lines] [--limit N --max-pages N]',
    'return reconcile': '--live seller --store STORE [--include posting-lines] (correlation only, not receipt/refund proof)',
    'finance accruals': '--live seller --store STORE [--days N | --complete-days N | --from DATE --to DATE] [--tz Europe/Moscow] [--include types]',
    'finance transactions': '--live seller --store STORE [--days N | --complete-days N | --from DATE --to DATE] (accrual projection, not native transactions)',
}
_FLAGS = {'json', 'all'}
_COMMON = {'live', 'store', 'limit', 'max_pages', 'cursor', 'include', 'json', 'all',
           'from', 'to', 'days', 'complete_days', 'tz', 'as_of'}
_RETURN = {'posting', 'return_id', 'sku', 'offer_id', 'product_id', 'status', 'reason', 'scheme'}
_FINANCE = {'currency', 'sku', 'offer_id', 'product_id', 'batch', 'posting', 'type',
            'scheme', 'campaign_id', 'action_id', 'warehouse_id', 'status', 'reason', 'date_field'}


def _parse(command, argv):
    if command not in COMMANDS or len(argv) > 100:
        raise ValueError()
    allowed = _COMMON | (_RETURN if command.startswith('return ') else _FINANCE)
    opts = {}
    i = 0
    while i < len(argv):
        flag, sep, value = argv[i].partition('=')
        if not re.fullmatch(r'--[a-z]+(?:-[a-z]+)*', flag):
            raise ValueError()
        key = flag[2:].replace('-', '_')
        if key not in allowed or key in opts:
            raise ValueError()
        if key in _FLAGS:
            if sep:
                raise ValueError()
            value = True
        else:
            if not sep:
                i += 1
                if i >= len(argv):
                    raise ValueError()
                value = argv[i]
            if not value or value.startswith('--') or len(value) > 4096 or any(ord(c) < 32 for c in value):
                raise ValueError()
        opts[key] = value
        i += 1
    if opts.get('live') != 'seller':
        raise ValueError()
    for key, default, upper in (('limit', 100, 1000), ('max_pages', 1, 100)):
        text = str(opts.get(key, default))
        if not re.fullmatch(r'[1-9][0-9]{0,3}', text) or int(text) > upper:
            raise ValueError()
        opts[key] = int(text)
    if opts.get('all') and 'max_pages' not in {x[2:].split('=')[0].replace('-', '_') for x in argv if x.startswith('--')}:
        opts['max_pages'] = 20
    include = opts.get('include')
    if include is not None and include != ('posting-lines' if command.startswith('return ') else 'types'):
        raise ValueError()
    if opts.get('scheme') is not None and opts['scheme'] not in ('fbo', 'fbs'):
        raise ValueError()
    return opts


def _id(value):
    if type(value) not in (str, int):
        return None
    text = str(value)
    return text if text.strip() and len(text) <= 256 and not any(ord(c) < 32 for c in text) else None


def _qty(value):
    return value if type(value) is int and 0 < value <= 1000000 else None


def _payload(response):
    if type(response) is not dict:
        raise RuntimeError()
    result = response.get('result', response)
    if type(result) is not dict:
        raise RuntimeError()
    return result


def _error(out, reason):
    if reason not in out['errors']:
        out['errors'].append(reason)
    out['complete'] = False


def _return(raw, store, out):
    product = raw.get('product')
    product = product if type(product) is dict else {}
    row = {'store': store}
    for dest, value in [('return_id', raw.get('id', raw.get('return_id'))),
                        ('posting', raw.get('posting_number'))] + [(key, product.get(key)) for key in ('sku', 'offer_id', 'product_id', 'line_id')]:
        if _id(value) is not None:
            row[dest] = _id(value)
    if not row.get('return_id') or not row.get('posting'):
        _error(out, 'return_identity_missing')
    scheme = raw.get('schema')
    if scheme in ('Fbo', 'Fbs', 'fbo', 'fbs'):
        row['scheme'] = scheme.lower()
    kind = raw.get('type')
    if type(kind) is str and re.fullmatch(r'[A-Za-z0-9_]{1,64}', kind):
        row['type'] = kind
    q = _qty(product.get('quantity'))
    if q is not None:
        row['quantity'] = q
    else:
        _error(out, 'return_quantity_unknown')
    if row.get('line_id'):
        row.update(line_identity_source='platform:line_id', line_identity_derived=False)
    return row


def _enrich(g, rows, store, out):
    cache = {}
    for row in rows:
        if row.get('line_id'):
            continue
        scheme, posting = row.get('scheme'), row.get('posting')
        if scheme not in ('fbo', 'fbs') or not posting:
            _error(out, 'posting_line_lookup_identity_missing')
            continue
        key = (scheme, posting)
        if key not in cache:
            if len(cache) >= 20:
                _error(out, 'posting_line_lookup_limit')
                continue
            cache[key] = None
            try:
                op = 'PostingAPI_GetFboPosting' if scheme == 'fbo' else 'PostingAPI_GetFbsPostingV3'
                data = _payload(g.call(op, {'posting_number': posting}))
                products = data.get('products')
                if data.get('posting_number') != posting or type(products) is not list or any(type(p) is not dict for p in products):
                    raise RuntimeError()
                cache[key] = products
            except Exception:
                _error(out, 'posting_line_lookup_failed')
        lines = cache[key]
        if lines is None:
            continue
        matches = [p for p in lines if row.get('sku') and _id(p.get('sku')) == row['sku']]
        if len(matches) != 1:
            _error(out, 'posting_line_ambiguous_or_missing')
            continue
        line = matches[0]
        rq, pq = _qty(row.get('quantity')), _qty(line.get('quantity'))
        if (not row.get('offer_id') or row['offer_id'] != _id(line.get('offer_id')) or
                rq is None or pq is None or rq > pq or
                (row.get('product_id') and _id(line.get('product_id')) and row['product_id'] != _id(line['product_id']))):
            _error(out, 'posting_line_evidence_conflict_or_missing')
            continue
        platform = _id(line.get('line_id'))
        row.update(line_id=platform or 'local:posting-sku:' + json.dumps([store, scheme, posting, row['sku']], ensure_ascii=True, separators=(',', ':')),
                   line_identity_source='platform:line_id' if platform else 'local:posting+sku',
                   line_identity_derived=not bool(platform))
    out['meta']['posting_line_queries'] = len(cache)


def _returns(g, command, o, out):
    meta = out['meta']
    meta.update(operation_id='returnsList', reconciliation_proven=False,
                evidence_gaps=['return_category_unverified', 'receipt_refund_resale_evidence_unavailable'])
    if any(k in o for k in ('from', 'to', 'days', 'complete_days', 'tz')):
        _error(out, 'return_date_filter_not_verified')
        return
    if any(k in o for k in ('status', 'reason')):
        _error(out, 'return_status_or_reason_filter_not_verified')
        return
    if 'product_id' in o:
        # returnsList exposes sku/offer_id, not a verifiable product_id.
        _error(out, 'return_product_id_filter_not_verified')
        return
    cursor = o.get('cursor', '0')
    if not re.fullmatch(r'[0-9]{1,19}', cursor) or int(cursor) > 2**63 - 1:
        raise ValueError()
    cursor = int(cursor)
    if cursor:
        _error(out, 'earlier_pages_not_requested')
    seen = set()
    reached = False
    for _ in range(o['max_pages']):
        meta['next_params'] = {'limit': o['limit'], 'last_id': cursor}
        try:
            data = _payload(g.call('returnsList', meta['next_params'].copy()))
            meta['pages'] += 1
            batch, more = data.get('returns'), data.get('has_next')
            if type(batch) is not list or any(type(x) is not dict for x in batch) or type(more) is not bool or len(batch) > o['limit']:
                raise RuntimeError()
        except Exception:
            _error(out, 'returns_read_failed_or_invalid_response')
            break
        for raw in batch:
            row = _return(raw, out['store'], out)
            # The installed returnsList contract has no line_id. Use source
            # return/product identity before optional posting-line enrichment.
            identity = tuple(row.get(k) for k in ('return_id', 'posting', 'sku', 'offer_id'))
            if all(x is not None for x in identity):
                if identity in seen:
                    _error(out, 'duplicate_or_conflicting_identity')
                    continue
                seen.add(identity)
            else:
                _error(out, 'return_product_identity_missing')
            if all(k not in o or row.get(k) == o[k] for k in ('posting', 'return_id', 'sku', 'offer_id', 'product_id', 'scheme')):
                out['items'].append(row)
        if not more:
            reached = True
            meta.pop('next_params', None)
            break
        next_id = batch[-1].get('id') if batch else None
        if type(next_id) not in (int, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', str(next_id)) or not cursor < int(next_id) <= 2**63 - 1:
            _error(out, 'pagination_no_progress')
            break
        cursor = int(next_id)
        meta['next_params'] = {'limit': o['limit'], 'last_id': cursor}
    meta['reached_end'] = reached
    if not reached:
        _error(out, 'pages_incomplete')
    if o.get('include'):
        _enrich(g, out['items'], out['store'], out)
    matched = sum(bool(r.get('sku') and r.get('line_id')) for r in out['items'])
    meta['line_identity_counts'] = {'matched': matched, 'unresolved': len(out['items']) - matched}
    if command == 'return reconcile':
        _error(out, 'reconciliation_evidence_unavailable')


def _accrual(raw, day, out):
    identity = _id(raw.get('accrual_id'))
    if identity is None or raw.get('date') != day:
        _error(out, 'accrual_identity_or_date_invalid')
        return None
    total = raw.get('total_amount')
    total = total if type(total) is dict else {}
    value = total.get('amount')
    amount = None
    if type(value) in (str, int) and len(str(value)) <= 100:
        try:
            number = Decimal(str(value))
            if number.is_finite() and abs(number.adjusted()) <= 30:
                amount = format(number, 'f')
        except InvalidOperation:
            pass
    currency = total.get('currency')
    if type(currency) is not str or not re.fullmatch(r'[A-Z]{3}', currency):
        currency = None
        _error(out, 'currency_missing_or_invalid')
    if amount is None:
        _error(out, 'amount_missing_or_inexact')
    category = _id(raw.get('accrued_category'))
    if category is None:
        _error(out, 'accrued_category_missing')
    row = {'store': out['store'], 'row_id': identity, 'accrual_id': identity,
           'date': day, 'type': category, 'amount': amount, 'currency': currency}
    posting = raw.get('posting')
    if type(posting) is dict:
        if _id(posting.get('posting_number')):
            row['posting'] = _id(posting['posting_number'])
        products = posting.get('products')
        if type(products) is list:
            row['products'] = []
            for product in products:
                if type(product) is not dict or _id(product.get('sku')) is None:
                    _error(out, 'accrual_product_identity_missing')
                    continue
                item = {'sku': _id(product['sku'])}
                quantity = product.get('quantity')
                if type(quantity) is int and 0 <= quantity <= 1000000:
                    item['quantity'] = quantity
                else:
                    # GetFinanceAccrualByDay products contain sku, commission,
                    # delivery, but no quantity. Do not discard SKU evidence.
                    _error(out, 'accrual_product_quantity_unknown')
                row['products'].append(item)
        elif products is not None:
            _error(out, 'accrual_products_invalid')
    return row


def _finance(g, command, o, out):
    meta = out['meta']
    meta.update(operation_id='GetFinanceAccrualByDay', source_calendar='Europe/Moscow',
                transactions_inferred=False, settlement_inferred=False, sku_allocation_performed=False,
                native_transaction_equivalence=False, days_completed=0,
                date_basis='source_business_calendar_date_not_event_timestamp')
    if command == 'finance transactions':
        meta.update(source_basis='seller_accrual_projection', projection_notice='Daily accrual rows, not a native transaction or settlement ledger; accrual_id is not transaction_id.')
    if any(k in o for k in _FINANCE - {'currency'}):
        _error(out, 'requested_filter_ownership_or_semantics_unproven')
        return
    from windows import window
    w = window({k: o[k] for k in ('days', 'complete_days', 'from', 'to', 'tz', 'as_of') if k in o})
    meta['window'] = w
    if w['timezone'] != 'Europe/Moscow':
        _error(out, 'accrual_business_timezone_not_supported')
        return
    day, last = date.fromisoformat(w['from']), date.fromisoformat(w['to'])
    if (last - day).days > 365:
        raise ValueError()
    cursor = o.get('cursor', '')
    if cursor:
        _error(out, 'earlier_pages_not_requested')
    seen, conflicts = {}, set()
    while day <= last:
        tokens = {cursor}
        while True:
            params = {'date': day.isoformat(), 'last_id': cursor}
            meta['next_params'] = params
            if meta['pages'] >= o['max_pages']:
                _error(out, 'max_pages_reached')
                return
            try:
                data = _payload(g.call('GetFinanceAccrualByDay', params.copy()))
                meta['pages'] += 1
                batch, next_id = data.get('accruals'), data.get('last_id')
                if type(batch) is not list or len(batch) > 1000 or any(type(x) is not dict for x in batch) or type(next_id) is not str or len(next_id) > 4096:
                    raise RuntimeError()
            except Exception:
                _error(out, 'accrual_read_failed_or_invalid_response')
                return
            for raw in batch:
                row = _accrual(raw, day.isoformat(), out)
                if row is None:
                    continue
                identity = row['accrual_id']
                if identity in conflicts:
                    continue
                if identity in seen:
                    if row != seen[identity]:
                        _error(out, 'conflicting_accrual_id')
                        out['items'].remove(seen[identity])
                        conflicts.add(identity)
                    continue
                if len(seen) >= o['limit']:
                    meta.update(resumable=False, limit_basis='unique_source_accruals', interrupted_date=day.isoformat())
                    meta.pop('next_params', None)
                    _error(out, 'limit_reached_mid_page_no_exact_resume')
                    return
                seen[identity] = row
                out['items'].append(row)
            if not next_id:
                meta['days_completed'] += 1
                cursor = ''
                break
            if not batch or next_id in tokens:
                _error(out, 'pagination_no_progress')
                return
            tokens.add(next_id)
            cursor = next_id
        day += timedelta(days=1)
    meta.pop('next_params', None)
    meta['reached_end'] = True
    if o.get('include') == 'types' and out['complete']:
        try:
            data = _payload(g.call('GetFinanceAccrualTypes', {}))
            types = data.get('accrual_types')
            if type(types) is not list or len(types) > 1000 or any(type(x) is not dict or _id(x.get('id')) is None or type(x.get('name')) is not str or type(x.get('description')) is not str for x in types):
                raise RuntimeError()
            meta['accrual_types'] = [{k: x[k] for k in ('id', 'name', 'description')} for x in types]
        except Exception:
            _error(out, 'accrual_types_read_failed_or_invalid_response')


def run(command, argv, stdin, stdout, stderr, environ=None):
    """Exit 2 usage, 1 incomplete/runtime, 0 complete bounded source read."""
    environ = os.environ if environ is None else environ
    try:
        o = _parse(command, argv)
        store = o.get('store')
        if not store or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', store) or environ.get('OZON_CLI_STORE') != store:
            raise ValueError()
    except (ValueError, TypeError):
        stderr.write('Invalid records options; require --live seller and explicit bound --store.\n')
        return 2
    out = {'command': command, 'store': store, 'items': [], 'complete': True, 'errors': [],
           'meta': {'source': 'seller:readonly_mcp', 'pages': 0,
                    'observed_at': datetime.now(timezone.utc).isoformat()}}
    try:
        if o.get('as_of'):
            _error(out, 'history_unavailable')
        else:
            with Gateway(store) as g:
                if command.startswith('return '):
                    _returns(g, command, o, out)
                else:
                    _finance(g, command, o, out)
        if command.startswith('finance '):
            if o.get('currency') is not None:
                out['meta']['source_returned'] = len(out['items'])
                out['items'] = [r for r in out['items'] if r['currency'] == o['currency']]
            if command == 'finance transactions':
                for row in out['items']:
                    row.update(category=row['type'], source_basis='seller_accrual_projection', source_operation_id='GetFinanceAccrualByDay')
    except ValueError:
        stderr.write('Invalid records date, cursor or filter options.\n')
        return 2
    except Exception:
        _error(out, 'records_read_failed')
    out['meta']['empty'] = not bool(out['items'])
    out['meta']['status'] = ('empty' if not out['items'] else 'ok') if out['complete'] else 'incomplete'
    stdout.write(json.dumps(out, ensure_ascii=False, allow_nan=False) + '\n')
    if not out['complete']:
        stderr.write('Records incomplete; inspect errors and source coverage.\n')
    return 0 if out['complete'] else 1
