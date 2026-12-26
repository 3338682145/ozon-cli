"""Daily OPS Seller accrual adapter. Only allowlisted fields leave this boundary."""
from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo

from .seller_finance import _scalar, _amount
from .accrual_cursor import context, encode, decode, digest


# Exact public classifications only; never export arbitrary exception text.
_SAFE_READ_ERRORS = frozenset({
    'method_metadata_not_approved', 'invalid_seller_params', 'seller_schema_rejected',
    'credentials_missing', 'accrual_timeout', 'accrual_http_failed',
    'accrual_encoding_unsupported', 'accrual_response_invalid',
    'accrual_response_too_large', 'accrual_transport_failed',
})


def _safe_read_error(exc):
    code = str(exc)
    if code in _SAFE_READ_ERRORS or re.fullmatch(r'(?:seller|accrual)_http_[0-9]{3}', code):
        return code
    return 'seller_read_failed'


def _identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text if text.strip() else None


def collect_accruals(opts, store, limit, max_pages):
    include = opts.get('include', [])
    if not isinstance(include, list):
        include = [include]
    selected = set()
    for value in include:
        if not isinstance(value, str):
            raise ValueError('accrual include supports only types')
        for name in value.split(','):
            if name.strip() != 'types':
                raise ValueError('accrual include supports only types')
            selected.add('types')
    now = datetime.now(timezone.utc).isoformat()
    reasons, rows = [], []
    cursor = _scalar(opts, 'cursor', '')
    env = {'rows': rows, 'observed_at': now, 'complete': False,
           'pages_fetched': 0, 'cursor': cursor,
           'total_basis': 'retrieved_unique_accrual_ids_only'}
    meta = {'source': 'seller_read', 'operation_id': 'GetFinanceAccrualByDay',
            'observed_at': now, 'pages': 0, 'missing_reasons': reasons,
            'days_completed': 0, 'duplicates_removed': 0}

    def finish(complete=False):
        types_failed = False
        # Only a fully validated daily read can trigger this optional extra read.
        # No retries, fallback, or arbitrary response fields cross this boundary.
        if complete and not reasons and 'types' in selected:
            book = {'source': 'seller_read', 'operation_id': 'GetFinanceAccrualTypes',
                    'observed_at': datetime.now(timezone.utc).isoformat(),
                    'status': 'partial', 'rows': [], 'missing_reasons': []}
            meta['accrual_types'] = book
            try:
                response = seller_read(store, 'GetFinanceAccrualTypes', {})
                items = response.get('accrual_types') if isinstance(response, dict) else None
                if not isinstance(items, list) or any(
                        not isinstance(item, dict)
                        or _identifier(item.get('id')) is None
                        or not isinstance(item.get('name'), str)
                        or not isinstance(item.get('description'), str)
                        for item in items):
                    book['missing_reasons'].append('accrual_types_response_shape_invalid')
                else:
                    book['rows'] = [{key: item[key] for key in ('id', 'name', 'description')}
                                    for item in items]
                    book['status'] = 'ok'
            except Exception:
                book['missing_reasons'].append('accrual_types_read_failed')
            types_failed = book['status'] != 'ok'
            reasons.extend(book['missing_reasons'])
        reasons[:] = list(dict.fromkeys(reasons))
        env['complete'] = complete and not reasons
        env['pages_fetched'] = meta['pages']
        if complete:
            env.pop('next_cursor', None)
        if 'next_cursor' in env:
            meta['next_cursor'] = env['next_cursor']
        else:
            meta.pop('next_cursor', None)
        if reasons:
            env['error'] = ';'.join(reasons)
        meta['status'] = ('partial' if rows or types_failed or
                          'earlier_pages_not_requested' in reasons else 'blocked') if reasons else 'ok'
        meta['coverage'] = {'returned': len(rows), 'complete': env['complete'],
                            'transactions_inferred': False, 'sku_allocation_performed': False}
        return {'finance': {'accruals': env}}, meta

    if opts.get('as_of'):
        reasons.append('history_unavailable')
        return finish()
    if any(opts.get(k) is not None for k in ('sku', 'offer_id', 'product_id', 'batch')):
        reasons.append('product_or_batch_ownership_unproven')
        return finish()
    if any(opts.get(k) is not None for k in ('posting', 'type')):
        raise ValueError('accrual posting/type filters unsupported')
    start, end = _scalar(opts, 'from'), _scalar(opts, 'to')
    if not start or not end:
        reasons.append('required_date_window_missing')
        return finish()
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first > last or first.isoformat() != start or last.isoformat() != end:
            raise ValueError()
        zone = ZoneInfo(_scalar(opts, 'tz', 'Europe/Moscow'))
        a = datetime.combine(first, time.min, zone).astimezone(timezone.utc)
        b = datetime.combine(last + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
    except (ValueError, OverflowError, KeyError):
        raise ValueError('invalid business date window or timezone') from None
    meta['window'] = {'from_inclusive': a.isoformat(), 'to_exclusive': b.isoformat(),
                      'tz': str(zone), 'source_calendar': 'Europe/Moscow'}
    if str(zone) != 'Europe/Moscow':
        reasons.append('accrual_business_timezone_not_supported')
        return finish()
    env.update(period_start=a.isoformat(), period_end=b.isoformat())
    binding = context(opts, store, limit, max_pages)
    day, offset, page_digest = first, 0, None
    if cursor:
        day, cursor, offset, page_digest = decode(cursor, binding, first, last)
        reasons.append('earlier_pages_not_requested')

    def continuation(day, last_id='', offset=0, page_digest=None):
        env['next_cursor'] = encode(binding, day.isoformat(), last_id, offset, page_digest)

    try:
        from readonly_mcp import seller_read, AdapterError
    except ImportError:
        reasons.append('seller_read_dependency_unavailable')
        return finish()
    seen, conflicts = {}, set()
    while day <= last:
        tokens = {cursor} if cursor else set()
        while True:
            if meta['pages'] >= max_pages:
                reasons.append('max_pages_reached')
                return finish()
            params = {'date': day.isoformat()}
            if cursor:
                params['last_id'] = cursor
            continuation(day, cursor, offset, page_digest)
            try:
                response = seller_read(store, 'GetFinanceAccrualByDay', params)
            except AdapterError as exc:
                reasons.append(_safe_read_error(exc))
                meta['interrupted_date'] = day.isoformat()
                meta['resume_from'] = {'date': day.isoformat(), 'last_id': cursor}
                return finish()
            except Exception:
                reasons.append('seller_read_unexpected_failure')
                meta['interrupted_date'] = day.isoformat()
                meta['resume_from'] = {'date': day.isoformat(), 'last_id': cursor}
                return finish()
            meta['pages'] += 1
            items = response.get('accruals') if isinstance(response, dict) else None
            next_id = response.get('last_id') if isinstance(response, dict) else None
            if (not isinstance(items, list) or any(not isinstance(x, dict) for x in items)
                    or not isinstance(next_id, str)):
                reasons.append('response_shape_invalid')
                return finish()
            current_digest = digest({'accruals': items, 'last_id': next_id})
            if offset and (offset >= len(items) or page_digest != current_digest):
                raise ValueError('accrual cursor page drift or offset out of bounds')
            start_offset = offset
            offset, page_digest = 0, None
            for index in range(start_offset, len(items)):
                if len(rows) >= limit:
                    continuation(day, cursor, index, current_digest)
                    reasons.append('limit_reached')
                    return finish()
                item = items[index]
                identity = _identifier(item.get('accrual_id'))
                if identity is None:
                    reasons.append('accrual_id_missing')
                    continue
                event = item.get('date')
                try:
                    valid_date = isinstance(event, str) and date.fromisoformat(event).isoformat() == event
                except ValueError:
                    valid_date = False
                if not valid_date or event != day.isoformat():
                    reasons.append('accrual_date_missing_or_mismatched')
                    continue
                total = item.get('total_amount')
                if not isinstance(total, dict):
                    total = {}
                value = total.get('amount')
                amount = _amount(value, reasons)
                if isinstance(value, float):
                    amount = None  # cannot feed inexact money to the exact finance handler
                currency = total.get('currency')
                if not isinstance(currency, str) or not currency.strip():
                    currency = None
                    reasons.append('currency_missing')
                category = item.get('accrued_category')
                if not isinstance(category, str) or not category.strip():
                    category = None
                    reasons.append('accrued_category_missing')
                record = {'store': store, 'row_id': identity, 'accrual_id': identity,
                          'date': event, 'type': category, 'amount': amount,
                          'currency': currency, 'observed_at': now}
                posting = item.get('posting')
                if isinstance(posting, dict):
                    number = _identifier(posting.get('posting_number'))
                    if number is not None:
                        record['posting'] = number
                    products = posting.get('products')
                    if isinstance(products, list):
                        safe = []
                        for product in products:
                            if not isinstance(product, dict):
                                reasons.append('accrual_product_invalid')
                                continue
                            sku = _identifier(product.get('sku'))
                            quantity = product.get('quantity')
                            if sku is None or type(quantity) is not int or quantity < 0:
                                reasons.append('accrual_product_invalid')
                                continue
                            safe.append({'sku': sku, 'quantity': quantity})
                        record['products'] = safe
                # No top-level SKU or per-product money: one accrual may span many SKUs.
                if identity in conflicts:
                    continue
                if identity in seen:
                    if seen[identity] != record:
                        reasons.append('conflicting_accrual_id')
                        rows.remove(seen[identity])
                        conflicts.add(identity)
                    else:
                        meta['duplicates_removed'] += 1
                    continue
                seen[identity] = record
                rows.append(record)
            if not next_id:
                meta['days_completed'] += 1
                cursor = ''
                break
            continuation(day, next_id)
            if next_id in tokens:
                reasons.append('repeated_last_id')
                return finish()
            if not items:
                reasons.append('unexpected_empty_page')
                return finish()
            tokens.add(next_id)
            cursor = next_id
            if len(rows) >= limit:
                reasons.append('limit_reached')
                return finish()
        if day == last:
            return finish(True)
        day += timedelta(days=1)
        continuation(day)
        if len(rows) >= limit:
            reasons.append('limit_reached')
            return finish()
    return finish(True)
