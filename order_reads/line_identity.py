"""Local posting-line correlation only; never a receipt or platform identifier."""
import json


def quantity(value):
    return value if type(value) is int and 0 < value <= 1000000 else None


def local_key(store, scheme, posting, sku):
    return 'local:posting-sku:' + json.dumps([store, scheme, posting, sku], ensure_ascii=True, separators=(',', ':'))


def identify_posting(record, gaps):
    lines = record['items']
    counts = {}
    for line in lines:
        sku = line.get('sku')
        if sku:
            counts[sku] = counts.get(sku, 0) + 1
    for line in lines:
        if line.get('line_id'):
            line.update(line_identity_source='platform:line_id', line_identity_derived=False)
        elif (line.get('sku') and counts[line['sku']] == 1 and line.get('offer_id')
              and quantity(line.get('quantity')) is not None):
            line.update(line_id=local_key(record['store'], record['scheme'], record['posting'], line['sku']),
                        line_identity_source='local:posting+sku', line_identity_derived=True)
        else:
            gaps.append('line_identity_unavailable')


def enrich_returns(records, store, seller_read, adapter_error, operations, gaps):
    """At most 20 unique same-store/channel gets, no retries or raw output."""
    cache = {}
    attempted = 0
    for record in records:
        if record.get('line_id'):
            continue
        scheme, posting = record.get('scheme'), record.get('posting')
        if scheme not in {'fbo', 'fbs'} or not posting:
            gaps.append('posting_line_lookup_identity_missing')
            continue
        key = (scheme, posting)
        if key not in cache:
            if attempted >= 20:
                gaps.append('posting_line_lookup_limit')
                continue
            attempted += 1
            cache[key] = None
            try:
                response = seller_read(store, operations[scheme + '_get'], {'posting_number': posting})
            except adapter_error:
                gaps.append('posting_line_lookup_failed')
                continue
            payload = response.get('result', response) if isinstance(response, dict) else None
            if not isinstance(payload, dict) or payload.get('posting_number') != posting:
                gaps.append('posting_line_response_identity_mismatch')
                continue
            products = payload.get('products')
            if not isinstance(products, list) or any(not isinstance(x, dict) for x in products):
                gaps.append('posting_line_evidence_unavailable')
                continue
            # Normalize via the same positive projection/algorithm as order reads.
            from .seller_orders_v2 import _posting
            local_gaps = []
            projected = _posting(payload, store, scheme, local_gaps)
            cache[key] = projected['items']
        lines = cache[key]
        if lines is None:
            continue
        matches = [line for line in lines if line.get('sku') == record.get('sku') and record.get('sku')]
        if len(matches) != 1:
            gaps.append('posting_line_ambiguous_or_missing')
            continue
        line = matches[0]
        rq, pq = quantity(record.get('quantity')), quantity(line.get('quantity'))
        if (not record.get('offer_id') or record['offer_id'] != line.get('offer_id')
                or rq is None or pq is None or rq > pq or not line.get('line_id')
                or (record.get('product_id') and line.get('product_id')
                    and record['product_id'] != line['product_id'])):
            gaps.append('posting_line_evidence_conflict_or_missing')
            continue
        for field in ('line_id', 'line_identity_source', 'line_identity_derived'):
            record[field] = line[field]
    return attempted
