"""Explicit offline posting-window accounting; no collection or business writes."""
from datetime import date, timedelta, timezone
from pathlib import Path
import re

from .implementation import scalar, stamp, integer
from .posting_archive import _read

STATUSES = frozenset(('awaiting_packaging', 'awaiting_deliver', 'awaiting_registration',
    'acceptance_in_progress', 'arbitration', 'client_arbitration', 'delivering',
    'driver_pickup', 'delivered', 'cancelled', 'not_accepted', 'sent_by_seller'))


def _day(text):
    try:
        value = date.fromisoformat(text)
        if value.isoformat() != text:
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise ValueError('日期必须为 YYYY-MM-DD') from None


def _sku(value):
    return str(value) if type(value) is int and value > 0 else None


def _quantity(value):
    return value if type(value) is int and value > 0 else None


def _same_value(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same_value(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same_value(a, b) for a, b in zip(left, right))
    return left == right


def _bucket():
    return {'known_units': 0, 'units': 0, 'by_status': {}}


def _add(bucket, quantity, status):
    if quantity is None:
        bucket['units'] = None
    else:
        bucket['known_units'] += quantity
        if bucket['units'] is not None:
            bucket['units'] += quantity
    if status is not None:
        counts = bucket['by_status'].setdefault(status, {'known_units': 0, 'units': 0})
        if quantity is None:
            counts['units'] = None
        else:
            counts['known_units'] += quantity
            if counts['units'] is not None:
                counts['units'] += quantity


def handle(command, options, row, data):
    if command != 'order export':
        raise ValueError('posting-window 仅支持 order export')
    o = {**options, **row}
    allowed = {'archive_kind', 'store', 'archive_store', 'snapshot', 'basis', 'from', 'to',
               'tz', 'pad_days', 'statement', 'out', 'format', 'state_dir', 'row_id'}
    if data or set(o) - allowed:
        raise ValueError('posting-window 禁止 fixture/live/input、执行参数及不适用筛选/分页参数')
    for key in allowed - {'row_id'}:
        if key in o:
            scalar(o, key)
        if key in options and key in row and options[key] != row[key]:
            raise ValueError('posting-window 参数不可由行覆盖')
    for key in ('store', 'archive_store', 'snapshot', 'basis', 'from', 'to', 'tz', 'pad_days'):
        scalar(o, key, True)
    if o['archive_store'] != o['store']:
        raise ValueError('archive-store 必须与 store 相同；声明不构成归属核验')
    if o['tz'] != 'UTC':
        raise ValueError('posting-window 仅支持显式 tz UTC')
    first, last = _day(o['from']), _day(o['to'])
    pad = integer(o['pad_days'], 'pad_days')
    if last < first:
        raise ValueError('日期倒置')
    try:
        outer_first, outer_last = first - timedelta(days=pad), last + timedelta(days=pad)
        exclusive = outer_last + timedelta(days=1)
    except (OverflowError, ValueError):
        raise ValueError('扩窗日期越界') from None
    if 'out' in o:
        target = Path(o['out']).resolve()
        for key in ('snapshot', 'basis', 'statement'):
            if key in o:
                source = Path(o[key]).resolve()
                if target == source or (target.exists() and source.exists() and target.samefile(source)):
                    raise ValueError('out 不得覆盖归档或 statement')
    sources, seen, conflicts = {}, {}, set()
    gaps = {'archive_ownership_unverified', 'archive_completeness_unknown', 'observation_unknown'}
    missing_identity = 0
    for key, scheme in (('snapshot', 'fbo'), ('basis', 'fbs')):
        raw, digest = _read(o[key], allow_array=True)
        if not isinstance(raw, list) or any(not isinstance(p, dict) for p in raw):
            raise ValueError('posting-window 原始文件必须为发运对象数组')
        sources[scheme] = {'sha256': digest, 'source_posting_count': len(raw)}
        for p in raw:
            # Reject embedded store claims even though ownership cannot be proven.
            def check(value):
                if isinstance(value, dict):
                    if 'store' in value and value['store'] != o['store']:
                        raise ValueError('归档内部店铺不匹配')
                    for child in value.values():
                        check(child)
                elif isinstance(value, list):
                    for child in value:
                        check(child)
            try:
                check(p)
            except RecursionError:
                raise ValueError('归档嵌套过深') from None
            identity = p.get('posting_number')
            if not isinstance(identity, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identity):
                missing_identity += 1
                gaps.add('posting_identity_unknown')
                continue
            if identity in seen:
                if not _same_value(seen[identity], p):
                    conflicts.add(identity)
                    gaps.add('conflicting_duplicate')
            else:
                seen[identity] = p
    by_day, by_sku = {}, {}
    target = _bucket()
    expanded = _bucket()
    observed = {'target_postings': 0, 'expanded_postings': 0, 'outside_expanded_postings': 0,
                'unknown_time_postings': 0, 'conflicting_postings': len(conflicts),
                'missing_identity_postings': missing_identity}
    uncertain = bool(conflicts or missing_identity)
    for identity, p in seen.items():
        if identity in conflicts:
            continue
        try:
            text = p.get('in_process_at')
            if not isinstance(text, str) or 'T' not in text or not text.endswith('Z'):
                raise ValueError()
            day = stamp(text).astimezone(timezone.utc).date()
        except ValueError:
            observed['unknown_time_postings'] += 1
            gaps.add('in_process_at_unknown')
            uncertain = True
            continue
        if not outer_first <= day <= outer_last:
            observed['outside_expanded_postings'] += 1
            continue
        observed['expanded_postings'] += 1
        in_target = first <= day <= last
        if in_target:
            observed['target_postings'] += 1
        status = p.get('status')
        if not isinstance(status, str) or status not in STATUSES:
            status = None
            gaps.add('status_unknown')
        lines = p.get('products')
        if not isinstance(lines, list) or not lines:
            lines = [{}]
            gaps.add('products_unknown')
        for line in lines:
            if not isinstance(line, dict):
                line = {}
            sku, quantity = _sku(line.get('sku')), _quantity(line.get('quantity'))
            if sku is None:
                gaps.add('sku_unknown')
            if quantity is None:
                gaps.add('quantity_unknown')
            _add(expanded, quantity, status)
            if not in_target:
                continue
            _add(target, quantity, status)
            _add(by_day.setdefault(day.isoformat(), _bucket()), quantity, status)
            if sku is not None:
                _add(by_sku.setdefault(sku, _bucket()), quantity, status)
            else:
                # An unidentified line cannot establish any SKU's exact total.
                uncertain = True
    if uncertain:
        target['units'] = expanded['units'] = None
        for bucket in [target, expanded, *by_day.values(), *by_sku.values()]:
            bucket['units'] = None
            for counts in bucket['by_status'].values():
                counts['units'] = None
    comparison = None
    if 'statement' in o:
        statement, digest = _read(o['statement'])
        if any(statement.get(k) != o[k] for k in ('store', 'from', 'to')):
            raise ValueError('statement 必须明确绑定相同 store/from/to')
        records = statement.get('records')
        if not isinstance(records, list):
            raise ValueError('statement.records 必须为 SKU ordered_units 合计数组')
        ordered = {}
        for item in records:
            if not isinstance(item, dict):
                raise ValueError('statement 行必须为对象')
            sku, quantity = _sku(item.get('sku')), item.get('ordered_units')
            if sku is None or type(quantity) is not int or quantity < 0 or sku in ordered:
                raise ValueError('statement SKU 必须唯一且为正整数，ordered_units 必须为非负整数')
            ordered[sku] = quantity
        residuals = {}
        for sku in sorted(set(ordered) | set(by_sku)):
            shipped = by_sku.get(sku, {}).get('units')
            ordered_units = ordered.get(sku)
            residuals[sku] = {'ordered_units': ordered_units, 'posting_units': shipped,
                'residual': shipped - ordered_units if shipped is not None and ordered_units is not None else None}
        total = sum(ordered.values())
        comparison = {'sha256': digest, 'ordered_units': total, 'posting_units': target['units'],
            'residual': target['units'] - total if target['units'] is not None else None,
            'by_sku': residuals, 'basis': 'observed posting units minus supplied ordered units',
            'complete': False, 'conclusion': 'arithmetic_only; source completeness and business basis unverified'}
        gaps.add('statement_completeness_and_basis_unverified')
    return {'status': 'partial', 'store': o['store'], 'source': {
        'kind': 'local_archive:posting-window', 'archives': sources, 'complete': False,
        'platform_verified': False, 'ownership_verified': False},
        'window': {'from': o['from'], 'to': o['to'], 'tz': 'UTC', 'date_field': 'in_process_at'},
        'required_collection_window': {'from': outer_first.isoformat(), 'to': outer_last.isoformat(),
            'end_exclusive': exclusive.isoformat(), 'pad_days': pad, 'collection_completed': False},
        'observed': observed, 'total_units': target['units'], 'known_units': target['known_units'],
        'by_status': target['by_status'], 'by_day': dict(sorted(by_day.items())),
        'by_sku': dict(sorted(by_sku.items())), 'expanded_observation': expanded,
        'statement_comparison': comparison, 'missing_reasons': sorted(gaps),
        'units_basis': 'observed archive only; unknown values are not zero; no return rate',
        'writes_performed': 0}
