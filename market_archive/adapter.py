"""Normalize explicitly selected JSON archives into growth source envelopes.

No transport, credentials, linked resources, shared state, or ownership inference.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import stat

MAX_BYTES = 20_000_000
KINDS = frozenset(('wordstat', 'seerfar', 'wts'))
_WTS_NUMBERS = ('sessionCount', 'convToCart', 'avgPrice', 'soldSum', 'soldCount',
                'minSellerPrice', 'salesDynamics', 'stock', 'fbsStock', 'fboStock')
_SEER_NUMBERS = ('searchVolume', 'competingProducts', 'count30GrowthRate', 'absoluteRelevancy')


def _one(options, key, required=False):
    value = options.get(key)
    if isinstance(value, list):
        if len(value) != 1:
            raise ValueError(f'{key}: 需要单值，请拆行')
        value = value[0]
    if value is None:
        if required:
            raise ValueError(f'缺少 {key}')
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{key}: 需要非空字符串')
    return value


class _JSONFloat(str):
    """Exact JSON numeric token, distinct from a native JSON string."""


def _text(value):
    # Only business scalar labels are retained. Do not leak filesystem/URL values.
    if value is None:
        return None
    if not isinstance(value, str) or isinstance(value, _JSONFloat) or len(value) > 2048:
        raise ValueError('归档文本字段必须为至多2048字符的字符串')
    if any(ord(c) < 32 for c in value) or '://' in value or value.startswith(('/', '~')) or '\\' in value:
        raise ValueError('归档业务字段不得包含URL、绝对路径或控制字符')
    return value


def _platform(value):
    """Retain provider codes as labels, never interpret them as rankings."""
    if type(value) is int:
        return value
    # Preserve existing string/null support and its text safety checks. In
    # particular bool is not a platform code, despite being an int subclass.
    return _text(value)


def _number(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError('统计值必须为数值字符串或整数')
    try:
        if not Decimal(str(value)).is_finite():
            raise ValueError()
    except (InvalidOperation, ValueError):
        raise ValueError('统计值必须为有限数值；缺失请使用null') from None
    # Numeric tokens become ordinary strings only after metric validation.
    return str(value) if isinstance(value, _JSONFloat) else value


def _stamp(value):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})', value):
            raise ValueError()
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.utcoffset() is None:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('观测时间必须为带时区RFC3339') from None
    return value


def _day(value):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError()
        date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError('日期必须为YYYY-MM-DD或null') from None
    return value


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON包含重复字段')
        result[key] = value
    return result


def _load(filename):
    """Open every component without following symlinks, including parent dirs.

    Nonblocking open prevents a FIFO from hanging before the fstat check.
    Directory-relative traversal avoids a check/open symlink race.
    """
    path = Path(filename)
    parts = path.parts
    if not parts or '..' in parts:
        raise ValueError('snapshot 路径不得包含父目录跳转')
    directory = descriptor = None
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        directory = os.open('/' if path.is_absolute() else '.', flags | os.O_DIRECTORY)
        names = parts[1:] if path.is_absolute() else parts
        if not names:
            raise ValueError('snapshot 必须是普通JSON文件')
        for component in names[:-1]:
            child = os.open(component, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(names[-1], flags, dir_fd=directory)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('snapshot 必须是至多20MB的普通JSON文件')
        chunks, size = [], 0
        while True:
            chunk = os.read(descriptor, min(65536, MAX_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError('snapshot 超过20MB')
        raw = b''.join(chunks)
        after = os.fstat(descriptor)
        if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError('snapshot 读取期间发生变化')
        obj = json.loads(raw.decode('utf-8'), parse_float=_JSONFloat,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError('非法JSON数值')),
                         object_pairs_hook=_pairs)
        if not isinstance(obj, list) or any(not isinstance(x, dict) for x in obj):
            raise ValueError('第三方归档根节点必须为对象数组')
        return obj, hashlib.sha256(raw).hexdigest(), len(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('无法读取安全的本地JSON归档；检查类型、大小和符号链接') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if directory is not None:
            os.close(directory)


def _base(kind, store, observed):
    return {'source': kind, 'store': store, 'observed_at': observed,
            'market_scope': 'third_party_market_statistics', 'own_store': False,
            'rank_type': 'unknown', 'placement': 'unknown', 'region': None}


def _wordstat(items, query, store, observed, region, reasons):
    records = []
    for index, item in enumerate(items):
        seed = _text(item.get('seed'))
        rows = item.get('rows')
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError('Wordstat rows 必须为对象数组')
        seed_match = seed == query
        hits = []
        for row_index, row in enumerate(rows):
            word = _text(row.get('query'))
            if seed_match or word == query:
                hits.append({'row_index': row_index, 'query': word, 'count': _number(row.get('count'))})
        if not seed_match and not hits:
            continue
        actual_region = _text(item.get('region'))
        if region is not None and actual_region != region:
            continue
        notice = item.get('no_impression_data_notice')
        if notice is not None and not isinstance(notice, (bool, str)):
            raise ValueError('Wordstat notice 必须为布尔、字符串或null')
        if isinstance(notice, str):
            notice = _text(notice)
        record = _base('wordstat', store, observed)
        record.update(query=query, seed=seed, archive_index=index,
                      match_basis='seed_exact' if seed_match else 'query_exact',
                      mode=_text(item.get('mode')), region=actual_region,
                      region_id=_number(item.get('region_id')),
                      collected_date=_day(item.get('collected_date')),
                      period=_text(item.get('period')),
                      header_total=_number(item.get('header_total')),
                      no_impression_data_notice=notice, rows=hits,
                      denominator={'header_total': _number(item.get('header_total')),
                                   'basis': 'provider_header_total; not_store_buyers'},
                      coverage={'raw_rows': len(rows), 'matched_rows': len(hits)})
        if not observed:
            reasons.add('observed_at_missing')
        if notice:
            reasons.add('provider_no_impression_data_notice')
        if record['header_total'] is None:
            reasons.add('original_denominator_missing')
        if any(r['count'] is None for r in hits):
            reasons.add('metric_missing')
        records.append(record)
    return records


def _seerfar(items, query, store, observed, region, reasons):
    records = []
    for index, item in enumerate(items):
        if _text(item.get('query')) != query:
            continue
        if region is not None:
            reasons.add('sampling_region_unavailable_for_filter')
            continue
        evidence = item.get('evidence')
        if not isinstance(evidence, list) or any(not isinstance(e, dict) for e in evidence):
            raise ValueError('Seerfar evidence 必须为对象数组')
        kept = []
        for evidence_index, entry in enumerate(evidence):
            fields = entry.get('raw_fields')
            if not isinstance(fields, dict):
                raise ValueError('Seerfar raw_fields 必须为对象')
            raw_query = _text(fields.get('query'))
            if raw_query != query:
                reasons.add('evidence_query_mismatch')
                continue
            stamp = _stamp(entry.get('queried_at_utc')) or observed
            if not stamp:
                reasons.add('observed_at_missing')
            raw = {'query': raw_query, 'platform': _platform(fields.get('platform'))}
            raw.update({k: _number(fields.get(k)) for k in _SEER_NUMBERS})
            if any(raw[k] is None for k in _SEER_NUMBERS):
                reasons.add('metric_missing')
            row_index = entry.get('row_index')
            if row_index is not None and (type(row_index) is not int or row_index < 0):
                raise ValueError('Seerfar row_index 必须为非负整数或null')
            kept.append({'evidence_index': evidence_index, 'row_index': row_index,
                         'queried_at_utc': stamp, 'raw_fields': raw,
                         'denominator': None})
        stamps = {e['queried_at_utc'] for e in kept}
        record = _base('seerfar', store, next(iter(stamps)) if len(stamps) == 1 else None)
        record.update(query=query, archive_index=index, evidence=kept,
                      period_start=_day(item.get('period_start')),
                      period_end=_day(item.get('period_end')),
                      denominator=None,
                      coverage={'raw_evidence': len(evidence), 'matched_evidence': len(kept)})
        reasons.add('original_denominator_missing')
        if not kept:
            reasons.add('matching_evidence_unavailable')
            continue
        records.append(record)
    return records


def _wts(items, sku, store, observed, region, reasons):
    records = []
    for index, item in enumerate(items):
        actual_sku = item.get('sku')
        if not isinstance(actual_sku, str):
            raise ValueError('WTS sku 必须为字符串，禁止丢失前导零')
        if actual_sku != sku:
            continue
        if region is not None:
            reasons.add('sampling_region_unavailable_for_filter')
            continue
        record = _base('wts', store, observed)
        variant = item.get('variantId')
        if variant is not None and (isinstance(variant, (bool, _JSONFloat)) or not isinstance(variant, (str, int))):
            raise ValueError('WTS variantId 必须为字符串、整数或null')
        record.update(target_sku=actual_sku, archive_index=index,
                      variantId=_text(str(variant)) if variant is not None else None,
                      category1=_text(item.get('category1')), category3=_text(item.get('category3')),
                      denominator=None)
        record.update({k: _number(item.get(k)) for k in _WTS_NUMBERS})
        if any(record[k] is None for k in _WTS_NUMBERS):
            reasons.add('metric_missing')
        if not observed:
            reasons.add('observed_at_missing')
        reasons.add('original_denominator_missing')
        records.append(record)
    return records


def adapt(command, merged):
    """Return a standard growth data dictionary, not a business result.

    ``store`` is only caller routing context, never third-party ownership proof.
    All output fields are explicitly selected; raw source_file is never used.
    """
    if not isinstance(merged, dict):
        raise ValueError('options 必须为对象')
    kind = _one(merged, 'archive_kind', True)
    if kind not in KINDS or _one(merged, 'source', True) != kind:
        raise ValueError('archive_kind 与 source 必须同为 wordstat/seerfar/wts')
    expected = 'market product' if kind == 'wts' else 'market search'
    if command != expected:
        raise ValueError(f'{kind} 仅支持 {expected}，不是排名、评价或自店数据源')
    store = _text(_one(merged, 'store', True))
    archive_store = _one(merged, 'archive_store')
    if archive_store is not None and archive_store != store:
        raise ValueError('archive_store 与 store 不一致')
    # These archives cannot establish seller product ownership.
    if any(merged.get(k) is not None for k in ('sku', 'offer_id', 'product_id')):
        raise ValueError('市场归档不证明自店标识归属；商品统计请使用 target_sku')
    selector = _text(_one(merged, 'target_sku' if kind == 'wts' else 'query', True))
    if kind == 'wts' and merged.get('query') is not None:
        raise ValueError('WTS 不支持 query 筛选')
    if kind != 'wts' and merged.get('target_sku') is not None:
        raise ValueError('词统计归档不支持 target_sku 筛选')
    observed = _stamp(_one(merged, 'observed_at'))
    region = _text(_one(merged, 'region'))
    items, digest, size = _load(_one(merged, 'snapshot', True))
    reasons = {'archive_coverage_unverified', 'statistical_period_boundaries_unverified'}
    if kind == 'wordstat':
        records = _wordstat(items, selector, store, observed, region, reasons)
    elif kind == 'seerfar':
        records = _seerfar(items, selector, store, observed, region, reasons)
    else:
        records = _wts(items, selector, store, observed, region, reasons)
    selected = len(records)
    if not records:
        reasons.add('no_matching_archive_records')
    if any(r.get('region') is None for r in records):
        reasons.add('sampling_region_unknown')
    # Dates of collection/query are not completed statistical windows. Fail closed
    # for replay and requested windows, even if observation timestamps are known.
    if merged.get('as_of') is not None:
        _stamp(_one(merged, 'as_of', True))
        records = []
        reasons.add('history_unavailable')
    if merged.get('from') is not None or merged.get('to') is not None:
        records = []
        reasons.add('requested_window_unavailable')
    stamps = {r['observed_at'] for r in records}
    env_observed = next(iter(stamps)) if len(stamps) == 1 else None
    if env_observed is None:
        reasons.add('observed_at_missing' if not stamps or None in stamps else 'mixed_observation_times')
    provenance = {'adapter': 'market_archive', 'schema_version': 1, 'archive_kind': kind,
                  'sha256': digest, 'bytes': size, 'platform_verified': False,
                  'store_binding': 'caller_routing_only; not_seller_ownership',
                  'coverage': {'raw_records': len(items), 'selected_records': selected,
                               'returned_records': len(records), 'complete': False},
                  'missing_reasons': sorted(reasons),
                  'policy': 'market_statistics_only; no_organic_rank_or_ad_attribution'}
    env = {'records': records, 'complete': False, 'observed_at': env_observed,
           'pages': None, 'total': len(items), 'total_basis': 'raw_archive_objects_not_market_total',
           'error': '; '.join(sorted(reasons)), 'missing_reasons': sorted(reasons),
           'provenance': provenance}
    return {'growth': {command.replace(' ', '_'): env}}
