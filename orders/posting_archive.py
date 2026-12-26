"""Bounded local legacy posting-detail replay; no transport or raw output."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .implementation import scalar, stamp

MAX_BYTES = 20 * 1024 * 1024


def _read(name, *, allow_array=False):
    # Reject symlinks in the path as well as at the final component. O_NOFOLLOW
    # additionally closes the final-component check/open race on supported hosts.
    path = Path(name).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('snapshot: 不允许符号链接')
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('snapshot: 必须为不超过20MB的本地普通JSON文件')
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            blob = stream.read(MAX_BYTES + 1)
        if len(blob) > MAX_BYTES:
            raise ValueError('snapshot: 文件超过20MB')
    except OSError:
        raise ValueError('snapshot: 无法读取本地普通JSON文件') from None
    finally:
        if fd is not None:
            os.close(fd)

    def reject_constant(_):
        raise ValueError('snapshot: 非标准JSON数值')

    def object_pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError('snapshot: JSON对象含重复键')
            obj[key] = value
        return obj

    try:
        raw = json.loads(blob.decode('utf-8-sig'), parse_float=str,
                         parse_constant=reject_constant, object_pairs_hook=object_pairs)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError('snapshot: 无效普通JSON') from None
    if not isinstance(raw, dict) and not (allow_array and isinstance(raw, list)):
        raise ValueError('snapshot: 顶层必须为对象')
    return raw, hashlib.sha256(blob).hexdigest()


def _utc_window(raw):
    win = raw.get('window')
    if not isinstance(win, dict) or not all(isinstance(win.get(k), str) for k in ('start', 'end')):
        raise ValueError('snapshot: 缺少原始UTC窗口')
    times = []
    for key in ('start', 'end'):
        text = win[key]
        if 'T' not in text:
            raise ValueError('snapshot: 窗口必须为UTC ISO时间')
        value = stamp(text)
        if value.utcoffset() != timedelta(0):
            raise ValueError('snapshot: 窗口必须为UTC')
        times.append(value)
    if times[1] <= times[0]:
        raise ValueError('snapshot: 原始窗口倒置或为空')
    return {k: win[k] for k in ('start', 'end')}


def _event(raw, posting, index, gaps):
    # Only typed accounting facts: no arbitrary nested objects or source text.
    from order_reads.seller_orders_v2 import _id
    if not isinstance(raw, dict):
        gaps.append('accrual_row_invalid')
        return None
    sku = _id(raw.get('sku'))
    if sku is None:
        gaps.append('accrual_sku_missing')
    out = {'posting': posting, 'sku': sku, 'source_index': index}
    type_id = raw.get('type_id')
    if (type(type_id) is int and type_id >= 0) or (isinstance(type_id, str) and re.fullmatch(r'[A-Za-z0-9_:-]{1,128}', type_id)):
        out['type_id'] = type_id
    else:
        gaps.append('accrual_type_unknown')
    accrued = raw.get('accrued')
    if isinstance(accrued, dict):
        amount, currency = accrued.get('amount'), accrued.get('currency')
        if (type(amount) is int or isinstance(amount, str)) and re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+)?', str(amount)):
            # Decimal is used only for validation. Preserve sign, scale and value.
            if Decimal(amount).is_finite():
                out['accrued'] = {'amount': amount}
        if isinstance(currency, str) and re.fullmatch(r'[A-Z]{3}', currency):
            out.setdefault('accrued', {})['currency'] = currency
    if not isinstance(out.get('accrued'), dict) or set(out['accrued']) != {'amount', 'currency'}:
        gaps.append('accrual_amount_or_currency_unknown')
    when = raw.get('accrual_date')
    try:
        if not isinstance(when, str):
            raise ValueError()
        if 'T' in when:
            stamp(when)
        elif date.fromisoformat(when).isoformat() != when:
            raise ValueError()
        out['accrual_date'] = when  # do not replace with observation time
    except ValueError:
        gaps.append('accrual_date_unknown')
    q = raw.get('quantity')
    if type(q) is int or (isinstance(q, str) and re.fullmatch(r'[+-]?[0-9]{1,64}', q)):
        out['quantity'] = q
    else:
        out['quantity'] = None
        gaps.append('accrual_quantity_unknown')
    return out


def load(command, options, row, data):
    if command not in {'order list', 'order export'}:
        raise ValueError('posting-detail 回放仅支持 order list/export')
    o = {**options, **row}
    if any(k in o for k in ('archive_store', 'basis', 'pad_days', 'statement')):
        raise ValueError('posting-detail 不支持 posting-window 专用参数')
    if scalar(o, 'archive_kind', True) != 'posting-detail':
        raise ValueError('archive_kind 仅支持 posting-detail')
    name = scalar(o, 'snapshot', True)
    store = scalar(o, 'store', True)
    # Reject even explicitly supplied empty fixture/input or overridden controls.
    forbidden = ('live', 'fixture', 'input', 'source', 'apply', 'simulate', 'confirm_stdin', 'plan')
    if data or any(k in src for src in (options, row) for k in forbidden):
        raise ValueError('snapshot 禁止混合live/fixture/input/source或执行参数')
    if 'store' in options and options['store'] != store:
        raise ValueError('snapshot 禁止跨店或多店')
    for key in ('archive_kind', 'snapshot'):
        if key in options and key in row and options[key] != row[key]:
            raise ValueError('snapshot 来源参数不可由行覆盖')
    raw, digest = _read(name)
    if not isinstance(raw.get('store'), str) or raw['store'] != store:
        raise ValueError('snapshot 店铺不匹配')
    # Even ignored nested store claims must never turn into cross-store rows.
    def check_stores(value):
        if isinstance(value, dict):
            if 'store' in value and value['store'] != store:
                raise ValueError('snapshot 内部店铺不匹配')
            for child in value.values():
                check_stores(child)
        elif isinstance(value, list):
            for child in value:
                check_stores(child)
    try:
        check_stores(raw)
    except RecursionError:
        raise ValueError('snapshot 嵌套过深') from None
    original_window = _utc_window(raw)
    from order_reads.seller_orders_v2 import _posting, _id
    archive_sku = _id(raw.get('sku'))
    if archive_sku is None:
        raise ValueError('snapshot: sku 必须为数字或非空字符串')
    postings = raw.get('postings')
    if not isinstance(postings, list) or any(not isinstance(p, dict) for p in postings):
        raise ValueError('snapshot: postings 必须为对象列表')
    gaps = ['pages_incomplete', 'observation_unknown', 'archive_window_date_field_unverified']
    if o.get('as_of'):
        gaps.append('history_unavailable')
    records, by_posting = [], {}
    for p in postings:
        scheme = p.get('_schema')
        if scheme not in {'fbs', 'fbo'}:
            raise ValueError('snapshot: _schema 仅支持fbs/fbo')
        projected = _posting(p, store, scheme, gaps)
        if projected is not None:
            records.append(projected)
            by_posting.setdefault(projected['posting'], []).append(projected)
    accruals = raw.get('accruals')
    if not isinstance(accruals, list):
        gaps.append('accrual_evidence_missing')
        accruals = []
    for group_index, group in enumerate(accruals):
        if not isinstance(group, dict):
            gaps.append('accrual_group_invalid')
            continue
        posting = _id(group.get('posting_number'))
        events = group.get('accruals')
        if not posting or not isinstance(events, list):
            gaps.append('accrual_group_invalid')
            continue
        targets = by_posting.get(posting, [])
        if len(targets) != 1:
            # Never multiply an event across duplicate postings/channels.
            gaps.append('accrual_posting_ambiguous_or_missing')
            continue
        target = targets[0]
        for event_index, event in enumerate(events):
            value = _event(event, posting, [group_index, event_index], gaps)
            if value is None:
                continue
            lines = [line for line in target['items'] if value['sku'] is not None and line.get('sku') == value['sku']]
            if len(lines) != 1:
                gaps.append('accrual_product_line_ambiguous_or_missing')
                # A unique posting is evidence of posting ownership only, never
                # of product ownership, even when it has just one item. Keep
                # the whitelist projection and original source index separately;
                # do not infer SKU, quantity, line_id or an allocation.
                target.setdefault('unallocated_accruals', []).append(value)
                continue
            if lines[0].get('line_id'):
                value['line_id'] = lines[0]['line_id']
            target.setdefault('accruals', []).append(value)
    for record in records:
        if 'accruals' not in record:
            gaps.append('posting_accrual_evidence_missing')
    metadata = {'source': 'local_archive:posting-detail', 'origin': 'local_archive',
                'sha256': digest, 'original_window': original_window,
                'archive_sku': archive_sku, 'observed_at': None, 'complete': False,
                'platform_verified': False, 'accounting_basis': 'source events only; no aggregation or net profit',
                'source_posting_count': len(postings)}
    local_data = {'orders': {'source': metadata['source'], 'records': records,
                             'complete': False, 'observed_at': None}}
    return local_data, metadata, sorted(set(gaps))
