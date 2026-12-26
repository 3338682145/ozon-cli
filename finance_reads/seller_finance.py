"""Bounded Seller finance reads. No credentials, direct transport or raw response export."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo

COMMAND_SET = {'finance transactions', 'finance cashflow', 'finance accruals', 'finance export'}
OPS = {'finance transactions': 'GetFinanceAccrualByDay',
       'finance export': 'GetFinanceAccrualByDay',
       'finance cashflow': 'FinanceAPI_FinanceCashFlowStatementList',
       'finance accruals': 'GetFinanceAccrualByDay'}


def _scalar(opts, key, default=None):
    value = opts.get(key, default)
    if isinstance(value, list):
        if len(value) != 1:
            raise ValueError(key + ' requires one value')
        value = value[0]
    if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int))):
        raise ValueError('invalid ' + key)
    return str(value) if value is not None else None


def _positive(opts, key, default, maximum):
    value = _scalar(opts, key, str(default))
    if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= maximum:
        raise ValueError('invalid ' + key)
    return int(value)


def _amount(value, reasons):
    if value is None:
        reasons.append('amount_missing')
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        reasons.append('amount_invalid')
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        reasons.append('amount_invalid')
        return None
    if not number.is_finite():
        reasons.append('amount_invalid')
        return None
    if isinstance(value, float):
        reasons.append('source_float_precision_not_proven')
    return str(value)


def _event(value, reasons):
    if isinstance(value, str):
        try:
            if len(value) == 10:
                date.fromisoformat(value)
                return value
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    reasons.append('event_timezone_or_date_unavailable')
    return None


def collect(command, options, row):
    """Return (finance-compatible snapshot, metadata); exceptions never echo remote text."""
    if command not in COMMAND_SET:
        raise ValueError('unsupported finance live command')
    if not isinstance(options, dict) or not isinstance(row, dict):
        raise ValueError('options and row must be objects')
    opts = {**options, **row}
    if any(opts.get(k) for k in ('apply', 'simulate', 'confirm_stdin', 'fixture', 'source', 'plan')):
        raise ValueError('live finance reads reject execution and alternate sources')
    if opts.get('live') != 'seller':
        raise ValueError('explicit live seller required')
    store = _scalar(opts, 'store')
    if not store or not store.strip():
        raise ValueError('one store required')
    limit = _positive(opts, 'limit', 1000, 100000)
    max_pages = _positive(opts, 'max_pages', 10, 100)
    if command in {'finance transactions', 'finance export'}:
        from .projection import collect_projection
        return collect_projection(opts, store, limit, max_pages)
    if command == 'finance accruals':
        from .accruals import collect_accruals
        return collect_accruals(opts, store, limit, max_pages)
    cursor = _scalar(opts, 'cursor', '1')
    if not cursor.isascii() or not cursor.isdigit() or not 1 <= int(cursor) <= 100000:
        raise ValueError('cursor must be a positive page number')
    page = int(cursor)
    now = datetime.now(timezone.utc).isoformat()
    reasons, rows = [], []
    key = command.split()[1]
    meta = {'source': 'seller_read', 'operation_id': OPS[command], 'status': 'blocked',
            'missing_reasons': reasons, 'observed_at': now, 'pages': 0}
    env = {'rows': rows, 'observed_at': now, 'complete': False, 'pages_fetched': 0,
           'cursor': cursor, 'total_basis': 'retrieved_source_rows_only'}
    data = {'finance': {key: env}}

    def finish(complete=False):
        unique = list(dict.fromkeys(reasons))
        reasons[:] = unique
        env['complete'] = complete and not reasons
        if complete:
            env.pop('next_cursor', None)
        env['pages_fetched'] = meta['pages']
        if reasons:
            env['error'] = ';'.join(reasons)
        meta['status'] = ('partial' if rows else 'blocked') if reasons else 'ok'
        meta['coverage'] = {'returned': len(rows), 'complete': env['complete'],
                            'accruals_inferred': False}
        return data, meta

    if opts.get('as_of'):
        reasons.append('history_unavailable')
        return finish()
    # Product filters cannot be established by financial operation item arrays.
    if any(opts.get(k) is not None for k in ('sku', 'offer_id', 'product_id', 'batch')):
        reasons.append('product_or_batch_ownership_unproven')
        return finish()
    start, end = _scalar(opts, 'from'), _scalar(opts, 'to')
    posting, kind = _scalar(opts, 'posting'), _scalar(opts, 'type')
    if posting is not None and not posting.strip():
        raise ValueError('posting must be nonempty')
    if key == 'transactions' and posting is not None and (start is not None or end is not None):
        raise ValueError('posting and date window are mutually exclusive')
    if key == 'cashflow' and (posting is not None or kind is not None):
        raise ValueError('cashflow transaction filters unsupported')
    if kind is not None and not kind.strip():
        raise ValueError('type must be nonempty')
    window = None
    if posting is None:
        if not start or not end:
            reasons.append('required_date_window_missing')
            return finish()
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
            if first > last:
                raise ValueError()
            zone = ZoneInfo(_scalar(opts, 'tz', 'UTC'))
            a = datetime.combine(first, time.min, zone).astimezone(timezone.utc)
            b = datetime.combine(last + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
        except (ValueError, OverflowError, KeyError):
            raise ValueError('invalid business date window or timezone') from None
        meta['window'] = {'from_inclusive': a.isoformat(), 'to_exclusive': b.isoformat(),
                          'tz': str(zone)}
        # Seller expects UTC date-times at whole-second precision, inclusive end.
        window = {'from': a.strftime('%Y-%m-%dT%H:%M:%SZ'),
                  'to': (b - timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%SZ')}
        if key == 'cashflow' and str(zone) != 'UTC':
            reasons.append('cashflow_business_timezone_not_supported')
            return finish()
    try:
        from readonly_mcp import seller_read, AdapterError
    except ImportError:
        reasons.append('seller_read_dependency_unavailable')
        return finish()
    seen = set()
    if page != 1:
        reasons.append('earlier_pages_not_requested')
    while meta['pages'] < max_pages:
        size = min(1000, limit - len(rows))
        params = {'page': page, 'page_size': size}
        if key == 'transactions':
            params['filter'] = {'transaction_type': kind if kind is not None else 'all'}
            if posting is not None:
                params['filter']['posting_number'] = posting
            else:
                params['filter']['date'] = window
        else:
            params.update(date=window, with_details=True)
        env['next_cursor'] = str(page)
        try:
            response = seller_read(store, OPS[command], params)
        except AdapterError as exc:
            code = str(exc)
            if code in {'method_metadata_not_approved', 'invalid_seller_params', 'seller_schema_rejected'} or re.fullmatch(r'seller_http_[0-9]{3}', code):
                reasons.append(code)
            else:
                reasons.append('seller_read_failed')
            break
        except Exception:
            reasons.append('seller_read_unexpected_failure')
            break
        meta['pages'] += 1
        result = response.get('result') if isinstance(response, dict) else None
        field = 'operations' if key == 'transactions' else 'cash_flows'
        items = result.get(field) if isinstance(result, dict) else None
        if not isinstance(items, list) or any(not isinstance(x, dict) for x in items) or len(items) > size:
            reasons.append('response_shape_invalid')
            break
        page_rows = []
        for item in items:
            # Explicit allowlist: never return buyer/contact fields or arbitrary raw payloads.
            if key == 'transactions':
                identity = item.get('operation_id')
                if isinstance(identity, bool) or not isinstance(identity, (str, int)):
                    reasons.append('operation_id_missing')
                    continue
                identity = str(identity)
                if identity in seen:
                    reasons.append('duplicate_operation_or_page')
                    continue
                seen.add(identity)
                record = {'store': store, 'transaction_id': identity, 'row_id': identity,
                          'occurred_at': _event(item.get('operation_date'), reasons),
                          'type': item.get('operation_type') if isinstance(item.get('operation_type'), str) else None,
                          'amount': _amount(item.get('amount'), reasons),
                          'currency': item.get('currency_code', item.get('currency')),
                          'observed_at': now, 'source_page': page}
                p = item.get('posting')
                if isinstance(p, dict) and isinstance(p.get('posting_number'), str):
                    record['posting'] = p['posting_number']
                if not isinstance(record['occurred_at'], str):
                    reasons.append('operation_date_missing')
                    record.pop('occurred_at')
            else:
                # Report sections are not interchangeable with cash movement amounts.
                # Only normalize an explicitly supplied amount/currency/period.
                period = item.get('period')
                if not isinstance(period, dict) or not isinstance(period.get('begin'), str) or not isinstance(period.get('end'), str):
                    reasons.append('cashflow_period_missing')
                    continue
                first_date = _event(period['begin'], reasons)
                last_date = _event(period['end'], reasons)
                if first_date is None or last_date is None:
                    continue
                identity = (first_date, last_date, str(item.get('currency_code', item.get('currency'))))
                if identity in seen:
                    reasons.append('duplicate_cashflow_period_or_page')
                    continue
                seen.add(identity)
                record = {'store': store, 'amount': _amount(item.get('amount'), reasons),
                          'currency': item.get('currency_code', item.get('currency')),
                          'date': first_date, 'source_period_end': last_date,
                          'observed_at': now, 'source_page': page,
                          'measure': 'reported_cash_flow_not_accrual_or_balance'}
                # Preserve explicit report components separately; never synthesize a total.
                components = {}
                for component in ('commission_amount', 'item_delivery_and_return_amount',
                                  'orders_amount', 'returns_amount', 'services_amount'):
                    if component in item:
                        components[component] = _amount(item[component], reasons)
                meta.setdefault('cashflow_sections', []).append({
                    'period': {'begin': first_date, 'end': last_date},
                    'currency': record['currency'], 'source_page': page,
                    'components': components})
                if item.get('amount') is None:
                    reasons.append('cashflow_section_mapping_unavailable')
            if not isinstance(record.get('currency'), str) or not record['currency']:
                record['currency'] = None
                reasons.append('currency_missing')
            page_rows.append(record)
        rows.extend(page_rows)
        env['next_cursor'] = str(page + 1)
        count = result.get('page_count')
        if count is not None and (type(count) is not int or count < 0 or (items and count < page)):
            reasons.append('pagination_metadata_invalid')
            break
        if count is not None and page >= count:
            return finish(True)
        if not items:
            if count is not None and page < count:
                reasons.append('unexpected_empty_page')
                break
            return finish(True)
        if not page_rows:
            reasons.append('pagination_no_progress')
            break
        if len(rows) >= limit:
            reasons.append('limit_reached')
            break
        page += 1
    else:
        reasons.append('max_pages_reached')
    return finish()
