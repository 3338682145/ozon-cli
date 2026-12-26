"""Local raw logistics archives only; no transport, plugins or profit engine."""
import hashlib
import json
import os
import stat
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path

from .implementation import _base, _money, _scalar

MAX_BYTES = 20 * 1024 * 1024
ALLOWED = {'16', '17', '28', '29', '30', '32', '42', '43', '44'}


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out and out[key] != value:
            raise ValueError('conflicting duplicate JSON key')
        out[key] = value
    return out


def _read(opts, key):
    """Open every path component without following links, then bound actual reads."""
    path = Path(os.path.abspath(_scalar(opts, key, True)))
    # abspath normalizes dot components; no resolved symlinks are used.
    original = Path(_scalar(opts, key, True))
    if '..' in original.parts:
        raise ValueError('parent traversal not allowed')
    fd = None
    try:
        fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        leaf = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(leaf, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                raise ValueError('archive requires regular JSON file <=20MB')
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('archive exceeds 20MB')
        def reject(_):
            raise ValueError('non-finite JSON number')
        value = json.loads(raw.decode('utf-8-sig'), parse_float=str,
                           parse_constant=reject, object_pairs_hook=_pairs)
        return value, {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('cannot read regular non-linked ' + key + ' JSON archive') from exc
    finally:
        if fd is not None:
            os.close(fd)


def _id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or str(value) == '':
        raise ValueError('archive identifier must be nonempty string/integer')
    return str(value)


def _day(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError('noncanonical date')
        return parsed
    except (TypeError, ValueError) as exc:
        raise ValueError('archive dates require YYYY-MM-DD') from exc


def _amount(obj):
    if not isinstance(obj, dict) or obj.get('amount') is None or not obj.get('currency'):
        return None
    if not isinstance(obj['currency'], str):
        raise ValueError('invalid currency')
    return _money(obj['amount']), obj['currency']


def _q(value):
    return str(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)) if value is not None else None


def _range(values):
    return {'min': _q(min(values)), 'max': _q(max(values)), 'orders': len(values)} if values else None


def reconcile(opts, data):
    if _scalar(opts, 'archive_kind', True) != 'logistics':
        raise ValueError('unsupported archive-kind')
    if data or any(k in opts for k in ('live', 'fixture', 'source')):
        raise ValueError('logistics archive rejects live/fixture/source mixing')
    store = _scalar(opts, 'store', True)
    if _scalar(opts, 'archive_store', True) != store:
        raise ValueError('archive-store must match store declaration')
    # Raw archives have no observation evidence or product resolution metadata.
    if any(opts.get(k) is not None for k in ('as_of', 'product_id', 'batch', 'type', 'cursor', 'limit', 'max_pages')):
        raise ValueError('unsupported raw archive filter/history option')
    first, last = _day(_scalar(opts, 'from', True)), _day(_scalar(opts, 'to', True))
    if first > last:
        raise ValueError('reversed archive window')
    basis, bmeta = _read(opts, 'basis')
    statement, smeta = _read(opts, 'statement')
    if not isinstance(basis, list) or not isinstance(statement, dict):
        raise ValueError('basis must be raw daily array; statement must be posting map')
    seen, grouped = {}, defaultdict(list)
    excluded, explanations = Counter(), []
    duplicates = outside = 0
    for row in basis:
        if not isinstance(row, dict):
            raise ValueError('invalid accrual row')
        ref = _id(row.get('accrual_id'))
        if ref in seen:
            if seen[ref] != row:
                raise ValueError('conflicting accrual_id')
            duplicates += 1
            continue
        seen[ref] = row
        at = _day(row.get('date'))
        p = row.get('posting')
        if 'posting' not in row or (p is not None and not isinstance(p, dict)):
            raise ValueError('invalid posting structure')
        if p is not None:
            posting = _id(row.get('unit_number'))
            products = p.get('products')
            if not isinstance(products, list) or any(not isinstance(v, dict) for v in products):
                raise ValueError('invalid posting products')
            for product in products:
                _id(product.get('sku'))
        if not first <= at <= last:
            outside += 1
            continue
        if p is None:
            excluded['non_posting'] += 1
            continue
        for product in products:
            grouped[(posting, _id(product['sku']))].append(product)

    def exclude(posting, sku, reason, detail=None):
        excluded[reason] += 1
        explanations.append({'unit_number': posting, 'sku': sku, 'reason': reason, 'detail': detail})

    accepted = []
    with localcontext() as ctx:
        ctx.prec = 50
        for (posting, sku), rows in sorted(grouped.items()):
            if opts.get('posting') is not None and posting != _scalar(opts, 'posting'):
                continue
            order = statement.get(posting)
            if posting in statement and not isinstance(order, dict):
                raise ValueError('invalid statement posting')
            if order is None or order.get('status') != 'delivered':
                exclude(posting, sku, 'not_confirmed_delivered')
                continue
            products = order.get('products')
            if not isinstance(products, list) or any(not isinstance(p, dict) for p in products):
                raise ValueError('invalid statement products')
            if len(products) != 1:
                exclude(posting, sku, 'mixed_sku')
                continue
            product = products[0]
            quantity = product.get('quantity')
            if (product.get('sku') is None or _id(product['sku']) != sku
                    or isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0):
                exclude(posting, sku, 'quantity_mismatch')
                continue
            if len(rows) != 1:
                exclude(posting, sku, 'multiple_accruals')
                continue
            if product.get('offer_id') is None:
                exclude(posting, sku, 'missing_values', 'offer_id unavailable')
                continue
            offer = _id(product['offer_id'])
            if any(opts.get(k) is not None and _scalar(opts, k) != value
                   for k, value in (('sku', sku), ('offer_id', offer))):
                continue
            p = rows[0]
            commission, delivery = p.get('commission'), p.get('delivery')
            sale = _amount(commission.get('sale_amount')) if isinstance(commission, dict) else None
            total = _amount(delivery.get('total_accrued')) if isinstance(delivery, dict) else None
            if sale is None or total is None:
                missing = [name for name, value in (('sale_amount', sale), ('total_accrued', total))
                           if value is None]
                exclude(posting, sku, 'not_forward_sale', {'missing_fields': missing})
                continue
            if sale[0] <= 0 or total[0] >= 0:
                exclude(posting, sku, 'not_forward_sale')
                continue
            if sale[1] != total[1]:
                exclude(posting, sku, 'currency_mismatch')
                continue
            services = delivery.get('services')
            if not isinstance(services, list):
                exclude(posting, sku, 'missing_values', 'services unavailable')
                continue
            if any(not isinstance(s, dict) for s in services):
                raise ValueError('invalid service row')
            if any(s.get('type_id') is None for s in services):
                exclude(posting, sku, 'missing_values', 'service type_id unavailable')
                continue
            if any(str(s.get('type_id')) not in ALLOWED for s in services):
                exclude(posting, sku, 'other_services')
                continue
            amounts = [_amount(s.get('accrued')) for s in services]
            if any(a is None for a in amounts):
                exclude(posting, sku, 'missing_values', 'service amount/currency unavailable')
                continue
            if any(a[1] != total[1] for a in amounts):
                exclude(posting, sku, 'currency_mismatch')
                continue
            if abs(sum((a[0] for a in amounts), Decimal(0)) - total[0]) > Decimal('.02'):
                exclude(posting, sku, 'service_sum_mismatch')
                continue
            if opts.get('currency') is not None and total[1] != _scalar(opts, 'currency'):
                continue
            fees = defaultdict(Decimal)
            for service, amount in zip(services, amounts):
                fees[str(service['type_id'])] -= amount[0]
            accepted.append((offer, sku, total[1], quantity, -total[0], dict(fees)))
        buckets = defaultdict(list)
        for record in accepted:
            buckets[record[:3]].append(record)
        summary = []
        for (offer, sku, currency), records in sorted(buckets.items()):
            units = sum(r[3] for r in records)
            single = [r for r in records if r[3] == 1]
            values = sorted(r[4] for r in single)
            n = len(values)
            median = (values[(n-1)//2] + values[n//2]) / 2 if n else None
            result = {'offer_id': offer, 'sku': sku, 'currency': currency,
                      'orders': len(records), 'units': units,
                      'weighted_mean': _q(sum((r[4] for r in records), Decimal(0)) / units),
                      'min_unit': _q(min(r[4]/r[3] for r in records)),
                      'max_unit': _q(max(r[4]/r[3] for r in records)),
                      'single_orders': n, 'single_mean': _q(sum(values)/n) if n else None,
                      'single_median': _q(median), 'single_p80': _q(values[(4*n+4)//5-1]) if n else None}
            for name, types in (('logistic', {'32'}), ('dropoff', {'16', '17', '42'}),
                                ('last', {'28', '29', '30'})):
                # Absent service groups are unknown, not zero-paid observations.
                fees = [sum((v for k, v in r[5].items() if k in types), Decimal(0))
                        for r in single if types.intersection(r[5])]
                result['single_' + name + '_range'] = _range(fees)
            summary.append(result)
    out = _base(opts)
    out.update(status='partial', summary=summary, excluded=dict(excluded), exclusions=explanations,
               completeness='unproven', observed_at=None, net_profit_confirmed=False,
               source={'kind': 'local_logistics_archive', 'platform_verified': False,
                       'store_declaration': store, 'store_credentials_verified': False},
               sources={'basis': dict(bmeta, rows=len(basis), unique_accruals=len(seen)),
                        'statement': dict(smeta, postings=len(statement))},
               exact_duplicates_removed=duplicates, outside_window=outside,
               included_orders=len(accepted), writes_performed=0,
               missing_reasons=['archive_completeness_unproven', 'store_ownership_declared_only'],
               limitations=['Logistics fee sample, not profit or complete reconciliation.',
                            'Raw daily dates use inclusive archive dates; no observation history.',
                            'Missing service groups are unknown, not evidence of charged fees.',
                            'No accrual product quantity exists: statement quantity is denominator; no inferred quantity.',
                            'Currencies are never combined; amounts rounded HALF_UP to 2 places.',
                            'Exclusion counts are (unit_number, sku) group-level first applicable reason; non_posting counts unique in-window accruals with posting null; statement-only postings not sampled.'])
    return out
