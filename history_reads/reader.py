"""Read an existing Ozondata index through its hash-pinned CLI only."""
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ozon_runtime import get_path

COMMAND_SET = frozenset({'ops history', 'ops daily', 'ops weekly'})
SCRIPT_SHA256 = '110d22ba9c40c4cfd02ef69d288425a92857b72216f0e7abab15af6f6e4caccb'
SCRIPT = Path(__file__).resolve().parents[2] / 'Ozondata' / 'ozon_data.py'
MAX_OUTPUT = 20_000_000
MAX_SCRIPT = 2_000_000
_METRICS = ('carts', 'currency', 'orders', 'ordersSemantics', 'pdp', 'revenue', 'views')
_WORD_METRICS = ('currency', 'gmv', 'orders', 'position', 'searchUsers', 'viewConversion', 'viewUsers')


def _stamp(value):
    if not isinstance(value, str):
        raise ValueError('时间必须为带时区 ISO 字符串')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except ValueError:
        raise ValueError('时间必须为带时区 ISO 字符串') from None


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('日期必须为 YYYY-MM-DD')
    return date.fromisoformat(value)


def _one(row, key, required=False):
    value = row.get(key)
    if isinstance(value, list):
        if len(value) != 1:
            raise ValueError(key + ': 仅允许单值')
        value = value[0]
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ValueError(key + ': 需要非空字符串')
    return value


def _boundary(value, tz, end=False):
    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        day = _day(value) + (timedelta(days=1) if end else timedelta())
        return datetime.combine(day, time(), tz).astimezone(timezone.utc)
    return _stamp(value)


def _window(value, tz):
    if not isinstance(value, dict):
        raise ValueError('来源窗口缺失')
    start, end = _boundary(value.get('from'), tz), _boundary(value.get('to'), tz, True)
    if end <= start:
        raise ValueError('来源窗口逆序')
    return start, end


def _metrics(record, names):
    result = {}
    for key in names:
        value = record.get(key)
        if value is None or isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError('非有限来源数值')
            result[key] = value
        elif isinstance(value, str):
            if key == 'currency' and re.fullmatch(r'[A-Z]{3}', value):
                result[key] = value
            elif key == 'ordersSemantics':
                # Unknown prose can contain private material; retain no raw prose.
                result[key] = None
            elif re.fullmatch(r'[<>≤≥~]?\s*-?\d+(?:[.,]\d+)?%?', value):
                result[key] = value
            else:
                result[key] = None
        else:
            result[key] = None
    return result


def _base():
    return {'source': 'ozondata:local-pinned-cli', 'status': 'blocked',
            'missing_reasons': [], 'observed_at': datetime.now(timezone.utc).isoformat(),
            'coverage': None, 'keyword_window': None, 'pages': None,
            'network_requests': 0, 'platform_verified': False}


def _stop(meta, reason, status='blocked'):
    meta['status'] = status
    meta['missing_reasons'] = sorted(set(meta['missing_reasons'] + [reason]))
    return {}, meta


def _execute(store, sku, start, end, cutoff, home):
    """No shell, inherited environment, ingest, refresh, or fallback executable."""
    script_text = get_path('OZON_DATA_SCRIPT', default=str(SCRIPT))
    if script_text is None:
        raise ValueError('ozondata_config_invalid')
    script = Path(script_text)
    if not script.is_absolute() or script.is_symlink():
        raise ValueError('ozondata_config_invalid')
    try:
        fd = os.open(script, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise RuntimeError('ozondata_tool_unavailable') from None
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError('ozondata_tool_unavailable')
        if info.st_size > MAX_SCRIPT:
            raise RuntimeError('ozondata_tool_too_large')
        script_bytes = source.read(MAX_SCRIPT + 1)
    if len(script_bytes) > MAX_SCRIPT:
        raise RuntimeError('ozondata_tool_too_large')
    if hashlib.sha256(script_bytes).hexdigest() != SCRIPT_SHA256:
        raise RuntimeError('ozondata_tool_hash_mismatch')
    args = [sys.executable, '-IB', '-', 'sku', sku, '--store', store,
            '--from', start, '--to', end, '--as-of', cutoff, '--format', 'json']
    result = subprocess.run(args, env={'OZON_DATA_HOME': str(home)},
                            cwd=str(script.parent), input=script_bytes,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=30, check=False)
    if result.returncode:
        raise RuntimeError('ozondata_tool_failed')
    if len(result.stdout) > MAX_OUTPUT:
        raise RuntimeError('ozondata_output_too_large')
    try:
        obj = json.loads(result.stdout, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError):
        raise RuntimeError('ozondata_invalid_json') from None
    if not isinstance(obj, dict):
        raise RuntimeError('ozondata_invalid_schema')
    return obj


def collect(command, options, row):
    if command not in COMMAND_SET:
        raise ValueError('history_reads 不支持该命令')
    merged = {**options, **row}
    for key in ('apply', 'simulate', 'collect'):
        if merged.get(key):
            raise ValueError('history_reads 禁止执行、模拟和采集')
    for key in ('fixture', 'source', 'snapshot'):
        if merged.get(key) is not None:
            raise ValueError('live 不得混用 fixture/source/snapshot')
    if merged.get('live') not in (None, 'ozondata'):
        raise ValueError('history_reads 仅支持 live ozondata')
    store, sku = _one(merged, 'store', True), _one(merged, 'sku', True)
    if store.startswith('-') or sku.startswith('-'):
        raise ValueError('标识不得为选项')
    # The source has no alternate-identifier mapping evidence.
    if any(merged.get(k) is not None for k in ('offer_id', 'product_id', 'batch', 'entity', 'group')):
        raise ValueError('该来源不能校验替代标识、批次或分组')
    start, end = _one(merged, 'from', True), _one(merged, 'to', True)
    first, last = _day(start), _day(end)
    if last < first or (last - first).days > 3660:
        raise ValueError('日期窗口逆序或超过3661天')
    cutoff_text = _one(merged, 'as_of', True)
    cutoff = _stamp(cutoff_text)
    if cutoff > datetime.now(timezone.utc):
        raise ValueError('as_of 不得在未来')
    try:
        tz = ZoneInfo(_one(merged, 'tz') or 'UTC')
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('无效 IANA 时区') from None
    include = merged.get('include')
    names = []
    if include is not None:
        for part in include if isinstance(include, list) else [include]:
            if not isinstance(part, str):
                raise ValueError('include 必须为字符串')
            names.extend(part.split(','))
        if not names or any(not name for name in names) or set(names) - {'history', 'ops_metrics', 'keywords'}:
            raise ValueError('不支持的 include 来源')
    else:
        names = ['history'] if command == 'ops history' else ['ops_metrics']
    meta = _base()
    try:
        home_text = get_path('OZON_DATA_HOME')
    except ValueError:
        return _stop(meta, 'ozondata_config_invalid')
    if not home_text:
        return _stop(meta, 'ozon_data_home_missing')
    home = Path(home_text)
    if not home.is_absolute() or home.is_symlink() or not home.is_dir():
        return _stop(meta, 'ozon_data_home_invalid')
    try:
        obj = _execute(store, sku, start, end, cutoff_text, home)
    except ValueError:
        return _stop(meta, 'ozondata_config_invalid')
    except subprocess.TimeoutExpired:
        return _stop(meta, 'ozondata_timeout', 'failed')
    except RuntimeError as exc:
        # Only our own fixed reason codes, never provider exception text.
        reason = str(exc)
        return _stop(meta, reason if reason.startswith('ozondata_') and re.fullmatch('[a-z_]+', reason) else 'ozondata_failed',
                     'blocked' if reason == 'ozondata_tool_unavailable' else 'failed')
    except OSError:
        return _stop(meta, 'ozondata_local_io_unavailable')
    try:
        return _adapt(obj, store, sku, start, end, cutoff, tz, names, meta)
    except (ValueError, TypeError, KeyError, OverflowError):
        return _stop(meta, 'ozondata_invalid_schema', 'failed')


def _adapt(obj, store, sku, start, end, cutoff, tz, names, meta):
    query = obj.get('query', {})
    if not isinstance(query, dict):
        raise ValueError()
    as_of = query.get('asOf')
    if isinstance(as_of, dict):
        # Real CLI returns both normalized and raw cutoff evidence.
        if _stamp(as_of.get('value')) != cutoff or ('raw' in as_of and _stamp(as_of['raw']) != cutoff):
            return _stop(meta, 'ozondata_query_scope_mismatch')
        as_of = as_of['value']
    if (query.get('store') != store or query.get('sku') != sku or query.get('from') != start
            or query.get('to') != end or query.get('format') != 'json'
            or _stamp(as_of) != cutoff):
        return _stop(meta, 'ozondata_query_scope_mismatch')
    requested = (_day(end) - _day(start)).days + 1
    wanted_start, wanted_end = _window({'from': start, 'to': end}, tz)
    reasons = meta['missing_reasons']
    # Use all contributing date evidence, not the earliest pre-cutoff batch:
    # post-cutoff backfill must never turn today's aggregate into past knowledge.
    evidence = {}
    for source in obj.get('sources', []):
        if not isinstance(source, dict):
            raise ValueError()
        day = source.get('businessDate')
        if isinstance(day, list):
            # Source summaries are sets, not parallel date/timestamp arrays.
            # Only a singleton date identifies an unambiguous batch.
            for value in day:
                _day(value)
            day = day[0] if len(day) == 1 else None
        if day:
            _day(day)
            values = source.get('observedAt')
            values = values if isinstance(values, list) else [values]
            evidence.setdefault(day, []).extend(_stamp(value) for value in values)
    records, dates, stamps = [], set(), []
    daily = obj.get('daily')
    if not isinstance(daily, list):
        raise ValueError()
    seen = set()
    for item in daily:
        if not isinstance(item, dict):
            raise ValueError()
        # date is the statistical day; businessDate identifies a batch and may
        # be identical for many days. Never group statistical rows by batch.
        day = item.get('date') or item.get('businessDate')
        _day(day)
        if day in seen:
            raise ValueError()
        seen.add(day)
        if not start <= day <= end or item.get('present') is not True:
            continue
        version = item
        selected_version = None
        history = item.get('history')
        if history:
            if not isinstance(history, list) or any(not isinstance(v, dict) for v in history):
                raise ValueError()
            selected = [v for v in history if v.get('selected') is True]
            if len(selected) > 1:
                raise ValueError()
            if selected:
                # Selected version is authoritative, including its observation
                # and batch window; unselected later backfills are not evidence.
                selected_version = selected[0]
                version = {**item, **selected_version}
                if 'values' in selected_version:
                    values = selected_version['values']
                    if not isinstance(values, dict):
                        raise ValueError()
                    # Once versioned values exist, never inherit current
                    # aggregate metrics for absent historical values.
                    for key in ('carts', 'orders', 'pdp', 'revenue', 'views'):
                        version[key] = values.get(key)
            else:
                reasons.append('history_events_schema_unavailable')
        a, b = _window(version.get('businessWindow'), tz)
        day_start = datetime.combine(_day(day), time(), tz).astimezone(timezone.utc)
        day_end = datetime.combine(_day(day) + timedelta(days=1), time(), tz).astimezone(timezone.utc)
        if a > day_start or b < day_end:
            reasons.append('business_window_mismatch')
            continue
        source = version.get('source')
        if source is not None and not isinstance(source, (dict, str)):
            raise ValueError()
        # Legacy strings are labels only, never timestamp evidence.
        exact = source.get('observedAt') if isinstance(source, dict) else None
        if selected_version is not None:
            selected_source = selected_version.get('source')
            if selected_source is not None and not isinstance(selected_source, (dict, str)):
                raise ValueError()
            # A version-level timestamp must not be masked by an inherited
            # top-level source belonging to a later aggregate.
            selected_exact = selected_source.get('observedAt') if isinstance(selected_source, dict) else None
            exact = selected_exact if selected_exact is not None else selected_version.get('observedAt', exact)
        observed = [_stamp(exact)] if exact is not None else evidence.get(version.get('businessDate') or day, [])
        if not observed:
            reasons.append('daily_observation_evidence_missing')
            continue
        observation = max(observed)
        if b > cutoff or observation > cutoff:
            reasons.append('future_or_backfilled_daily_excluded')
            continue
        rec = {'store': store, 'sku': sku, 'date': day,
               'observed_at': observation.isoformat(), 'window_start': a.isoformat(),
               'window_end': b.isoformat(), 'source': 'ozondata', **_metrics(version, _METRICS)}
        # Retain batch boundaries separately from the statistical date, without
        # copying source paths, locators, notes or arbitrary history payloads.
        rec['businessWindow'] = {k: version['businessWindow'][k] for k in ('from', 'to')}
        if version.get('businessDate') is not None:
            _day(version['businessDate'])
            rec['businessDate'] = version['businessDate']
        if any(version.get(key) is not None and rec.get(key) is None for key in _METRICS if key != 'ordersSemantics'):
            reasons.append('daily_metric_value_unmapped')
        if version.get('ordersSemantics') is not None:
            reasons.append('orders_semantics_unmapped')
        records.append(rec)
        dates.add(day)
        stamps.append(observation)
    missing_days = [( _day(start) + timedelta(days=n)).isoformat() for n in range(requested)
                    if (_day(start) + timedelta(days=n)).isoformat() not in dates]
    meta['coverage'] = {'from': start, 'to': end, 'requestedDays': requested,
                        'presentDays': len(dates), 'missingDays': missing_days,
                        'dates': sorted(dates), 'complete': not missing_days}
    if missing_days:
        reasons.append('missing_days')
    declared = obj.get('coverage', {})
    if not isinstance(declared, dict):
        raise ValueError()
    if declared.get('complete') is not True:
        reasons.append('source_coverage_incomplete')
    keywords = obj.get('keywords', {})
    if not isinstance(keywords, dict):
        raise ValueError()
    word_records = []
    word_complete = False
    if 'keywords' in names:
        window = keywords.get('window')
        if isinstance(window, dict):
            ka, kb = _window(window, tz)
            meta['keyword_window'] = {'from': ka.isoformat(), 'to': kb.isoformat()}
            if (ka, kb) != (wanted_start, wanted_end):
                reasons.append('keyword_window_mismatch')
            observation = _stamp(keywords.get('observedAt'))
            if kb <= cutoff and observation <= cutoff and keywords.get('present') is True:
                rows = keywords.get('rows')
                if not isinstance(rows, list):
                    raise ValueError()
                words = set()
                for item in rows:
                    if not isinstance(item, dict):
                        raise ValueError()
                    word = item.get('query')
                    if not isinstance(word, str) or not word or word in words:
                        raise ValueError()
                    words.add(word)
                    # Queries are the explicit business data; no paths/notes/locators copied.
                    if '/' in word or '\\' in word or '@' in word or any(ord(c) < 32 for c in word):
                        reasons.append('keyword_sensitive_text_excluded')
                        continue
                    metrics = _metrics(item, _WORD_METRICS)
                    if any(item.get(key) is not None and metrics.get(key) is None for key in _WORD_METRICS):
                        reasons.append('keyword_metric_value_unmapped')
                    word_records.append({'store': store, 'sku': sku, 'word': word,
                                         'window_start': ka.isoformat(), 'window_end': kb.isoformat(),
                                         'observed_at': observation.isoformat(), 'source': 'ozondata',
                                         **metrics})
                stamps.append(observation)
                # rowCount is not proof of complete pagination or total keyword count.
                reasons.append('keyword_pagination_unverified')
                if keywords.get('rowCount') != len(rows):
                    reasons.append('keyword_row_count_mismatch')
            else:
                reasons.append('keyword_unavailable_or_future')
        else:
            reasons.append('keyword_window_unavailable')
    latest = max(stamps).isoformat() if stamps else None
    growth = {}
    for name in set(names):
        words = name == 'keywords'
        growth[name] = {'records': word_records if words else records,
                        'observed_at': latest, 'complete': word_complete if words else not missing_days and not reasons,
                        'provenance': 'ozondata:hash-pinned-local-read',
                        'pages': None, 'total': len(word_records if words else records),
                        'error': ';'.join(sorted(set(reasons))) or None}
    usable = any(env['records'] for env in growth.values())
    meta['status'] = ('partial' if reasons else 'ok') if usable else 'blocked'
    if not usable:
        reasons.append('history_unavailable')
    meta['missing_reasons'] = sorted(set(reasons))
    meta['collected_at'] = meta['observed_at']
    meta['data_observed_at'] = latest
    if latest is not None:
        meta['observed_at'] = latest
    if not usable:
        return {}, meta
    return {'products': [{'store': store, 'sku': sku}], 'growth': growth}, meta
