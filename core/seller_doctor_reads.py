"""Fixed seller-info presence probe. No identity values escape this module."""
from datetime import datetime, timezone
from importlib import import_module

COMMAND_SET = frozenset({'api doctor'})
# No user paths, request parameters, input files, windows or method selectors.
_ALLOWED = frozenset({'api', 'store', 'live', 'format'})
# Gateway returns only a sanitized availability bit, never account fields.


def validate(command, mode, options, rows, data):
    """Return a static public rejection reason before importing the gateway."""
    if (command != 'api doctor' or mode != 'R'
            or options.get('api') != 'seller' or options.get('live') != 'seller'
            or set(options) - _ALLOWED or data or len(rows) != 1):
        return 'seller doctor 仅接受 --api seller --store 单店 --live seller [--format]'
    store = options.get('store')
    if (not isinstance(store, str) or not store.strip() or len(store) > 256
            or any(ord(c) < 32 for c in store)):
        return 'seller doctor 必须显式指定一个有效店铺'
    if options.get('format', 'json') not in ('json', 'jsonl', 'csv'):
        return 'seller doctor 不支持该输出格式'
    row = rows[0]
    if (not isinstance(row, dict) or set(row) - (_ALLOWED | {'row_id'})
            or any(row.get(key) != value for key, value in options.items())
            or any(key != 'row_id' and (key not in options or value != options[key])
                   for key, value in row.items())):
        return 'seller doctor 禁止行级路由、身份或查询参数覆盖'
    return None


def _meta(status, reasons):
    return {'source': 'seller_info_probe', 'status': status,
            'missing_reasons': reasons,
            'observed_at': datetime.now(timezone.utc).isoformat(),
            'scope': 'seller_info_only'}


def collect(command, options, row):
    """One gateway invocation, no retries, raw response or exception disclosure."""
    # CLI effective options include its generated row label. It is not routing.
    options = {key: value for key, value in options.items() if key != 'row_id'}
    reason = validate(command, 'R', options, [row], {})
    if reason:
        return {}, _meta('blocked', [reason])
    try:
        gateway = import_module('readonly_mcp')
        response = gateway.seller_read(options['store'], 'SellerAPI_SellerInfo', {})
        # Require the exact sanitized contract. Truthy values, envelopes and
        # raw account fields must fail closed, even alongside available=True.
        if (not isinstance(response, dict) or set(response) != {'available'}
                or response['available'] is not True):
            return {}, _meta('blocked', ['seller_info_availability_not_confirmed'])
        return {'seller_probe': {'available': True, 'scope': 'seller_info_only'}}, _meta('ok', [])
    except Exception:
        return {}, _meta('blocked', ['seller_info_probe_unavailable_or_denied'])
