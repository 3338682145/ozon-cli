"""Opt-in, allowlisted Seller read adapter. No command registration."""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
from pathlib import Path
import selectors
import subprocess
import tempfile
import time

OPERATIONS = {
    'ProductAPI_GetProductInfoList': '/v3/product/info/list',
    'ProductAPI_GetProductAttributesV4': '/v4/product/info/attributes',
    'ProductAPI_GetProductInfoStocks': '/v4/product/info/stocks',
    'ProductAPI_GetProductInfoPrices': '/v5/product/info/prices',
}
BASE, ATTRS, STOCKS, PRICES = OPERATIONS
_MAX = 4 * 1024 * 1024


class AdapterError(Exception):
    """Sanitized dependency, transport or policy failure."""


def _identity(store):
    if not isinstance(store, str) or not store or store != os.environ.get('OZON_CLI_STORE'):
        raise AdapterError('store_mismatch')
    if not os.environ.get('OZON_CLIENT_ID') or not os.environ.get('OZON_API_KEY'):
        raise AdapterError('credentials_missing')


class _Transport:
    """One bounded stdio session; never retries and never invokes a shell."""
    def __enter__(self):
        from ozon_runtime import get_path

        try:
            binary = get_path('OZON_CLI_MCP_BIN')
        except ValueError:
            raise AdapterError('trusted_binary_unavailable') from None
        path = Path(binary or '')
        if not path.is_absolute() or path.name != 'ozon-mcp' or not path.is_file() or not os.access(path, os.X_OK):
            raise AdapterError('trusted_binary_unavailable')
        env = {k: os.environ[k] for k in ('OZON_CLIENT_ID', 'OZON_API_KEY')}
        self.tmp = tempfile.TemporaryDirectory(prefix='ozon-readonly-')
        self.proc = None
        try:
            self.proc = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, cwd=self.tmp.name, env=env,
                                         shell=False, bufsize=0)
            self.selector = selectors.DefaultSelector()
            self.selector.register(self.proc.stdout, selectors.EVENT_READ)
            self.buffer = b''
            self.counter = 0
            result = self.rpc('initialize', {'protocolVersion': '2024-11-05', 'capabilities': {},
                                           'clientInfo': {'name': 'ozon-cli-readonly', 'version': '1'}})
            if result.get('protocolVersion') != '2024-11-05':
                raise AdapterError('protocol_version_unsupported')
            self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise AdapterError('mcp_initialization_failed') from None

    def __exit__(self, *args):
        if hasattr(self, 'selector'):
            self.selector.close()
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
            self.proc.stdin.close()
            self.proc.stdout.close()
        self.tmp.cleanup()

    def send(self, message):
        payload = (json.dumps(message, separators=(',', ':')) + '\n').encode()
        if len(payload) > 16384:
            raise AdapterError('request_too_large')
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()

    def rpc(self, method, params):
        self.counter += 1
        ident = self.counter
        self.send({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params})
        deadline = time.monotonic() + 15
        received = 0
        while True:
            while b'\n' not in self.buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self.selector.select(remaining):
                    raise AdapterError('mcp_timeout')
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                if not chunk:
                    raise AdapterError('mcp_disconnected')
                received += len(chunk)
                if received > _MAX:
                    raise AdapterError('mcp_response_too_large')
                self.buffer += chunk
            line, self.buffer = self.buffer.split(b'\n', 1)
            if time.monotonic() > deadline:
                raise AdapterError('mcp_timeout')
            try:
                message = json.loads(line)
            except (ValueError, UnicodeError):
                raise AdapterError('invalid_json_rpc') from None
            if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':
                raise AdapterError('invalid_json_rpc')
            if 'method' in message:
                if 'id' in message:
                    raise AdapterError('server_request_not_supported')
                continue
            if message.get('id') != ident or 'error' in message:
                raise AdapterError('mcp_rpc_failed')
            result = message.get('result')
            if not isinstance(result, dict):
                raise AdapterError('invalid_rpc_result')
            return result

    def tool(self, name, arguments):
        result = self.rpc('tools/call', {'name': name, 'arguments': arguments})
        if result.get('isError'):
            payload = result.get('structuredContent')
            if not isinstance(payload, dict):
                content = result.get('content', [])
                try:
                    texts = [p.get('text') for p in content
                             if isinstance(p, dict) and p.get('type') == 'text']
                    payload = json.loads(texts[0]) if len(texts) == 1 else None
                except (ValueError, TypeError, IndexError):
                    payload = None
            raise AdapterError(_seller_failure(payload) or 'mcp_tool_denied_or_failed')
        structured = result.get('structuredContent')
        if isinstance(structured, dict):
            return structured
        content = result.get('content', [])
        if not isinstance(content, list):
            raise AdapterError('invalid_tool_content')
        texts = [part.get('text') for part in content if isinstance(part, dict) and part.get('type') == 'text']
        if len(texts) != 1:
            raise AdapterError('ambiguous_tool_content')
        try:
            parsed = json.loads(texts[0])
        except (ValueError, TypeError):
            raise AdapterError('invalid_tool_content') from None
        if not isinstance(parsed, dict):
            raise AdapterError('invalid_tool_content')
        return parsed


# Private seam for offline tests only; CLI options cannot replace the transport.
_TRANSPORT_FACTORY = _Transport


def _ids(value, field):
    values = value if isinstance(value, list) else [value]
    if not values or len(values) > 100:
        raise ValueError(field + ': expected 1..100 identifiers')
    for item in values:
        if not isinstance(item, str) or not item.strip() or len(item) > 256 or any(ord(c) < 32 for c in item):
            raise ValueError(field + ': identifiers must be nonempty strings')
        if field in ('sku', 'product_id') and (not item.isascii() or not item.isdigit()):
            raise ValueError(field + ': expected decimal string')
    return list(dict.fromkeys(values))


def _validate(operation_id, params):
    if operation_id not in OPERATIONS:
        raise ValueError('operation is not allowlisted')
    if not isinstance(params, dict):
        raise ValueError('params must be an object')
    if operation_id == BASE:
        if not params or set(params) - {'sku', 'offer_id', 'product_id'}:
            raise ValueError('base query accepts only identifier arrays')
        for key, value in params.items():
            if not isinstance(value, list):
                raise ValueError('identifier arrays required')
            _ids(value, key)
    else:
        if set(params) != {'filter', 'limit'} or not isinstance(params['filter'], dict) or set(params['filter']) != {'product_id'}:
            raise ValueError('only filter.product_id and limit accepted')
        if not isinstance(params['filter']['product_id'], list):
            raise ValueError('product_id array required')
        _ids(params['filter']['product_id'], 'product_id')
        if type(params['limit']) is not int or not 1 <= params['limit'] <= 100:
            raise ValueError('limit must be 1..100')


def call(store, operation_id, params):
    """Explicit low-level opt-in. Return raw business response, never write."""
    _validate(operation_id, params)
    _identity(store)
    try:
        with _TRANSPORT_FACTORY() as transport:
            desc = transport.tool('ozon_describe_method', {'operation_id': operation_id})
            expected = {'operation_id': operation_id, 'api': 'seller', 'method': 'POST',
                        'path': OPERATIONS[operation_id], 'safety': 'read'}
            if any(desc.get(k) != v for k, v in expected.items()):
                raise AdapterError('method_metadata_not_approved')
            result = transport.tool('ozon_call_method', {'operation_id': operation_id, 'params': copy.deepcopy(params)})
            failure = _seller_failure(result)
            if failure:
                raise AdapterError('seller_denied_or_incomplete')
            if not isinstance(result, dict) or result.get('ok') is not True or not isinstance(result.get('response'), dict):
                raise AdapterError('seller_denied_or_incomplete')
            return result['response']
    except AdapterError as exc:
        # Preserve the original four-operation contract, including MCP isError
        # envelopes. Dedicated seller_read operations retain richer categories.
        if str(exc) == 'seller_schema_rejected' or str(exc).startswith('seller_http_'):
            raise AdapterError('seller_denied_or_incomplete') from None
        raise
    except Exception:
        raise AdapterError('mcp_transport_failed') from None


# Separate from OPERATIONS: adding dedicated reads must not widen api call.
_SELLER_READS = {
    'SellerAPI_SellerInfo': ('/v1/seller/info', (), set()),
    'DescriptionCategoryAPI_GetTree': ('/v1/description-category/tree', (), {'language'}),
    'DescriptionCategoryAPI_GetAttributes': ('/v1/description-category/attribute',
        ('description_category_id', 'type_id'), {'description_category_id', 'type_id', 'language'}),
    'DescriptionCategoryAPI_GetAttributeValues': ('/v1/description-category/attribute/values',
        ('attribute_id', 'description_category_id', 'limit', 'type_id'),
        {'attribute_id', 'description_category_id', 'limit', 'type_id', 'language', 'last_value_id'}),
    'DescriptionCategoryAPI_SearchAttributeValues': ('/v1/description-category/attribute/values/search',
        ('attribute_id', 'description_category_id', 'limit', 'type_id', 'value'),
        {'attribute_id', 'description_category_id', 'limit', 'type_id', 'value'}),
    'ProductAPI_GetImportProductsInfo': ('/v1/product/import/info', ('task_id',), {'task_id'}),
    'ProductAPI_GetProductList': ('/v3/product/list', (), {'filter', 'last_id', 'limit'}),
    'ProductAPI_GetProductRatingBySku': ('/v1/product/rating-by-sku', ('skus',), {'skus'}),
}


# Dedicated business reads only. Tuple layout matches the existing read registry.
_BUSINESS_READS = {
    'Promos': ('/v1/actions', (), {}),
    'ActionsCandidates': ('/v2/actions/candidates', (), {'action_id': 'integer', 'last_id': 'string', 'limit': 'integer'}),
    'ActionsProducts': ('/v2/actions/products', ('action_id', 'limit'), {'action_id': 'integer', 'last_id': 'string', 'limit': 'integer'}),
    'WarehouseListV2': ('/v2/warehouse/list', ('limit',), {'limit': 'integer', 'cursor': 'string', 'warehouse_ids': 'array'}),
    'SupplyOrderList': ('/v3/supply-order/list', ('filter', 'limit', 'sort_by'), {'filter': 'object', 'last_id': 'string', 'limit': 'integer', 'sort_by': 'enum', 'sort_dir': 'enum'}),
    'SupplyOrderGet': ('/v3/supply-order/get', ('order_ids',), {'order_ids': 'array'}),
    'SupplyOrderBundle': ('/v1/supply-order/bundle', ('bundle_ids', 'limit'), {'bundle_ids': 'array', 'limit': 'integer', 'last_id': 'string'}),
    'PostingFbsList': ('/v4/posting/fbs/list', ('cursor', 'filter', 'limit'), {'cursor': 'string', 'filter': 'object', 'limit': 'integer'}),
    'PostingFboList': ('/v3/posting/fbo/list', ('cursor', 'filter', 'limit'), {'cursor': 'string', 'filter': 'object', 'limit': 'integer'}),
    'PostingAPI_GetFboPostingList': ('/v2/posting/fbo/list', ('limit', 'filter'), {'dir': 'string', 'filter': 'object', 'limit': 'integer', 'offset': 'integer', 'translit': 'boolean', 'with': 'object'}),
    'PostingAPI_GetFboPosting': ('/v2/posting/fbo/get', ('posting_number',), {'posting_number': 'string', 'translit': 'boolean', 'with': 'object'}),
    'PostingAPI_GetFbsPostingUnfulfilledList': ('/v3/posting/fbs/unfulfilled/list', ('filter', 'limit', 'offset'), {'dir': 'string', 'filter': 'object', 'limit': 'integer', 'offset': 'integer', 'with': 'object'}),
    'PostingAPI_GetFbsPostingListV3': ('/v3/posting/fbs/list', ('filter', 'limit', 'offset'), {'dir': 'string', 'filter': 'object', 'limit': 'integer', 'offset': 'integer', 'with': 'object'}),
    'PostingAPI_GetFbsPostingV3': ('/v3/posting/fbs/get', ('posting_number',), {'posting_number': 'string', 'with': 'object'}),
    'returnsList': ('/v1/returns/list', ('limit',), {'filter': 'object', 'limit': 'integer', 'last_id': 'integer'}),
    'FinanceAPI_FinanceCashFlowStatementList': ('/v1/finance/cash-flow-statement/list', ('page', 'page_size', 'date'), {'date': 'object', 'page': 'integer', 'with_details': 'boolean', 'page_size': 'integer'}),
    'FinanceAPI_FinanceTransactionListV3': ('/v3/finance/transaction/list', ('page', 'page_size'), {'filter': 'object', 'page': 'integer', 'page_size': 'integer'}),
    'GetFinanceAccrualByDay': ('/v1/finance/accrual/by-day', ('date',), {'date': 'string', 'last_id': 'string'}),
    'GetFinanceAccrualTypes': ('/v1/finance/accrual/types', (), {}),
}
_SELLER_READS.update({op: (path, required, set(fields))
                      for op, (path, required, fields) in _BUSINESS_READS.items()})


_CURSOR_POSTINGS = {'PostingFbsList', 'PostingFboList'}


def _seller_failure(payload):
    """Classify structured failures only; never echo server text or request data."""
    if not isinstance(payload, dict):
        return None
    nodes = [payload]
    nodes.extend(payload[k] for k in ('response', 'error')
                 if isinstance(payload.get(k), dict))
    for node in nodes:
        if node.get('error_type') in ('OzonClientValidationError', 'error'):
            return 'seller_schema_rejected'
    for node in nodes:
        for key in ('status_code', 'http_status', 'http_status_code', 'status'):
            code = node.get(key)
            if type(code) is int and 100 <= code <= 599:
                code = str(code)
            if isinstance(code, str) and len(code) == 3 and code.isascii() and code.isdigit():
                if 400 <= int(code) <= 599:
                    return 'seller_http_' + code
    if any(node.get('error') for node in nodes):
        return 'seller_schema_rejected'
    return None


def _cursor_posting_params(params):
    def invalid():
        raise AdapterError('invalid_seller_params')

    window = params['filter']
    if not isinstance(window, dict) or set(window) - {'since', 'to', 'status'} or not {'since', 'to'} <= set(window):
        invalid()
    times = []
    for key in ('since', 'to'):
        value = window[key]
        if not isinstance(value, str) or not re.fullmatch(
                r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z', value):
            invalid()
        try:
            parsed = dt.datetime.fromisoformat(value[:-1] + '+00:00')
        except ValueError:
            invalid()
        if parsed.utcoffset() != dt.timedelta(0):
            invalid()
        times.append(parsed)
    if times[0] >= times[1]:
        invalid()
    if 'status' in window:
        statuses = window['status']
        if (not isinstance(statuses, list) or not 1 <= len(statuses) <= 100
                or any(not isinstance(s, str) or not s or len(s) > 128
                       or any(not (c.isascii() and (c.isalnum() or c == '_')) for c in s)
                       for s in statuses)):
            invalid()


def _posting_response(response):
    """Expose business fields only, never buyer/contact/address payloads."""
    if 'result' in response:
        if set(response) != {'result'} or not isinstance(response['result'], dict):
            raise AdapterError('seller_schema_rejected')
        response = response['result']
        if 'result' in response:
            raise AdapterError('seller_schema_rejected')
    failure = _seller_failure(response)
    if failure:
        raise AdapterError(failure)
    if (('ok' in response and response['ok'] is not True)
            or response.get('isError')):
        raise AdapterError('seller_schema_rejected')
    if (not isinstance(response.get('postings'), list)
            or any(not isinstance(p, dict) for p in response['postings'])
            or type(response.get('has_next')) is not bool
            or not isinstance(response.get('cursor'), str)):
        raise AdapterError('seller_schema_rejected')
    posting_keys = {'posting_number', 'order_id', 'order_number', 'status', 'substatus',
                    'created_at', 'in_process_at', 'shipment_date', 'delivering_date',
                    'cancel_reason_id'}
    product_keys = {'sku', 'product_id', 'offer_id', 'name', 'quantity', 'price', 'currency_code'}
    def safe_fields(record, keys):
        return {k: v for k, v in record.items() if k in keys and type(v) in (str, int, bool, type(None))}
    postings = []
    for posting in response['postings']:
        clean = safe_fields(posting, posting_keys)
        if 'products' in posting:
            products = posting['products']
            if not isinstance(products, list) or any(not isinstance(p, dict) for p in products):
                raise AdapterError('seller_schema_rejected')
            clean['products'] = []
            for product in products:
                line = safe_fields(product, product_keys)
                # Keep only the native business identifier, with the same scalar
                # contract as order_reads; never coerce bools or compound values.
                native = product.get('line_id')
                if type(native) in (str, int):
                    text = str(native)
                    if text.strip() and len(text) <= 256 and not any(ord(c) < 32 for c in text):
                        line['line_id'] = native
                clean['products'].append(line)
        postings.append(clean)
    return {'postings': postings, 'has_next': response['has_next'], 'cursor': response['cursor']}


def _read_method(operation_id):
    return 'GET' if operation_id == 'Promos' else 'POST'


def _business_params(operation_id, params):
    """Validate supplied index types; referenced schemas are not in the snapshot."""
    def invalid():
        raise AdapterError('invalid_seller_params')

    def text(value, nonempty=False):
        if (not isinstance(value, str) or len(value) > 4096
                or any(ord(c) < 32 for c in value)
                or (nonempty and not value.strip())):
            invalid()

    def nested(value, depth=0):
        if depth > 8:
            invalid()
        if isinstance(value, dict):
            if len(value) > 100:
                invalid()
            for key, item in value.items():
                text(key, True)
                normalized = key.lower().replace('-', '_')
                if (normalized.startswith('confirm') or normalized in
                        {'apply', 'simulate', 'execute', 'authorization', 'api_key', 'client_id', 'token'}):
                    invalid()
                nested(item, depth + 1)
        elif isinstance(value, list):
            if len(value) > 1000:
                invalid()
            for item in value:
                nested(item, depth + 1)
        elif isinstance(value, str):
            text(value)
        elif value is not None and type(value) not in (bool, int):
            invalid()
        elif type(value) is int and not -(2**63) <= value < 2**63:
            invalid()

    _, _, fields = _BUSINESS_READS[operation_id]
    for key, value in params.items():
        kind = fields[key]
        if kind == 'integer':
            minimum = 0 if key in {'offset', 'last_id'} else 1
            if type(value) is not int or not minimum <= value < 2**63:
                invalid()
            if key in {'limit', 'page_size'} and value > 1000:
                invalid()
        elif kind in {'string', 'enum'}:
            text(value, kind == 'enum' or key in {'posting_number', 'dir'})
        elif kind == 'boolean':
            if type(value) is not bool:
                invalid()
        elif kind == 'array':
            if not isinstance(value, list) or not 1 <= len(value) <= 1000:
                invalid()
            if any(type(item) is not int or not 0 < item < 2**63 for item in value):
                invalid()
        elif kind == 'object':
            if not isinstance(value, dict):
                invalid()
            nested(value)
    try:
        encoded = json.dumps(params, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        invalid()
    if len(encoded) > 12000:
        invalid()


def _read_params(operation_id, params):
    if not isinstance(operation_id, str) or operation_id not in _SELLER_READS:
        raise AdapterError('seller_operation_not_allowlisted')
    if not isinstance(params, dict):
        raise AdapterError('invalid_seller_params')
    _, required, allowed = _SELLER_READS[operation_id]
    if set(params) - allowed or any(key not in params for key in required):
        raise AdapterError('invalid_seller_params')
    if operation_id == 'SupplyOrderBundle':
        # Deliberately one verified bundle per request: items have no bundle_id.
        # No query/tag calculation or confirmation knobs. Runtime describe must
        # still say safety=read; adding this contract does not approve a write.
        bundles = params['bundle_ids']
        if (not isinstance(bundles, list) or len(bundles) != 1
                or not isinstance(bundles[0], str) or not bundles[0].strip()
                or len(bundles[0]) > 256 or any(ord(c) < 32 for c in bundles[0])
                or type(params['limit']) is not int or not 1 <= params['limit'] <= 100):
            raise AdapterError('invalid_seller_params')
        if 'last_id' in params:
            value = params['last_id']
            if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 32 for c in value):
                raise AdapterError('invalid_seller_params')
        return
    if operation_id in _BUSINESS_READS:
        _business_params(operation_id, params)
        if operation_id == 'SupplyOrderGet' and len(params['order_ids']) > 50:
            raise AdapterError('invalid_seller_params')
        if operation_id in _CURSOR_POSTINGS:
            _cursor_posting_params(params)
        if operation_id == 'GetFinanceAccrualByDay':
            value = params['date']
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                raise AdapterError('invalid_seller_params')
            try:
                dt.date.fromisoformat(value)
            except ValueError:
                raise AdapterError('invalid_seller_params') from None
        return
    for key, value in params.items():
        if key in {'attribute_id', 'description_category_id', 'type_id', 'task_id', 'limit', 'last_value_id'}:
            minimum = 0 if key == 'last_value_id' else 1
            if type(value) is not int or not minimum <= value <= (1000 if key == 'limit' else 2**63 - 1):
                raise AdapterError('invalid_seller_params')
        elif key == 'language':
            if not isinstance(value, str) or value not in {'DEFAULT', 'RU', 'EN', 'TR', 'ZH_HANS'}:
                raise AdapterError('invalid_seller_params')
        elif key in {'value', 'last_id'}:
            if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 32 for c in value) or (key == 'value' and not value.strip()):
                raise AdapterError('invalid_seller_params')
        elif key == 'skus':
            if not isinstance(value, list) or not value or len(value) > 100:
                raise AdapterError('invalid_seller_params')
            for sku in value:
                if type(sku) is int and 0 < sku <= 2**63 - 1:
                    continue
                if not isinstance(sku, str) or not sku.isascii() or not sku.isdigit() or len(sku) > 20 or int(sku) <= 0:
                    raise AdapterError('invalid_seller_params')
        elif key == 'filter':
            if not isinstance(value, dict) or set(value) - {'offer_id', 'product_id', 'visibility'}:
                raise AdapterError('invalid_seller_params')
            for field, ids in value.items():
                if field == 'visibility':
                    if not isinstance(ids, str) or ids not in {'ALL', 'VISIBLE', 'INVISIBLE', 'EMPTY_STOCK', 'NOT_MODERATED', 'MODERATED', 'DISABLED', 'STATE_FAILED', 'READY_TO_SUPPLY', 'VALIDATION_STATE_PENDING', 'VALIDATION_STATE_FAIL', 'VALIDATION_STATE_SUCCESS', 'TO_SUPPLY', 'IN_SALE', 'REMOVED_FROM_SALE', 'OVERPRICED', 'CRITICALLY_OVERPRICED', 'EMPTY_BARCODE', 'BARCODE_EXISTS', 'QUARANTINE', 'ARCHIVED', 'OVERPRICED_WITH_STOCK', 'PARTIAL_APPROVED', 'IMAGE_ABSENT', 'MODERATION_BLOCK'}:
                        raise AdapterError('invalid_seller_params')
                else:
                    if not isinstance(ids, list):
                        raise AdapterError('invalid_seller_params')
                    _ids(ids, field)


def _seller_info_available(response):
    """Reduce account data to one bit; never return or persist account fields."""
    if not isinstance(response, dict):
        return {'available': False}
    nodes = [response]
    if isinstance(response.get('result'), dict):
        nodes.append(response['result'])
    for node in nodes:
        for key in ('name', 'inn'):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return {'available': True}
        ratings = node.get('ratings')
        if isinstance(ratings, (dict, list)) and ratings:
            return {'available': True}
        subscription = node.get('subscription')
        if isinstance(subscription, (str, dict)) and subscription:
            if not isinstance(subscription, str) or subscription.strip():
                return {'available': True}
    return {'available': False}


def seller_read(store, operation_id, params):
    """Dedicated Seller read seam; no writes, retries, pagination or logging.

    The original four operations delegate to call without expanding its whitelist.
    Other reads require exact live describe metadata before one business call.
    """
    try:
        if isinstance(operation_id, str) and operation_id in OPERATIONS:
            return call(store, operation_id, params)
        _read_params(operation_id, params)
        _identity(store)
        accrual_mode = 'mcp'
        if operation_id == 'GetFinanceAccrualByDay':
            accrual_mode = os.environ.get('OZON_CLI_ACCRUAL_TRANSPORT', 'mcp')
            if accrual_mode not in {'mcp', 'direct'}:
                raise AdapterError('accrual_transport_not_approved')
        with _TRANSPORT_FACTORY() as transport:
            desc = transport.tool('ozon_describe_method', {'operation_id': operation_id})
            expected = {'operation_id': operation_id, 'api': 'seller', 'method': _read_method(operation_id),
                        'path': _SELLER_READS[operation_id][0], 'safety': 'read'}
            if not isinstance(desc, dict) or any(desc.get(k) != v for k, v in expected.items()):
                raise AdapterError('method_metadata_not_approved')
            if operation_id == 'GetFinanceAccrualByDay' and accrual_mode == 'direct':
                from ._accrual_direct import read_accrual
                return read_accrual(copy.deepcopy(params))
            result = transport.tool('ozon_call_method', {'operation_id': operation_id, 'params': copy.deepcopy(params)})
            failure = _seller_failure(result)
            if failure:
                raise AdapterError(failure)
            if not isinstance(result, dict) or result.get('ok') is not True:
                raise AdapterError('seller_denied_or_incomplete')
            if operation_id == 'SellerAPI_SellerInfo':
                return _seller_info_available(result.get('response'))
            if not isinstance(result.get('response'), dict):
                raise AdapterError('seller_denied_or_incomplete')
            if operation_id in _CURSOR_POSTINGS:
                return _posting_response(result['response'])
            return result['response']
    except AdapterError:
        raise
    except (ValueError, TypeError):
        raise AdapterError('invalid_seller_params') from None
    except Exception:
        raise AdapterError('mcp_transport_failed') from None


def _items(response):
    items = response.get('items')
    if items is None and isinstance(response.get('result'), dict):
        items = response['result'].get('items')
    if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
        raise AdapterError('response_items_missing')
    return items


def _pid(item):
    value = item.get('product_id', item.get('id'))
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    return str(value)


COMMAND_SET = {'product show', 'product resolve'}


def collect(command, options, row):
    """Return (catalog-compatible data, source metadata), without fallback."""
    data = _collect_data(command, options, row)
    status = data['status'] if data.get('products') else 'blocked'
    data['status'] = status
    meta = {'source': 'mcp', 'status': status,
            'missing_reasons': list(data['missing_reasons']),
            'observed_at': data['observed_at'], 'sources': data['sources']}
    return data, meta


def _collect_data(command, options, row):
    if command not in ('product show', 'product resolve'):
        raise ValueError('unsupported read adapter command')
    merged = {**options, **row}
    if merged.get('live') is not None:
        if merged['live'] != 'seller' or any(k in options or k in row for k in ('source', 'fixture')):
            raise ValueError('--live seller cannot mix source or fixture')
    elif options.get('source') != 'mcp' or row.get('source', 'mcp') != 'mcp':
        raise ValueError('explicit --source mcp or --live seller required')
    if any(merged.get(k) for k in ('apply', 'simulate', 'confirm_stdin')):
        raise ValueError('read adapter has no execution or confirmation flags')
    if merged.get('as_of') or merged.get('from') or merged.get('to'):
        raise ValueError('MCP current reads cannot satisfy historical windows')
    store = merged.get('store')
    if not isinstance(store, str) or not store:
        raise ValueError('one store required')
    query = {k: _ids(merged[k], k) for k in ('sku', 'offer_id', 'product_id') if k in merged}
    if not query:
        raise ValueError('at least one product identifier required')
    fields = merged.get('fields', 'base,attrs,description,media,prices,stocks,model,status')
    fields = fields if isinstance(fields, list) else str(fields).split(',')
    allowed = {'base', 'attrs', 'description', 'media', 'prices', 'stocks', 'model', 'status'}
    if not fields or set(fields) - allowed:
        raise ValueError('unsupported fields')
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    data = {'products': [], 'attributes': [], 'prices': [], 'stocks': [], 'sources': {},
            'observed_at': now, 'status': 'partial', 'missing_reasons': []}

    def fetch(op, params, name):
        try:
            items = _items(seller_read(store, op, params))
            data['sources'][name] = {'source': 'mcp', 'operation_id': op, 'store': store,
                                     'observed_at': now, 'status': 'ok', 'retrieved': len(items),
                                     'completeness': 'requested_objects_only', 'pages': 1}
            return items
        except AdapterError as exc:
            reason = str(exc)
            data['sources'][name] = {'source': 'mcp', 'operation_id': op, 'store': store,
                                     'status': 'partial', 'missing_reason': reason}
            data['missing_reasons'].append(name + ':' + reason)
            return None

    base = fetch(BASE, query, 'base')
    if base is None:
        return data
    # Never infer correlation from response order or silently accept OR-matched conflicts.
    for item in base:
        normalized = {'store': store, 'product_id': _pid(item),
                      'sku': str(item['sku']) if item.get('sku') is not None else None,
                      'offer_id': item.get('offer_id'), 'title': item.get('name', item.get('title')),
                      'raw': copy.deepcopy(item)}
        if not normalized['product_id'] or any(normalized[k] not in values for k, values in query.items()):
            data['missing_reasons'].append('identifier_conflict_or_unassociated_product')
            continue
        data['products'].append(normalized)
    for key, values in query.items():
        found = {p[key] for p in data['products']}
        if any(v not in found for v in values):
            data['missing_reasons'].append(key + ':requested_identifier_unresolved')
    pids = list(dict.fromkeys(p['product_id'] for p in data['products']))
    if not pids:
        data['missing_reasons'].append('product_not_found')
        return data
    if len(pids) != len(data['products']):
        data['products'] = []
        data['missing_reasons'].append('ambiguous_duplicate_product')
        return data
    if command == 'product show':
        for name, op, selected in (('attributes', ATTRS, bool(set(fields) & {'attrs', 'description'})),
                                   ('prices', PRICES, 'prices' in fields), ('stocks', STOCKS, 'stocks' in fields)):
            if not selected:
                continue
            items = fetch(op, {'filter': {'product_id': pids}, 'limit': 100}, name)
            if items is None:
                continue
            found = set()
            for item in items:
                pid = _pid(item)
                matches = [p for p in data['products'] if p['product_id'] == pid]
                if len(matches) != 1:
                    data['missing_reasons'].append(name + ':unassociated_item')
                    continue
                product = matches[0]
                record = {k: product[k] for k in ('store', 'sku', 'offer_id', 'product_id')}
                record['raw'] = copy.deepcopy(item)
                data[name].append(record)
                product[name] = copy.deepcopy(item)
                found.add(pid)
            if found != set(pids):
                data['missing_reasons'].append(name + ':requested_products_missing')
            if len(items) >= 100:
                data['missing_reasons'].append(name + ':pagination_not_proven')
    data['missing_reasons'] = list(dict.fromkeys(data['missing_reasons']))
    data['status'] = 'partial' if data['missing_reasons'] else 'ok'
    data['completeness'] = 'partial' if data['missing_reasons'] else 'requested_objects_only'
    return data
