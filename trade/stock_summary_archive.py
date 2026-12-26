"""Bounded offline reader for legacy 284 stock summaries."""
import json
import os
import stat
from decimal import Decimal


MAX_BYTES = 8 * 1024 * 1024
COUNTS = ('fbs_present', 'fbo_present', 'fbs_reserved', 'fbo_reserved')


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(field + ' 必须为非空字符串')
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('归档 JSON 存在重复键')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError('归档 JSON 非有限数值')


def _load(path):
    path = _text(path, 'snapshot')
    # Walk descriptors so neither parents nor the leaf can follow symbolic links.
    parts = path.split('/')
    if '..' in parts:
        raise ValueError('snapshot 禁止父目录跳转')
    parts = [part for part in parts if part not in ('', '.')]
    if not parts:
        raise ValueError('snapshot 必须为普通文件')
    directory = None
    fd = None
    try:
        directory = os.open('/' if path.startswith('/') else '.',
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in parts[:-1]:
            following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
            os.close(directory)
            directory = following
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('snapshot 仅限无链接的普通文件')
        if info.st_size > MAX_BYTES:
            raise ValueError('snapshot 超过 8 MiB')
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('snapshot 超过 8 MiB')
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique,
                          parse_float=Decimal, parse_constant=_reject_constant)
    except (OSError, UnicodeError, RecursionError, ValueError) as exc:
        raise ValueError('snapshot 无效、非普通文件、链接或 JSON 结构错误') from exc
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)


def _count(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(field + ' 须为非负 JSON 整数；不补零')
    return value


def read_summary(command, options, row, data):
    merged = {**options, **row}
    allowed = {'store', 'archive_kind', 'archive_store', 'snapshot',
               'row_id', 'format', 'out', 'state_dir', 'help'}
    if command != 'stock show' or merged.get('archive_kind') != 'stock-summary':
        raise ValueError('归档仅支持 stock show --archive-kind stock-summary')
    if data or set(merged) - allowed:
        raise ValueError('归档禁止 live、fixture、输入文件、执行参数及未消费筛选混用')
    store = _text(merged.get('store'), 'store')
    archive_store = _text(merged.get('archive_store'), 'archive-store')
    # Attribution declarations must be explicit CLI authority, not input rows.
    for key in ('store', 'archive_store', 'archive_kind', 'snapshot'):
        if key not in options or options[key] != merged.get(key):
            raise ValueError('归档来源及同店声明必须显式来自命令行且与行一致')
    archive = _load(merged.get('snapshot'))
    if not isinstance(archive, dict) or not isinstance(archive.get('items'), list):
        raise ValueError('归档须为含 items 数组的对象')
    if _text(archive.get('store_name'), '归档 store_name') != archive_store:
        raise ValueError('archive-store 必须与归档 store_name 精确相等')
    declared = _count(archive.get('total_lingerie_skus'), 'total_lingerie_skus')
    records, offers, products, styles = [], set(), set(), {}
    totals = {key: 0 for key in COUNTS}
    for item in archive['items']:
        if not isinstance(item, dict):
            raise ValueError('items 元素须为对象')
        offer = _text(item.get('offer_id'), 'offer_id')
        product = _count(item.get('product_id'), 'product_id')
        if product == 0 or offer in offers or product in products:
            raise ValueError('归档商品身份重复或无效')
        offers.add(offer)
        products.add(product)
        record = {'offer_id': offer, 'product_id': product}
        for key in COUNTS:
            record[key] = _count(item.get(key), key)
            totals[key] += record[key]
        price = item.get('price')
        if type(price) not in (int, Decimal) or price < 0 or (isinstance(price, Decimal) and not price.is_finite()):
            raise ValueError('price 须为非负有限 JSON 数值')
        record['price'] = str(price)
        record['currency'] = _text(item.get('currency'), 'currency')
        records.append(record)
        segments = offer.split('-')
        style = segments[1] if len(segments) > 1 and segments[1] else 'other'
        group = styles.setdefault(style, {'variants': 0, **{key: 0 for key in COUNTS}})
        group['variants'] += 1
        for key in COUNTS:
            group[key] += record[key]
    missing = ['store_ownership_unverified', 'source_completeness_unverified']
    if declared != len(records):
        missing.append('declared_variant_count_mismatch')
    return {'status': 'partial', 'store': store,
            'source': {'kind': 'stock_summary_archive', 'platform_verified': False},
            'same_store_declared': True, 'ownership_verified': False, 'complete': False,
            'records': sorted(records, key=lambda value: value['offer_id']),
            'totals': totals,
            'by_style': {key: styles[key] for key in sorted(styles)},
            'variants': len(records), 'missing_reasons': missing,
            'inventory_note': 'present 为现存，reserved 为预留；不推算可售，不跨币种汇总金额'}
