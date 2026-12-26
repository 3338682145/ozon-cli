"""Fixed Seller SKU inspection bridge; no transport, retries or fallback."""
from copy import deepcopy
from datetime import datetime, timezone
import importlib

COMMAND_SET = frozenset({'inspect sku'})
_ALLOWED = {'live', 'store', 'sku', 'include', 'row_id', 'input', 'out',
            'format', 'state_dir', 'help'}


def validate(options, row):
    merged = {**options, **row}
    if set(merged) - _ALLOWED:
        raise ValueError('inspect sku live 不支持这些参数: ' + ', '.join(sorted(set(merged) - _ALLOWED)))
    if merged.get('live') != 'seller':
        raise ValueError('inspect sku live 仅支持 seller')
    for key in ('store', 'sku'):
        value = merged.get(key)
        if (not isinstance(value, str) or not value.strip() or len(value) > 256
                or any(ord(c) < 32 for c in value)):
            raise ValueError('inspect sku live 必须显式单店单 SKU')
    if not merged['sku'].isascii() or not merged['sku'].isdigit():
        raise ValueError('sku 必须为十进制字符串，保留前导零')
    values = merged.get('include')
    values = values if isinstance(values, list) else [values]
    if not values or any(not isinstance(v, str) for v in values):
        raise ValueError('include 必须显式选择 products,prices,stocks')
    tokens = [n.strip() for v in values for n in v.split(',')]
    if not tokens or any(n not in {'products', 'prices', 'stocks'} for n in tokens):
        raise ValueError('live inspect 仅支持 products,prices,stocks')
    return list(dict.fromkeys(tokens))


def collect(command, options, row):
    if command != 'inspect sku':
        raise ValueError('unsupported inspection route')
    names = validate(options, row)
    fields = ','.join(['base'] + [n for n in ('prices', 'stocks') if n in names])
    query = {'live': 'seller', 'store': row['store'], 'sku': row['sku'], 'fields': fields}
    # Exactly one adapter invocation. Base is required to associate dependent facts.
    raw, meta = importlib.import_module('readonly_mcp').collect('product show', dict(query), dict(query))
    if not isinstance(raw, dict) or not isinstance(meta, dict):
        raise ValueError('invalid inspection adapter contract')
    from .cli import _stamp
    observed = meta.get('observed_at')
    if _stamp(observed) > datetime.now(timezone.utc):
        raise ValueError('future observation')
    products = raw.get('products', [])
    if not isinstance(products, list):
        raise ValueError('invalid products')
    matches = [p for p in products if isinstance(p, dict)
               and p.get('store') == row['store'] and p.get('sku') == row['sku']
               and isinstance(p.get('product_id'), str) and p['product_id']]
    product = matches[0] if len(matches) == 1 and len(products) == 1 else None
    sources = raw.get('sources', {})
    if not isinstance(sources, dict):
        raise ValueError('invalid source metadata')
    reasons = list(meta.get('missing_reasons', []))
    if any(not isinstance(r, str) for r in reasons):
        raise ValueError('invalid missing reasons')
    data = {'snapshots': {}}
    for name in names:
        key = 'base' if name == 'products' else name
        info = deepcopy(sources.get(key, {}))
        if not isinstance(info, dict):
            raise ValueError('invalid source metadata')
        source_reasons = [r for r in reasons if r.startswith(key + ':')]
        rows = []
        candidates = [product] if name == 'products' and product else raw.get(name, []) if product else []
        if not isinstance(candidates, list):
            raise ValueError('invalid source rows')
        for record in candidates:
            if (not isinstance(record, dict) or not product or
                    any(record.get(k) != product.get(k) for k in ('store', 'sku', 'product_id', 'offer_id'))):
                source_reasons.append('unassociated_source_record')
                continue
            clean = deepcopy(record)
            stamp = clean.get('observed_at', info.get('observed_at', observed))
            if _stamp(stamp) > datetime.now(timezone.utc):
                source_reasons.append('future_observation_rejected')
                continue
            clean.update(observed_at=stamp, source=deepcopy(info))
            rows.append(clean)
        if not rows:
            source_reasons.append('requested_sku_source_unavailable')
        if info.get('status') != 'ok':
            source_reasons.append('source_incomplete')
        complete = not source_reasons
        env = {'rows': rows, 'complete': complete, 'observed_at': info.get('observed_at', observed),
               'pages_fetched': info.get('pages', 0), 'total': len(rows),
               'total_basis': 'requested_sku_source_records_only',
               'coverage': {'scope': 'requested_sku_only', 'store': row['store'], 'sku': row['sku'],
                            'source': info, 'missing_reasons': list(dict.fromkeys(source_reasons)),
                            'proves_frontend_price': False, 'proves_warehouse_sellability': False}}
        if source_reasons:
            env['error'] = ';'.join(dict.fromkeys(source_reasons))
        if name == 'products':
            data['products'] = env
        else:
            data['snapshots'][name] = env
        reasons.extend(name + ':' + r for r in source_reasons)
    reasons = list(dict.fromkeys(reasons))
    status = 'partial' if reasons or meta.get('status') != 'ok' else 'ok'
    return data, {'source': 'seller', 'status': status, 'observed_at': observed,
                  'missing_reasons': reasons, 'sources': deepcopy(sources),
                  'scope': 'requested_sku_source_records_only', 'collector_invocations': 1}
