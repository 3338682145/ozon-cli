"""Bounded HTTPS transport and conservative H01 normalization (stdlib only)."""
import http.client
import json
import os
import re
import ssl
from datetime import datetime, timezone
from urllib.parse import urlencode

COMMAND_SET = frozenset({'ads list', 'ads inspect', 'ads products', 'ads limits'})
_HOST = 'api-performance.ozon.ru'
_MAX_BYTES = 8_000_000
_CAMPAIGN = '/api/client/campaign'
_LIMITS = '/api/client/limits/list'
_PRODUCT = re.compile(r'/api/client/campaign/[0-9]+/v2/products\Z')
_NUMERIC = re.compile(r'[0-9]+\Z')


class ReadError(Exception):
    """Safe public reason only; never contains response bodies or headers."""


def _now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def _one(row, key, default=None):
    value = row.get(key, default)
    if isinstance(value, list):
        if len(value) != 1:
            raise ValueError(f'{key}: 仅支持单值单店，请拆行')
        value = value[0]
    if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip()):
        raise ValueError(f'{key}: 无效标量')
    return value


def _integer(row, key, default, low, high):
    value = _one(row, key, default)
    try:
        n = int(value)
        if str(n) != str(value) or not low <= n <= high:
            raise ValueError()
        return n
    except (ValueError, TypeError):
        raise ValueError(f'{key}: 必须为 {low}..{high} 整数') from None


def _exchange(method, path, query, body, token, timeout):
    """Single send, direct TLS: no urllib proxy discovery, redirects or retries."""
    allowed = {'campaignIds', 'advObjectType', 'state', 'page', 'pageSize'} if path == _CAMPAIGN else {'page', 'pageSize'} if _PRODUCT.fullmatch(path) else set()
    if method == 'POST':
        if path != '/api/client/token' or query or token or not isinstance(body, dict) or set(body) != {'client_id', 'client_secret', 'grant_type'} or body['grant_type'] != 'client_credentials':
            raise ReadError('transport_request_not_allowlisted')
    elif method != 'GET' or path not in (_CAMPAIGN, _LIMITS) and not _PRODUCT.fullmatch(path) or body is not None or set(query) - allowed:
        raise ReadError('transport_request_not_allowlisted')
    conn = http.client.HTTPSConnection(_HOST, timeout=timeout, context=ssl.create_default_context())
    try:
        headers = {'Accept': 'application/json'}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        if token:
            headers['Authorization'] = 'Bearer ' + token
        target = path + ('?' + urlencode(query) if query else '')
        conn.request(method, target, body=payload, headers=headers)
        response = conn.getresponse()
        status = response.status
        if status != 200:
            # In particular never follow Location and never refresh/replay on 401.
            raise ReadError({401: 'authentication_denied', 403: 'permission_denied', 429: 'rate_limited'}.get(status, 'redirect_rejected' if 300 <= status < 400 else f'http_{status}'))
        raw = response.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ReadError('response_too_large')
        obj = json.loads(raw, parse_float=str)
        if not isinstance(obj, dict):
            raise ReadError('response_schema_unknown')
        return obj
    except ReadError:
        raise
    except Exception:
        raise ReadError('transport_or_json_failure') from None
    finally:
        conn.close()


def _items(obj, keys):
    found = [key for key in keys if key in obj]
    if len(found) != 1 or not isinstance(obj[found[0]], list) or any(not isinstance(x, dict) for x in obj[found[0]]):
        raise ReadError('response_schema_unknown')
    return obj[found[0]]


# Deliberately drop arbitrary fields, descriptions, credentials and buyer data.
_FIELDS = {
    'campaigns': ('id', 'campaignId', 'title', 'name', 'state', 'strategy', 'advObjectType', 'fromDate', 'toDate', 'budget', 'dailyBudget', 'currency', 'paymentType', 'placement'),
    'campaign_members': ('sku', 'productId', 'offerId', 'title', 'bid', 'price', 'stock', 'sellableStock', 'minBid', 'currency', 'unit'),
    'ads_limits': ('campaignId', 'sku', 'minBid', 'maxBid', 'bid', 'unit', 'currency', 'advObjectType', 'paymentType', 'dailyBudget', 'budget', 'strategy'),
}


def _normalize(item, name, store, campaign):
    # Only scalar platform values pass through. No nested unknown payloads.
    rec = {k: v for k, v in item.items() if k in _FIELDS[name] and isinstance(v, (str, int, float, bool, type(None)))}
    if name == 'campaigns':
        ident = item.get('id', item.get('campaignId'))
        if isinstance(ident, bool) or not _NUMERIC.fullmatch(str(ident)):
            raise ReadError('campaign_id_missing_or_invalid')
        if 'id' in item and 'campaignId' in item and str(item['id']) != str(item['campaignId']):
            raise ReadError('conflicting_campaign_identifiers')
        rec['campaign_id'] = str(ident)
    else:
        ident = item.get('campaignId', campaign if name == 'campaign_members' else None)
        if name == 'ads_limits' and ident is None:
            raise ReadError('limits_campaign_scope_unverified')
        if ident is not None:
            if isinstance(ident, bool) or not _NUMERIC.fullmatch(str(ident)):
                raise ReadError('campaign_id_missing_or_invalid')
            rec['campaign_id'] = str(ident)
        if name == 'campaign_members' and campaign is not None and rec.get('campaign_id') != campaign:
            raise ReadError('campaign_scope_mismatch')
    for source, target in (('productId', 'product_id'), ('offerId', 'offer_id'), ('sellableStock', 'sellable_stock'), ('minBid', 'min_bid')):
        if source in rec:
            rec[target] = str(rec[source]) if target in ('product_id', 'offer_id') else rec[source]
    if 'sku' in rec:
        if isinstance(rec['sku'], bool) or not _NUMERIC.fullmatch(str(rec['sku'])):
            raise ReadError('sku_missing_or_invalid')
        rec['sku'] = str(rec['sku'])
    if name == 'campaign_members' and 'sku' not in rec:
        raise ReadError('sku_missing_or_invalid')
    rec['store'] = store
    return rec


def collect(command, options, row):
    """Return (growth-compatible data, safe provenance meta). No file writes."""
    if command not in COMMAND_SET:
        raise ValueError('performance 仅支持 ads list/inspect/products/limits')
    merged = {**options, **row}
    store = _one(merged, 'store')
    if store is None:
        raise ValueError('live 必须指定单店 store')
    store = str(store)
    if any(merged.get(k) not in (None, False, '') for k in ('apply', 'fixture', 'source', 'snapshot', 'simulate', 'as_of', 'from', 'to', 'include', 'plan', 'confirm_stdin')):
        raise ValueError('live 只读禁止执行、混合来源、历史及未支持的窗口参数')
    if _one(merged, 'live', 'performance') != 'performance':
        raise ValueError('live 必须为 performance')
    limit = _integer(merged, 'limit', 100, 1, 1000)
    max_pages = _integer(merged, 'max_pages', 10, 1, 100)
    cursor = _integer(merged, 'cursor', 0, 0, 1_000_000)
    timeout = _integer(merged, 'timeout', 30, 1, 120)
    campaign = _one(merged, 'campaign_id')
    if campaign is not None:
        campaign = str(campaign)
        if not _NUMERIC.fullmatch(campaign):
            raise ValueError('campaign_id 必须为数字，禁止路径或URL')
    if command != 'ads list' and campaign is None:
        raise ValueError('该命令必须指定 campaign_id')
    # Single-product ownership cannot be established from a campaign endpoint.
    unsupported = [k for k in ('sku', 'offer_id', 'product_id', 'strategy') if merged.get(k) is not None]
    name = {'ads list': 'campaigns', 'ads inspect': 'campaigns', 'ads products': 'campaign_members', 'ads limits': 'ads_limits'}[command]
    meta = {'source': 'performance:https://api-performance.ozon.ru', 'status': 'blocked', 'missing_reasons': [], 'observed_at': _now(), 'pages': 0, 'requests_sent': 0, 'store': store}
    data = {'growth': {}}
    # Limits are fetched store-wide, then explicitly filtered locally. Other
    # endpoint filters must be transmitted and verified, never silently dropped.
    meta['request_scope'] = {'store': store, 'campaign_id': None if name == 'ads_limits' else campaign,
                             'state': _one(merged, 'state'), 'adv_object_type': _one(merged, 'adv_object_type')}
    meta['result_scope'] = {'store': store, 'campaign_id': campaign,
                            'state': _one(merged, 'state'), 'adv_object_type': _one(merged, 'adv_object_type')}
    meta['filter_application'] = 'local_campaign_filter' if name == 'ads_limits' else 'server_filters_verified_on_returned_records'

    def finish(reasons, status='blocked'):
        meta.update(status=status, missing_reasons=sorted(set(reasons)), observed_at=_now())
        return data, meta

    # Validate unsupported endpoint filters before even obtaining OAuth.
    if name != 'campaigns' and any(merged.get(k) is not None for k in ('state', 'adv_object_type')):
        return finish(['campaign_filter_not_supported_for_endpoint'])
    for key in ('state', 'adv_object_type'):
        _one(merged, key)
    if unsupported or cursor:
        return finish(['single_sku_or_strategy_filter_unavailable' if unsupported else 'nonzero_cursor_unavailable; restart_with_larger_max_pages'])
    if os.environ.get('OZON_CLI_PERF_STORE') != store:
        return finish(['performance_store_binding_missing_or_mismatch'])
    client = os.environ.get('OZON_PERFORMANCE_CLIENT_ID')
    secret = os.environ.get('OZON_PERFORMANCE_CLIENT_SECRET')
    if not client or not secret:
        return finish(['performance_credentials_missing'])
    records, reasons, pages, total = [], [], 0, None
    complete = False
    path = _CAMPAIGN if name == 'campaigns' else _LIMITS if name == 'ads_limits' else f'/api/client/campaign/{campaign}/v2/products'
    seen = set()
    try:
        meta['requests_sent'] += 1
        auth = _exchange('POST', '/api/client/token', {}, {'client_id': client, 'client_secret': secret, 'grant_type': 'client_credentials'}, None, timeout)
        token = auth.get('access_token')
        if not isinstance(token, str) or not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise ReadError('oauth_token_missing_or_invalid')
        for page in range(1, (1 if name == 'ads_limits' else max_pages) + 1):
            query = {} if name == 'ads_limits' else {'page': page, 'pageSize': limit}
            if name == 'campaigns':
                if campaign:
                    query['campaignIds'] = campaign
                state = _one(merged, 'state')
                if state is not None:
                    query['state'] = str(state)
                adv = _one(merged, 'adv_object_type')
                if adv is not None:
                    query['advObjectType'] = str(adv)
            elif merged.get('state') is not None:
                raise ReadError('state_filter_not_supported_for_endpoint')
            meta['requests_sent'] += 1
            obj = _exchange('GET', path, query, None, token, timeout)
            items = _items(obj, ('list', 'campaigns') if name == 'campaigns' else ('products', 'list') if name == 'campaign_members' else ('limits', 'list'))
            if name != 'ads_limits' and len(items) > limit:
                raise ReadError('page_size_not_honored')
            if any(obj.get(k) not in (None, '', False) for k in ('next', 'nextCursor', 'next_cursor')) or obj.get('hasNext') is True:
                raise ReadError('unrecognized_continuation_contract')
            batch = [_normalize(x, name, store, campaign if name != 'campaigns' else None) for x in items]
            if name == 'ads_limits':
                batch = [x for x in batch if x['campaign_id'] == campaign]
            if campaign and name == 'campaigns' and any(x['campaign_id'] != campaign for x in batch):
                raise ReadError('campaign_filter_not_honored')
            if name == 'campaigns':
                for option, field in (('state', 'state'), ('adv_object_type', 'advObjectType')):
                    requested = _one(merged, option)
                    if requested is not None and any(str(x.get(field)) != str(requested) for x in batch):
                        raise ReadError('campaign_filter_not_honored')
            signature = json.dumps(batch, sort_keys=True, ensure_ascii=False)
            if batch and signature in seen:
                raise ReadError('repeated_page')
            seen.add(signature)
            # Duplicate objects across pages make coverage ambiguous; do not repeat them.
            keys = [x.get('campaign_id') if name == 'campaigns' else x.get('sku') if name == 'campaign_members' else json.dumps(x, sort_keys=True) for x in batch]
            existing = {x.get('campaign_id') if name == 'campaigns' else x.get('sku') if name == 'campaign_members' else json.dumps(x, sort_keys=True) for x in records}
            if len(set(keys)) != len(keys) or existing.intersection(keys):
                raise ReadError('duplicate_objects_across_pages')
            pages += 1
            records.extend(batch)
            reported = obj.get('total') if name != 'ads_limits' else None
            if reported is not None:
                # Platform totals may be decimal ASCII strings (including leading zeros).
                # Do not coerce signs, whitespace, Unicode digits, floats or booleans.
                if isinstance(reported, str) and _NUMERIC.fullmatch(reported):
                    try:
                        reported = int(reported)
                    except ValueError:
                        raise ReadError('inconsistent_total') from None
                if isinstance(reported, bool) or not isinstance(reported, int) or reported < len(records) or total is not None and reported != total:
                    raise ReadError('inconsistent_total')
                total = reported
            if name == 'ads_limits':
                complete = True
                break
            if total is not None and len(records) == total:
                complete = True
                break
            if len(batch) < limit:
                if total is not None and len(records) != total:
                    raise ReadError('short_page_before_total')
                complete = True
                break
        if not complete:
            reasons.append('max_pages_reached')
    except ReadError as exc:
        reasons.append(str(exc))
    meta['pages'] = pages
    if pages == 0:
        return finish(reasons or ['no_usable_response'], 'blocked')
    if name == 'campaigns' and command == 'ads inspect' and len(records) != 1:
        reasons.append('campaign_not_found_or_ambiguous')
    if name in ('campaign_members', 'ads_limits'):
        reasons.append('stock_bid_unit_and_control_granularity_not_independently_verified')
    env = {'records': records, 'complete': complete and not reasons, 'observed_at': _now(), 'pages': pages, 'total': total, 'provenance': meta['source'] + path, 'next_cursor': None, 'truncated_reason': 'max_pages_reached' if not complete and not any(r != 'max_pages_reached' for r in reasons) else None}
    if reasons:
        env['error'] = ';'.join(sorted(set(reasons)))
    data['growth'][name] = env
    meta['coverage'] = {'records': len(records), 'pagination_complete': complete, 'total': total, 'total_basis': 'platform_total' if total is not None else 'short_or_empty_page' if complete else 'unknown', 'scope': 'campaign' if name == 'campaigns' else 'campaign_members' if name == 'campaign_members' else 'limits'}
    return finish(reasons, 'partial' if reasons else 'ok')
