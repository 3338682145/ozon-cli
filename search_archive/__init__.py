"""Local-only adapter for Agent 74/75 deduplicated Ozon market JSON."""
import hashlib
import json
import math
import os
import stat
from datetime import datetime

FIELDS = ('query', 'add_to_cart', 'avg_price', 'client_count',
          'conversion_to_cart', 'items_views', 'sellers_count')
MAX_BYTES = 20_000_000


def _text(options, key, required=False):
    value = options.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(key + ': 需要非空单值字符串')
    return value


def _read(path):
    """Walk using pinned directory descriptors, never following symlinks."""
    if '\x00' in path or '://' in path:
        raise ValueError('snapshot 必须为本地普通文件')
    parts = path.split('/')
    if '..' in parts:
        raise ValueError('snapshot 不接受父目录跳转')
    parts = [part for part in parts if part not in ('', '.')]
    if not parts:
        raise ValueError('snapshot 必须为普通文件')
    directory = None
    fd = None
    try:
        directory = os.open('/' if path.startswith('/') else '.',
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                              dir_fd=directory)
            os.close(directory)
            directory = next_fd
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('snapshot 必须为至多20MB的普通JSON文件')
        chunks = []
        size = 0
        while True:
            block = os.read(fd, min(65536, MAX_BYTES + 1 - size))
            if not block:
                break
            chunks.append(block)
            size += len(block)
            if size > MAX_BYTES:
                raise ValueError('snapshot 超过20MB')
        return b''.join(chunks)
    except OSError:
        raise ValueError('snapshot 不可读取或含符号链接/特殊文件') from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON 不接受重复键')
        result[key] = value
    return result


def _constant(value):
    raise ValueError('JSON 不接受非有限数值')


def _float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('JSON 不接受非有限数值')
    return number


def adapt(command, merged):
    """Return a sanitized growth data dict; no network, writes or attribution."""
    if not isinstance(merged, dict):
        raise ValueError('options 必须是字典')
    if command != 'market search' or merged.get('archive_kind') != 'ozon-market':
        raise ValueError('仅支持 market search --archive-kind ozon-market')
    if any(key in merged for key in ('fixture', 'input', 'live', 'collect')):
        raise ValueError('归档禁止混合 fixture/input/live/collect')
    if merged.get('apply'):
        raise ValueError('只读归档禁止 apply')
    if _text(merged, 'source', True) != 'ozon-market':
        raise ValueError('source 必须为 ozon-market')
    store = _text(merged, 'store', True)
    archive_store = _text(merged, 'archive_store')
    if archive_store is not None and archive_store != store:
        raise ValueError('archive_store 与 store 不匹配')
    query = _text(merged, 'query', True)
    observed = _text(merged, 'observed_at')
    if observed is not None:
        try:
            stamp = datetime.fromisoformat(observed.replace('Z', '+00:00'))
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError()
        except ValueError:
            raise ValueError('observed_at 必须为带时区的 RFC3339') from None
    raw = _read(_text(merged, 'snapshot', True))
    try:
        rows = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs,
                          parse_constant=_constant, parse_float=_float)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('snapshot 必须为有效UTF-8 JSON') from None
    if not isinstance(rows, list):
        raise ValueError('74/75归档根节点必须为数组')
    records = []
    seen = set()
    missing_fields = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('query'), str) or not row['query'].strip():
            raise ValueError('每行必须含非空原词 query')
        # These scripts already deduplicate by exact query. Do not silently
        # collapse conflicting rows or invent an aggregation rule.
        if row['query'] in seen:
            raise ValueError('归档含重复原词；需提供74/75去重结果')
        seen.add(row['query'])
        for key in FIELDS[1:]:
            value = row.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float))):
                raise ValueError('指标必须为原始标量或null: ' + key)
        if row['query'] != query:
            continue
        clean = {key: row[key] for key in FIELDS if key in row}
        missing_fields.update(key for key in FIELDS if row.get(key) is None)
        # store is CLI routing scope ONLY, never evidence of seller ownership.
        clean.update(source='ozon-market', store=store)
        records.append(clean)
    reasons = ['market_coverage_unknown', 'statistical_window_missing',
               'sampling_region_unknown', 'metric_units_and_denominators_unverified']
    if observed is None:
        reasons.append('observed_at_missing')
    if not records:
        reasons.append('archive_no_matching_records')
    if missing_fields:
        reasons.append('metric_values_missing')
    provenance = {
        'adapter': 'search_archive', 'archive_kind': 'ozon-market',
        'sha256': hashlib.sha256(raw).hexdigest(), 'platform_verified': False,
        'original_row_count': len(rows), 'matched_row_count': len(records),
        'observed_at': observed, 'observation_basis': 'caller_supplied' if observed else 'unknown',
        'complete': False, 'missing_reasons': reasons,
        'missing_fields': sorted(missing_fields),
        'original_denominators': {
            'client_count': '原值逐行保留；是否为转化率分母未知',
            'conversion_to_cart': '原显示值；比例单位及分母未知，不换算'},
        'store_scope': 'caller_routing_only; not_ownership_or_attribution',
        'window': None, 'requests_sent': 0,
    }
    return {'growth': {'market_search': {
        'records': records, 'complete': False, 'observed_at': observed,
        'total': len(rows), 'pages': None, 'next_cursor': None,
        'error': ';'.join(reasons), 'provenance': provenance,
    }}}
