"""Adapt explicit cockpit JSON to growth's ops_metrics envelope (stdlib only)."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_BYTES = 20_000_000
METRICS = ('impressions', 'sessions', 'cart', 'orders', 'revenue')
_ID = re.compile(r'[\w.-]{1,200}', re.UNICODE)


def _one(options, key, required=False):
    value = options.get(key)
    if isinstance(value, list):
        if len(value) != 1:
            raise ValueError(f'{key}: 仅支持单值，请拆行')
        value = value[0]
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{key}: 需要非空字符串')
    return value


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('日期必须为 YYYY-MM-DD')
    try:
        result = date.fromisoformat(value)
        if result == date.max:
            raise ValueError()
        return result
    except ValueError:
        raise ValueError('无效日期') from None


def _stamp(value):
    if not isinstance(value, str) or not re.match(r'^\d{4}-\d{2}-\d{2}T', value):
        raise ValueError('时间必须为带时区 ISO 时间')
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError()
        return result
    except ValueError:
        raise ValueError('时间必须为带时区 ISO 时间') from None


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON 包含重复键')
        result[key] = value
    return result


def _bad_constant(value):
    raise ValueError('JSON 不允许非有限数值')


def _read(path_text):
    """Walk with dir_fd and NOFOLLOW, including every parent; never open a FIFO."""
    path = Path(path_text)
    if '..' in path.parts:
        raise ValueError('snapshot 不允许父目录跳转')
    parts = path.parts[1:] if path.is_absolute() else path.parts
    if not parts:
        raise ValueError('snapshot 必须是普通文件')
    directory = None
    fd = None
    try:
        directory = os.open('/' if path.is_absolute() else '.', os.O_RDONLY | os.O_DIRECTORY)
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('snapshot 必须为至多20MB的普通文件')
        chunks = []
        size = 0
        while True:
            chunk = os.read(fd, min(65536, MAX_BYTES + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError('snapshot 超过20MB')
            chunks.append(chunk)
        raw = b''.join(chunks)
    except (OSError, TypeError):
        raise ValueError('snapshot 无法安全读取（禁止符号链接及特殊文件）') from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)
    try:
        obj = json.loads(raw.decode('utf-8'), parse_float=str,
                         parse_constant=_bad_constant, object_pairs_hook=_pairs)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('snapshot 必须为有效 UTF-8 JSON') from None
    if not isinstance(obj, dict):
        raise ValueError('snapshot 根节点必须为对象')
    return obj, hashlib.sha256(raw).hexdigest()


def _metrics(value):
    if not isinstance(value, dict):
        raise ValueError('指标必须为对象')
    out = {}
    for key in METRICS:
        v = value.get(key)
        if v is None:
            out[key] = None
            continue
        if isinstance(v, bool) or not isinstance(v, (str, int)):
            raise ValueError(f'{key}: 需要非负数或 null')
        try:
            number = Decimal(str(v))
            if not number.is_finite() or number < 0 or (key != 'revenue' and number != number.to_integral_value()):
                raise ValueError()
        except (InvalidOperation, ValueError):
            raise ValueError(f'{key}: 无效非负指标') from None
        # Preserve strings and integer values without floating-point rounding.
        out[key] = v
    return out


def adapt(command, merged):
    """Return a standard growth data dict; caller removes archive CLI options."""
    if command not in ('ops daily', 'ops weekly'):
        raise ValueError('cockpit 仅支持 ops daily / ops weekly')
    if not isinstance(merged, dict):
        raise ValueError('options 必须为对象')
    if _one(merged, 'archive_kind', True) != 'cockpit':
        raise ValueError('archive_kind 必须为 cockpit')
    store = _one(merged, 'store', True)
    if _one(merged, 'archive_store', True) != store:
        raise ValueError('archive_store 必须与 store 完全一致')
    obj, digest = _read(_one(merged, 'snapshot', True))
    start, end = _day(obj.get('dateFrom')), _day(obj.get('dateTo'))
    if end < start:
        raise ValueError('原始日期区间逆序')
    wanted_start, wanted_end = _day(_one(merged, 'from', True)), _day(_one(merged, 'to', True))
    if wanted_end < wanted_start:
        raise ValueError('查询日期区间逆序')
    try:
        tz = ZoneInfo(_one(merged, 'tz') or 'UTC')
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('无效 IANA 时区') from None
    ws = datetime.combine(start, time(), tz)
    we = datetime.combine(end + timedelta(days=1), time(), tz)
    reasons = {'store_ownership_user_declared_not_platform_evidence',
               'sku_coverage_unverified', 'currency_and_metric_denominators_unverified'}
    observed = None
    time_source = 'unavailable'
    queried = obj.get('queriedAt')
    if queried is not None:
        try:
            observed = _stamp(queried)
            time_source = 'archive.queriedAt'
        except ValueError:
            reasons.add('queried_at_invalid_or_timezone_missing')
    explicit = _one(merged, 'observed_at')
    if explicit is not None:
        supplied = _stamp(explicit)
        if observed is not None and supplied < observed:
            raise ValueError('observed_at 不得早于原 queriedAt')
        observed = supplied
        time_source = 'cli_user_declared_observed_at'
        reasons.add('observation_time_user_declared')
    if observed is None:
        reasons.add('observed_at_missing')
    elif observed < we:
        reasons.add('observation_before_window_end')
    as_of_text = _one(merged, 'as_of')
    as_of = _stamp(as_of_text) if as_of_text else None
    rows = obj.get('rows')
    if not isinstance(rows, dict):
        raise ValueError('rows 必须为 SKU 键对象')
    records, products = [], []
    nulls = 0
    for sku, original in rows.items():
        if not isinstance(sku, str) or not _ID.fullmatch(sku):
            raise ValueError('rows SKU 必须为无路径的字符串标识')
        values = _metrics(original)
        nulls += sum(v is None for v in values.values())
        products.append({'store': store, 'sku': sku, 'ownership_basis': 'user_archive_declaration',
                         'platform_verified': False})
        rec = {'store': store, 'sku': sku, 'scope': 'sku', **values,
               'window_start': ws.isoformat(), 'window_end': we.isoformat(),
               'observed_at': observed.isoformat() if observed else None,
               'denominator': 'original_archive_sku_window; unique_person_basis_unknown'}
        if start == end:
            rec['date'] = start.isoformat()
        else:
            rec['aggregation'] = 'original_multi_day_total_not_daily'
        records.append(rec)
    if nulls:
        reasons.add('metric_values_missing')
    if not rows:
        reasons.add('no_archive_sku_rows')
    if start != end:
        reasons.add('daily_breakdown_unavailable')
    if not (wanted_start <= start and end <= wanted_end):
        records = []
        reasons.add('archive_window_not_contained_in_requested_window')
    # Missing dimensions cannot silently turn a filtered request into store-wide data.
    if any(merged.get(k) is not None for k in ('batch', 'group', 'entity', 'keyword', 'campaign_id')):
        records = []
        reasons.add('requested_dimension_unavailable')
    identifiers = {k: _one(merged, k) for k in ('sku', 'offer_id', 'product_id')}
    if identifiers['offer_id'] is not None or identifiers['product_id'] is not None:
        records = []
        reasons.add('identifier_mapping_unavailable')
    if identifiers['sku'] is not None and identifiers['sku'] not in rows:
        records = []
        reasons.add('no_matching_sku')
    # Retain ALL SKU rows for a valid SKU request; growth performs its own filtering.
    if as_of and (observed is None or observed > as_of or we > as_of):
        records = []
        reasons.add('history_unavailable')
    visible = [start.isoformat()] if start == end and records else []
    expected = (wanted_end - wanted_start).days + 1
    if len(visible) != expected:
        reasons.add('missing_days')
    aggregates = {}
    for key in ('metrics', 'sku_sum'):
        if key in obj:
            validated = _metrics(obj[key])
            if records and not any(identifiers.values()):
                aggregates[key] = validated
    if not records or any(identifiers.values()):
        reasons.add('aggregate_values_withheld_for_scope_or_history')
    # Free-form source labels are not copied: they may contain URLs or private text.
    label_hashes = {}
    for key in ('coverage', 'sourceBasis'):
        if key in obj:
            if not isinstance(obj[key], str):
                raise ValueError(f'{key}: 必须为字符串')
            label_hashes[key + '_sha256'] = hashlib.sha256(obj[key].encode()).hexdigest()
    provenance = {
        'adapter': 'daily_archive', 'archive_kind': 'cockpit', 'sha256': digest,
        'platform_verified': False, 'ownership_basis': 'explicit_archive_store_user_declaration',
        'observation_time_source': time_source,
        'original_window': {'from': start.isoformat(), 'to': end.isoformat(), 'tz': str(tz),
                            'timezone_basis': 'cli_tz' if merged.get('tz') else 'growth_default_UTC'},
        'original_denominators': {'sku_rows': len(rows), 'period_days': (end-start).days+1,
                                  'aggregates': aggregates, 'unique_people': None},
        'coverage': {'visible_daily_dates': visible, 'expected_days': expected,
                     'null_metric_count': nulls, 'store_total_available': False},
        'labels': label_hashes,
        'aggregate_policy': 'original values only; not independent shop/card totals; never sum people',
    }
    env = {'records': records, 'observed_at': observed.isoformat() if observed else None,
           'complete': False, 'error': ';'.join(sorted(reasons)),
           'pages': 1, 'total': len(rows), 'provenance': provenance,
           'missing_reasons': sorted(reasons)}
    return {'products': products, 'growth': {'ops_metrics': env}}
