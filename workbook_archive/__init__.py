"""Local cockpit.v3 workbook export adapter. No transport or credentials."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_BYTES = 20_000_000
SHOP_FIELDS = ('platformOrderedUnits', 'platformSessions', 'platformCart',
               'platformAmountRub', 'fakeAmountRub', 'realAmountRub',
               'sessionToCart', 'postingUnits', 'fakeUnits', 'realUnits',
               'sessionToRealOrder')
SKU_FIELDS = ('cart', 'impressions', 'orders', 'realOrders', 'realRevenue',
              'revenue', 'sessions')


def _one(options, key, required=False):
    value = options.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(key + ': 必须为非空单值字符串')
    return value


def _id(value, label):
    if not isinstance(value, str) or not re.fullmatch(r'[\w. -]{1,200}', value) or value in ('.', '..'):
        raise ValueError(label + ': 无效字符串标识')
    return value


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('日期必须为 YYYY-MM-DD')
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError('无效日期') from None


def _stamp(value):
    if not isinstance(value, str) or 'T' not in value:
        raise ValueError('观测时间必须为带时区的ISO时间')
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.utcoffset() is None:
            raise ValueError()
        return stamp
    except ValueError:
        raise ValueError('观测时间必须为带时区的ISO时间') from None


def _pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('JSON 存在重复键')
        obj[key] = value
    return obj


def _read(path_string):
    path = Path(path_string)
    try:
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError('snapshot 禁止符号链接')
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('snapshot 必须为至多20MB的普通JSON文件')
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or not stat.S_ISREG(opened.st_mode):
                raise ValueError('snapshot 文件发生变化或非普通文件')
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('snapshot 超过20MB')
        def invalid_constant(_):
            raise ValueError('JSON 禁止非有限数')
        obj = json.loads(raw.decode('utf-8'), parse_float=str,
                         parse_constant=invalid_constant, object_pairs_hook=_pairs)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('snapshot 不可读取或不是有效JSON') from None
    if not isinstance(obj, dict):
        raise ValueError('snapshot 根节点必须为对象')
    return obj, hashlib.sha256(raw).hexdigest()


def _numeric(value, label):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(label + ': 必须是有限数值或null')
    # Do not accept arbitrary strings, URLs, formulae or paths as metrics.
    if isinstance(value, str) and not re.fullmatch(r'-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', value):
        raise ValueError(label + ': 无效数值')
    try:
        if not Decimal(value).is_finite():
            raise ValueError()
    except (InvalidOperation, ValueError):
        raise ValueError(label + ': 非有限数值') from None
    return value


def adapt(command, merged):
    """Return a sanitized growth data dict, never a CLI result or a request.

    Only ops daily/weekly with explicit archive_kind=workbook are accepted.
    Floats are decoded as exact decimal strings; original metric names survive.
    """
    if command not in ('ops daily', 'ops weekly') or merged.get('archive_kind') != 'workbook':
        raise ValueError('workbook 仅支持 ops daily/weekly')
    if any(k in merged for k in ('fixture', 'input', 'live', 'collect')):
        raise ValueError('workbook 禁止混合其他数据来源')
    store = _id(_one(merged, 'store', True), 'store')
    archive_store = _one(merged, 'archive_store')
    if archive_store is not None and archive_store != store:
        raise ValueError('archive_store 与 store 不匹配')
    obj, digest = _read(_one(merged, 'snapshot', True))
    if obj.get('schema') != 'cockpit.v3':
        raise ValueError('仅支持 cockpit.v3 完整导出')
    if not isinstance(obj.get('store'), dict) or obj['store'].get('code') != store:
        raise ValueError('快照 store.code 与 store 不匹配')
    tz_name = obj.get('timezone')
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise ValueError('快照缺少有效 IANA timezone') from None
    if _one(merged, 'tz') not in (None, tz_name):
        raise ValueError('业务时区必须等于快照 timezone')
    # growth defaults to UTC; require an explicit matching timezone to avoid
    # adapter/domain disagreement about day boundaries and historical cutoffs.
    if merged.get('tz') is None:
        raise ValueError('workbook 必须显式提供与快照一致的 tz')
    observed = obj.get('exportedAt')
    exported = _stamp(observed)
    override = _one(merged, 'observed_at')
    if override is not None and _stamp(override) != exported:
        raise ValueError('observed_at 不得覆盖 exportedAt')
    start = _day(_one(merged, 'from', True))
    end = _day(_one(merged, 'to', True))
    if start > end or end == date.max:
        raise ValueError('无效日期窗口')
    as_of_text = _one(merged, 'as_of')
    as_of = _stamp(as_of_text) if as_of_text else None
    cov = obj.get('coverage')
    if not isinstance(cov, dict):
        raise ValueError('完整导出必须包含 coverage 对象')
    gaps = set()
    coverage = {}
    for key in ('dateFrom', 'dateTo', 'latestClosedBusinessDate'):
        value = cov.get(key)
        if value is None:
            gaps.add('coverage_' + key + '_missing')
        else:
            _day(value)
            coverage[key] = value
    for key in ('closedDays', 'skuCount'):
        value = cov.get(key)
        if value is None:
            gaps.add('coverage_' + key + '_missing')
        elif isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            coverage[key] = value
        elif key == 'closedDays' and isinstance(value, list):
            if len(set(_day(v) for v in value)) != len(value):
                raise ValueError('coverage.closedDays 日期重复')
            coverage[key] = list(value)
        else:
            raise ValueError('coverage.' + key + ': 无效原始分母')
    if 'dateFrom' in coverage and 'dateTo' in coverage:
        if _day(coverage['dateFrom']) > _day(coverage['dateTo']):
            raise ValueError('coverage 日期逆序')
        if start < _day(coverage['dateFrom']) or end > _day(coverage['dateTo']):
            gaps.add('requested_window_outside_coverage')
    else:
        gaps.add('coverage_window_unverified')
    inventory = obj.get('skus')
    if not isinstance(inventory, list):
        raise ValueError('完整导出必须包含 skus 列表')
    products = []
    seen = set()
    for item in inventory:
        if not isinstance(item, dict):
            raise ValueError('skus 元素必须是对象')
        sku = _id(item.get('sku'), 'sku')
        if sku in seen:
            raise ValueError('skus 存在重复SKU')
        seen.add(sku)
        product = {'store': store, 'sku': sku}
        for source, target in (('offer', 'offer_id'), ('productId', 'product_id')):
            if item.get(source) is not None:
                product[target] = _id(item[source], source)
        products.append(product)
    if coverage.get('skuCount') != len(products):
        gaps.add('sku_count_unverified')
    selected = _one(merged, 'sku')
    if selected is None and any(merged.get(k) is not None for k in ('offer_id', 'product_id')):
        raise ValueError('单品归档必须显式提供 sku；禁止以其他标识退化为全店')
    if selected is not None:
        _id(selected, 'sku')
        if selected not in seen:
            raise ValueError('所选SKU不在本店快照中')
        product = next(p for p in products if p['sku'] == selected)
        for key in ('offer_id', 'product_id'):
            wanted = _one(merged, key)
            if wanted is not None and product.get(key) != wanted:
                raise ValueError('SKU与其他标识不匹配')
        workbook = obj.get('workbook')
        days = workbook.get('skuDays') if isinstance(workbook, dict) else None
        if not isinstance(days, dict):
            raise ValueError('缺少 workbook.skuDays 对象')
        rows = days.get(selected)
        fields = SKU_FIELDS
        origin = 'workbook.skuDays'
    else:
        net = obj.get('netOrders')
        rows = net.get('days') if isinstance(net, dict) else None
        fields = SHOP_FIELDS
        origin = 'netOrders.days'
    if rows is None:
        rows = []
        gaps.add('selected_source_unavailable')
    if not isinstance(rows, list):
        raise ValueError('日数据必须是列表')
    records = []
    dates = set()
    visible = set()
    for original in rows:
        if not isinstance(original, dict):
            raise ValueError('日数据元素必须是对象')
        day = _day(original.get('date'))
        if day == date.max or day in dates:
            raise ValueError('日数据日期重复或无效')
        dates.add(day)
        if not start <= day <= end:
            continue
        if as_of and (exported > as_of or datetime.combine(day + timedelta(days=1), time(), tz) > as_of):
            gaps.add('history_unavailable')
            continue
        if ('dateFrom' in coverage and day < _day(coverage['dateFrom'])) or ('dateTo' in coverage and day > _day(coverage['dateTo'])):
            gaps.add('record_outside_declared_coverage')
        if 'latestClosedBusinessDate' not in coverage or day > _day(coverage['latestClosedBusinessDate']):
            gaps.add('business_day_not_verified_closed')
        if isinstance(coverage.get('closedDays'), list) and day.isoformat() not in coverage['closedDays']:
            gaps.add('business_day_not_verified_closed')
        rec = {'store': store, 'date': day.isoformat(), 'observed_at': observed,
               'scope': 'sku' if selected is not None else 'shop'}
        if selected is not None:
            rec.update(product)
        for key in fields:
            if key in original:
                rec[key] = _numeric(original[key], key)
            if original.get(key) is None:
                gaps.add('metric_missing:' + key)
        if selected is None:
            for key in ('amountStatus', 'status', 'reason'):
                if key in original:
                    value = original[key]
                    if value is None or (isinstance(value, str) and re.fullmatch(r'[\w .:;,-]{0,160}', value)):
                        rec[key] = value
                    else:
                        gaps.add('unsafe_text_omitted:' + key)
            for key in ('amountStatus', 'status'):
                if isinstance(original.get(key), str) and original[key].lower() in (
                        'partial', 'incomplete', 'failed', 'error', 'pending', 'unknown', 'missing'):
                    gaps.add('source_status_not_complete:' + key)
        records.append(rec)
        visible.add(day)
    # Store row counts can be checked against the original closed-day denominator;
    # SKU activity rows must never be treated as a replacement store denominator.
    if selected is None and isinstance(coverage.get('closedDays'), int) and coverage['closedDays'] != len(dates):
        gaps.add('closed_days_count_mismatch')
    expected = (end - start).days + 1
    if len(visible) != expected:
        gaps.add('missing_days')
    if not records:
        gaps.add('archive_no_matching_records')
        if as_of:
            gaps.add('history_unavailable')
    provenance = {'archive_kind': 'workbook', 'schema': 'cockpit.v3',
                  'sha256': digest, 'source': origin, 'timezone': tz_name,
                  'observed_at': observed, 'original_denominators': coverage,
                  'raw_row_count': len(rows), 'visible_days': len(visible),
                  'expected_days': expected, 'missing_reasons': sorted(gaps),
                  'metric_policy': 'original_fields; no_totals_or_zero_fill; RUB amounts unchanged; decimal tokens as strings',
                  'platform_verified': False}
    envelope = {'records': records, 'observed_at': observed, 'complete': not gaps,
                'provenance': provenance, 'pages': 1, 'total': len(rows)}
    if gaps:
        envelope['error'] = ';'.join(sorted(gaps))
    return {'products': products, 'growth': {'ops_metrics': envelope}}


__all__ = ['adapt']
