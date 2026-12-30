"""Read-only, bounded MCP gateway. No network fallback or credential discovery."""
from __future__ import annotations

import asyncio
import contracts
from read_status import read_failed
from windows import _cutoff, _date
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import importlib
import json
import math
import os
from pathlib import Path
import re
import runtime_config
import selectors
import subprocess
import tempfile
import threading
import time

from text_rules import has_control


_TIMEOUT = 30.0
_MAX_BYTES = 4 * 1024 * 1024
_MAX_PARAMS = 256 * 1024
_STDERR_LIMIT = 4096
_ENV_KEYS = ('OZON_CLIENT_ID', 'OZON_API_KEY', 'OZON_PERFORMANCE_CLIENT_ID',
             'OZON_PERFORMANCE_CLIENT_SECRET', 'OZON_CLI_STORE')
_OP = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,127}\Z')
# GET identities are closed; ordinary Seller POST authorization is data-driven.
_GETS = frozenset({'GetCampaignDailyStats', 'ListCampaigns',
                   'ListCampaignObjects', 'GetProductsV2', 'Promos'})
_WRITES = frozenset({
    'CreateProductCampaignCPCV2', 'ActivateCampaign', 'DeactivateCampaign',
    'PatchProductCampaign', 'AddProducts', 'UpdateProducts', 'DeleteProducts',
    'ProductAPI_ImportProductsV3', 'ProductImportPicturesV2',
    'ProductAPI_ProductArchive', 'ProductAPI_ProductUnarchive',
    'ProductAPI_ProductsStocksV2', 'ProductAPI_ImportProductsPrices',
    'ActionsProductsUpdate',
})
# Retired / promo-code-only operations remain blocked, including read aliases.
_EXCLUDED = {
    'PromosProductsActivate': '/v1/actions/products/activate',
    'ActionsProductsDeactivate': '/v2/actions/products/deactivate',
}
# Semantic reads are never authorized by the generic entrypoint or submit.
_MEMBERS = frozenset({'ActionsCandidates', 'ActionsProducts'})
_SUPPLY = {
    'SupplyOrderList': ('/v3/supply-order/list', frozenset({'filter', 'limit', 'sort_by'})),
    'SupplyOrderGet': ('/v3/supply-order/get', frozenset({'order_ids'})),
    'SupplyOrderBundle': ('/v1/supply-order/bundle', frozenset({'bundle_ids', 'limit'})),
}
_SUPPLY_HEURISTIC = contracts.SUPPLY_BUNDLE_REASON
_SUPPLY_STATES = frozenset({
    'DATA_FILLING', 'READY_TO_SUPPLY', 'ACCEPTED_AT_SUPPLY_WAREHOUSE',
    'IN_TRANSIT', 'ACCEPTANCE_AT_STORAGE_WAREHOUSE', 'REPORTS_CONFIRMATION_AWAITING',
    'REPORT_REJECTED', 'COMPLETED', 'REJECTED_AT_SUPPLY_WAREHOUSE', 'CANCELLED', 'OVERDUE',
})
_TRANSPORT_LOCK = threading.Lock()


def _remote_failure(payload):
    if isinstance(payload, dict):
        for obj in (payload, payload.get('error'), payload.get('response')):
            if not isinstance(obj, dict):
                continue
            for key in ('status_code', 'http_status', 'http_status_code', 'status'):
                status = obj.get(key)
                if type(status) in (int, str):
                    if str(status) == '401':
                        return 'authentication_failed'
                    if str(status) == '403':
                        return 'permission_denied'
    return 'upstream_failed'


def _stderr_failure(tail):
    """Untrusted bytes may only select a fixed machine error code."""
    text = tail.lower()
    if re.search(rb'certificate[_ ]verify[_ ]failed|sslcertverificationerror|'
                 rb'self[- ]signed certificate|certificate has expired', text):
        return 'mcp_certificate_error'
    if re.search(rb'\bunauthorized\b|authentication failed|invalid[_ -](?:api[_ -]?key|client|credentials)|'
                 rb'http(?:/[\d.]+)? 401\b', text):
        return 'authentication_failed'
    if re.search(rb'\bforbidden\b|http(?:/[\d.]+)? 403\b', text):
        return 'permission_denied'
    if re.search(rb'timed out|timeout(?:error)?\b|deadline exceeded', text):
        return 'mcp_timeout'
    if re.search(rb'modulenotfounderror|importerror|no module named|bad interpreter|failed to start', text):
        return 'mcp_launch_failed'
    return None


def _fail(reason=None):
    if reason:
        from machine import report_failure
        report_failure(reason)
    raise ValueError('Gateway request rejected') from None


def _permissions():
    # Fixed sibling only; neither environment nor caller can supply a path.
    path = Path(__file__).absolute().with_name('permissions.json')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as source:
        import stat
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            _fail()
        raw = source.read(65537)
    if len(raw) > 65536:
        _fail()
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _fail()
            result[key] = value
        return result
    table = _json_object(json.loads(raw, object_pairs_hook=unique))
    for op, entry in table.items():
        _operation(op)
        if type(entry) is not list or len(entry) != 3 or any(type(x) is not str for x in entry):
            _fail()
    return table


def _permission(op):
    table = _permissions()
    if op not in table:
        _fail()
    api, method, route = table[op]
    if op in _WRITES or op in _MEMBERS or op in _EXCLUDED or op == 'SupplyOrderBundle':
        _fail()
    if route in _EXCLUDED.values() or route == _SUPPLY['SupplyOrderBundle'][0]:
        _fail()
    # An alias must never reach a dedicated write/member route, including
    # concrete instances of a reserved template, regardless of API label.
    for reserved in _WRITES | _MEMBERS:
        reserved_route = contracts.METHODS[reserved][2]
        pattern = re.escape(reserved_route).replace(r'\{campaignId\}', r'[^/]+')
        if re.fullmatch(pattern, route):
            _fail()
    if method == 'GET':
        if op not in _GETS or contracts.METHODS.get(op) != (api, method, route, 'read'):
            _fail()
    else:
        if (api != 'seller' or method != 'POST'
                or not re.fullmatch(r'/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', route)):
            _fail()
        if op in contracts.METHODS and contracts.METHODS[op] != (api, method, route, 'read'):
            _fail()
    return api, method, route


def approved(op):
    """Return whether the fixed local permission file approves this operation."""
    try:
        _operation(op)
        _permission(op)
        return True
    except Exception:
        return False


def _operation(op):
    if not isinstance(op, str) or not _OP.fullmatch(op):
        _fail()


def _json_object(value):
    if not isinstance(value, dict):
        _fail()
    return value


def _bounded(value, depth=0, path=()):
    if depth > 12:
        _fail()
    if value is None or type(value) in (bool, int):
        if type(value) is int and abs(value) > 2**63 - 1:
            _fail()
        return
    if type(value) is float:
        if not math.isfinite(value):
            _fail()
        return
    if isinstance(value, str):
        multiline = path == ('items', 0, 'attributes', 4191, 'values', 0, 'value')
        if len(value) > 16384 or has_control(value, allow_lf=multiline):
            _fail()
        return
    if type(value) is list:
        if len(value) > 1000:
            _fail()
        for item in value:
            attr = item.get('id') if path and path[-1] == 'attributes' and type(item) is dict else None
            _bounded(item, depth + 1, path + (attr if type(attr) is int else 0,))
        return
    if type(value) is dict:
        if len(value) > 64:
            _fail()
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 128:
                _fail()
            _bounded(item, depth + 1, path + (key,))
        return
    _fail()


POSTING_ACCRUALS = 'GetFinanceAccrualPostings'
FBS_INDEX = 'RatingAPI_ListFBSRatingIndexPostingsV1'


def _identifier(value):
    return isinstance(value, str) and bool(value) and not re.search(r'\s', value) and not has_control(value)


def _posting_query(op, params):
    scope = params
    if op == FBS_INDEX:
        scope = params.get('filter')
        if (type(scope) is not dict or set(scope) - {'date_from', 'date_to', 'posting_numbers'}
                or 'limit' not in params or not isinstance(params.get('cursor', ''), str)
                or _cutoff(scope.get('date_from')) > _cutoff(scope.get('date_to'))):
            _fail()
        if 'posting_numbers' not in scope:
            return
    numbers = scope.get('posting_numbers')
    if (type(numbers) is not list or not 1 <= len(numbers) <= (200 if op == POSTING_ACCRUALS else 1000)
            or not all(map(_identifier, numbers)) or len(set(numbers)) != len(numbers)):
        _fail()


def rating_page(data):
    """Only this operation uses errors as the business collection."""
    if (type(data) is not dict or {'code', 'message', 'error'} & data.keys()
            or type(data.get('errors')) is not list
            or type(data.get('has_next')) is not bool or not isinstance(data.get('cursor', ''), str)
            or (data['has_next'] and not data.get('cursor', '').strip())):
        return False
    for row in data['errors']:
        if (read_failed(row) or {'code', 'message'} & row.keys()
                or not _identifier(row.get('posting_number'))
                or row.get('posting_error_type') not in ('UNSPECIFIED', 'SELLER_CANCELLATION', 'SELLER_DELAY')
                # The index may report zero with an empty currency. Never infer one.
                or not (_identifier(row.get('charge_price_currency_code'))
                        or (row.get('charge_price') == 0 and row.get('charge_price_currency_code') == ''))
                or type(row.get('charge_price')) not in (int, float)):
            return False
        try:
            _cutoff(row.get('error_at'))
        except ValueError:
            return False
    return True


def _posting_response(op, params, data):
    if op == FBS_INDEX:
        numbers = params['filter'].get('posting_numbers')
        if (not rating_page(data) or read_failed({k: v for k, v in data.items() if k != 'errors'})
                or len(data['errors']) > params['limit']
                or (data['has_next'] and data['cursor'] == params.get('cursor'))
                or (numbers and any(row['posting_number'] not in numbers for row in data['errors']))):
            _fail()
        return
    groups = data.get('posting_accruals')
    if read_failed(data) or type(groups) is not list:
        _fail()
    pending = set(params['posting_numbers'])
    for group in groups:
        if (read_failed(group) or not _identifier(group.get('posting_number'))
                or group['posting_number'] not in pending
                or type(group.get('accruals')) is not list):
            _fail()
        pending.remove(group['posting_number'])
        for row in group['accruals']:
            money = _json_object(_json_object(row).get('accrued'))
            _date(row.get('accrual_date'))
            if (read_failed(row) or read_failed(money) or type(row.get('type_id')) is not int
                    or not _identifier(money.get('currency')) or not isinstance(money.get('amount'), str)
                    or not re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', money['amount'])):
                _fail()
    if pending:
        _fail()


class _ToolError(ValueError):
    """A valid MCP error response with a known or generic upstream cause."""


def _unpack(result):
    _json_object(result)
    if result.get('isError'):
        raise _ToolError(_remote_failure(result.get('structuredContent')))
    if 'structuredContent' in result:
        return _json_object(result['structuredContent'])
    content = result.get('content')
    if not isinstance(content, list) or len(content) != 1:
        _fail()
    item = _json_object(content[0])
    if item.get('type') != 'text' or not isinstance(item.get('text'), str):
        _fail()
    return _json_object(json.loads(item['text']))


def _supply_raw(raw):
    """Validate wire JSON before MCP's permissive response.json() sees it."""
    if len(raw) > _MAX_BYTES:
        _fail()

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                _fail()
            value[key] = item
        return value

    def constant(_):
        _fail()

    def finite(text):
        value = float(text)
        if not math.isfinite(value):
            _fail()
        return value

    _json_object(json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                            parse_constant=constant, parse_float=finite))


class _Session:
    """One stdio MCP child per Gateway, never a shell."""

    def __init__(self, env):
        self.env = env
        self.proc = None
        self.cwd = None
        self.selector = None
        self.buffer = bytearray()
        self.stderr_tail = bytearray()
        self.counter = 0

    def start(self):
        if self.proc is not None:
            return
        self.cwd = tempfile.TemporaryDirectory(prefix='ozon-cli-')
        try:
            self.proc = subprocess.Popen(
                [str(runtime_config.mcp_bin())],
                cwd=self.cwd.name, env=self.env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True, bufsize=0,
            )
            os.set_blocking(self.proc.stderr.fileno(), False)
            os.set_blocking(self.proc.stdout.fileno(), False)
            os.set_blocking(self.proc.stdin.fileno(), False)
            self.selector = selectors.DefaultSelector()
            self.selector.register(self.proc.stdout, selectors.EVENT_READ)
            self.selector.register(self.proc.stderr, selectors.EVENT_READ)
            result = self.rpc('initialize', {
                'protocolVersion': '2024-11-05', 'capabilities': {},
                'clientInfo': {'name': 'ozon-cli', 'version': '1'},
            })
            if result.get('protocolVersion') != '2024-11-05':
                _fail()
            self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'}, time.monotonic() + _TIMEOUT)
        except Exception as exc:
            self._reject(exc, 'mcp_launch_failed' if self.proc is None else 'mcp_protocol_error')

    def _read_stderr(self):
        try:
            chunk = os.read(self.proc.stderr.fileno(), _STDERR_LIMIT)
        except BlockingIOError:
            return None
        if not chunk:
            return False
        del self.stderr_tail[:max(0, len(self.stderr_tail) + len(chunk) - _STDERR_LIMIT)]
        self.stderr_tail.extend(chunk)
        return True

    def _drain_stderr(self):
        # stdout can be delivered first. Catch up on pending stderr, limiting
        # work to 1 MiB even if a descendant keeps the pipe open.
        for _ in range(1024 * 1024 // _STDERR_LIMIT):
            if not self._read_stderr():
                break

    def _wait(self, selector, deadline):
        # Drain during both sends and receives. One chunk per turn keeps
        # continuous stderr from starving the protocol or its deadline.
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            ready = False
            for key, _ in selector.select(remaining):
                if key.fileobj is self.proc.stderr:
                    if self._read_stderr() is False:
                        selector.unregister(key.fileobj)
                else:
                    ready = True
            if ready:
                return

    def _reject(self, exc, reason='mcp_protocol_error'):
        if isinstance(exc, TimeoutError):
            reason = 'mcp_timeout'
        elif isinstance(exc, (ConnectionError, EOFError)):
            reason = 'mcp_disconnected'
        elif isinstance(exc, _ToolError):
            reason = exc.args[0]
        try:
            # Actual deadlines and structured HTTP denials trump log hints.
            if self.selector is not None and reason in {
                    'mcp_disconnected', 'mcp_protocol_error', 'upstream_failed'}:
                self._drain_stderr()
                reason = _stderr_failure(self.stderr_tail) or reason
        finally:
            self.close()
        _fail(reason)

    def send(self, message, deadline):
        data = json.dumps(message, ensure_ascii=False, allow_nan=False).encode() + b'\n'
        if len(data) > _MAX_PARAMS + 4096:
            _fail()
        view = memoryview(data)
        with selectors.DefaultSelector() as writable:
            writable.register(self.proc.stdin, selectors.EVENT_WRITE)
            writable.register(self.proc.stderr, selectors.EVENT_READ)
            while view:
                self._wait(writable, deadline)
                try:
                    count = os.write(self.proc.stdin.fileno(), view)
                except BlockingIOError:
                    continue
                if count <= 0:
                    _fail()
                view = view[count:]

    def line(self, deadline):
        while True:
            if b'\n' in self.buffer:
                raw, _, rest = self.buffer.partition(b'\n')
                self.buffer = bytearray(rest)
                return json.loads(raw)
            self._wait(self.selector, deadline)
            try:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
            except BlockingIOError:
                continue
            if not chunk:
                raise EOFError()
            self.buffer.extend(chunk)
            if len(self.buffer) > _MAX_BYTES:
                _fail()

    def rpc(self, method, params):
        if self.counter and self.selector is not None:
            self._drain_stderr()
        self.stderr_tail.clear()
        self.counter += 1
        ident = self.counter
        deadline = time.monotonic() + _TIMEOUT
        self.send({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params}, deadline)
        for _ in range(100):
            message = _json_object(self.line(deadline))
            if message.get('jsonrpc') != '2.0':
                _fail()
            if 'id' not in message and isinstance(message.get('method'), str):
                continue
            if type(message.get('id')) is not int or message['id'] != ident or 'error' in message:
                _fail()
            return _json_object(message.get('result'))
        _fail()

    def tool(self, name, arguments):
        try:
            self.start()
            result = _unpack(self.rpc('tools/call', {'name': name, 'arguments': arguments}))
            if name == 'ozon_call_method' and result.get('ok') is False:
                raise _ToolError(_remote_failure(result))
            return result
        except Exception as exc:
            self._reject(exc)

    def close(self):
        proc, self.proc = self.proc, None
        if self.selector is not None:
            self.selector.close()
            self.selector = None
        if proc is not None:
            try:
                # Kill the process group, including any descendants, on every exit.
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # macOS can report EPERM for an already exited child.
                    if proc.poll() is None:
                        raise
                proc.wait(timeout=2)
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()
        if self.cwd is not None:
            self.cwd.cleanup()
            self.cwd = None
        self.buffer.clear()
        self.stderr_tail.clear()


class Gateway:
    def __init__(self, store):
        if store is not None and (not isinstance(store, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', store)):
            _fail()
        self.store = store
        self._env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
        # No inherited proxy, PYTHONPATH, home config, PATH or unrelated secrets.
        self._session = _Session(dict(self._env))
        self._lock = threading.Lock()
        self._closed = False

    def __enter__(self):
        if self._closed:
            _fail()
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self._lock:
            self._closed = True
            self._session.close()
            self._env.clear()
            self._session.env.clear()

    def _tool(self, name, arguments):
        if self._closed:
            _fail()
        return self._session.tool(name, arguments)

    def search(self, query):
        try:
            if not isinstance(query, str) or not query.strip() or len(query) > 512 or any(ord(c) < 32 for c in query):
                _fail()
            with self._lock:
                return self._tool('ozon_search_methods', {'query': query})
        except Exception:
            raise ValueError('Gateway discovery failed') from None

    def describe(self, op):
        try:
            _operation(op)
            with self._lock:
                return self._tool('ozon_describe_method', {'operation_id': op})
        except Exception:
            raise ValueError('Gateway discovery failed') from None

    def _binding(self, api):
        if self.store is None or self._env.get('OZON_CLI_STORE') != self.store:
            _fail()
        keys = ('OZON_CLIENT_ID', 'OZON_API_KEY') if api == 'seller' else (
            'OZON_PERFORMANCE_CLIENT_ID', 'OZON_PERFORMANCE_CLIENT_SECRET')
        if not all(self._env.get(key, '').strip() for key in keys):
            _fail('authentication_failed')

    @staticmethod
    def _params(op, params):
        if type(params) is not dict:
            _fail()
        _bounded(params, path=() if op == 'ProductAPI_ImportProductsV3' else ('strict',))
        if len(json.dumps(params, ensure_ascii=False).encode()) > _MAX_PARAMS:
            _fail()
        if 'limit' in params and (type(params['limit']) is not int or not 1 <= params['limit'] <= 1000):
            _fail()
        if op in (POSTING_ACCRUALS, FBS_INDEX):
            _posting_query(op, params)
        if op == 'GetCampaignDailyStats':
            if not set(params).issubset(('dateFrom', 'dateTo', 'campaignIds')):
                _fail()
            for key in ('dateFrom', 'dateTo'):
                value = params.get(key)
                if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                    _fail()
                date.fromisoformat(value)
            if params['dateFrom'] > params['dateTo']:
                _fail()
            if 'campaignIds' in params:
                ids = params['campaignIds']
                if type(ids) is not list or not ids or any(
                    not (type(x) is int and x > 0 or isinstance(x, str) and re.fullmatch(r'[1-9][0-9]{0,18}', x))
                    for x in ids
                ):
                    _fail()

    @staticmethod
    def _supply_params(op, params):
        if op not in _SUPPLY:
            _fail()
        required = _SUPPLY[op][1]
        optional = ({'last_id', 'sort_dir'} if op == 'SupplyOrderList' else
                    {'last_id'} if op == 'SupplyOrderBundle' else set())
        if not required <= params.keys() or params.keys() - required - optional:
            _fail()
        if op == 'SupplyOrderGet':
            ids = params['order_ids']
            if type(ids) is not list or not 1 <= len(ids) <= 50 or any(
                    type(value) not in (int, str) or not re.fullmatch(r'[0-9]+', str(value))
                    or not 0 < int(value) < 2**63 for value in ids):
                _fail()
        elif op == 'SupplyOrderBundle':
            ids = params['bundle_ids']
            if (type(ids) is not list or len(ids) != 1 or type(ids[0]) is not str
                    or not ids[0] or len(ids[0]) > 256):
                _fail()
        else:
            filters = params['filter']
            if (type(filters) is not dict or set(filters) != {'states'}
                    or type(filters['states']) is not list or not filters['states']
                    or any(type(state) is not str or state not in _SUPPLY_STATES
                           for state in filters['states'])
                    or params['sort_by'] != 'ORDER_STATE_UPDATED_AT'
                    or params.get('sort_dir', 'DESC') != 'DESC'):
                _fail()
        if op != 'SupplyOrderGet' and (type(params['limit']) is not int
                                      or not 1 <= params['limit'] <= 100):
            _fail()
        if 'last_id' in params and (type(params['last_id']) is not str
                                     or len(params['last_id']) > 4096):
            _fail()

    @staticmethod
    def _supply_description(op, description):
        schema = description.get('request_schema')
        required = schema.get('required') if type(schema) is dict else None
        if (type(required) is not list or any(type(key) is not str for key in required)
                or len(required) != len(set(required)) or set(required) != _SUPPLY[op][1]):
            _fail()
        # The only semantic-read exception is this exact installed heuristic.
        if description.get('safety') != 'read' and not (
                op == 'SupplyOrderBundle' and description.get('safety') == 'write'
                and description.get('safety_reason') == _SUPPLY_HEURISTIC):
            _fail()

    @classmethod
    def _supply_get_wire_params(cls, op, description, params):
        # Only the installed SupplyOrderGet string/int64 wire contract needs
        # this adapter. Integer synthetic contracts and all other APIs remain
        # subject to the ordinary strict schema checks without coercion.
        if op != 'SupplyOrderGet':
            return params
        schema = description.get('request_schema')
        properties = schema.get('properties') if type(schema) is dict else None
        field = properties.get('order_ids') if type(properties) is dict else None
        items = field.get('items') if type(field) is dict else None
        if (field.get('type') if type(field) is dict else None) != 'array' or (
                type(items) is not dict or items.get('type') != 'string'
                or items.get('format') != 'int64'):
            return params
        cls._supply_params(op, params)
        return dict(params, order_ids=[str(value) for value in params['order_ids']])

    @staticmethod
    def _schema_params(description, params):
        # Only top-level names/required fields, not a second JSON Schema engine.
        schema = description.get('request_schema')
        if schema is None:
            if params:
                _fail()
            return
        if type(schema) is not dict:
            _fail()
        properties = schema.get('properties', {})
        required = schema.get('required', [])
        if (type(properties) is not dict or type(required) is not list
                or any(type(key) is not str for key in required)
                or not set(required).issubset(properties)
                or not set(params).issubset(properties)
                or not set(required).issubset(params)):
            _fail()

    @staticmethod
    def _parameter_value(value, schema):
        if type(schema) is not dict:
            _fail()
        kind = schema.get('type')
        if kind == 'integer':
            valid = type(value) is int
        elif kind == 'number':
            valid = type(value) in (int, float)
        elif kind == 'boolean':
            valid = type(value) is bool
        elif kind == 'string':
            valid = type(value) is str
        elif kind == 'array':
            valid = type(value) is list
        elif kind == 'object':
            valid = type(value) is dict
        else:
            valid = kind is None
        if not valid or ('enum' in schema and value not in schema['enum']):
            _fail()
        if kind == 'array':
            for item in value:
                Gateway._parameter_value(item, schema.get('items', {}))

    @classmethod
    def _split_params(cls, description, params):
        body = dict(params)
        query = {}
        path = description['path']
        parameters = description.get('parameters', [])
        if type(parameters) is not list:
            _fail()
        for parameter in parameters:
            if (type(parameter) is not dict or type(parameter.get('name')) is not str
                    or type(parameter.get('in')) is not str
                    or type(parameter.get('required', False)) is not bool):
                _fail()
        if contracts.unsupported_parameters(description):
            _fail()
        path_names = set()
        for parameter in parameters:
            name, location = parameter['name'], parameter['in']
            if location == 'path':
                # MCP may mark a template parameter optional. The route, not
                # that flag, makes it mandatory; identifier validation stays strict.
                path_names.add(name)
            if name not in body:
                if parameter.get('required') or location == 'path':
                    _fail()
                continue
            value = body.pop(name)
            cls._parameter_value(value, parameter.get('schema', {}))
            if location == 'path':
                # Decimal positive identifiers only: no bool, zero, signs, escapes or slashes.
                if not (type(value) is int and 0 < value <= 2**63 - 1
                        or type(value) is str and re.fullmatch(r'[1-9][0-9]{0,18}', value)
                        and int(value) <= 2**63 - 1):
                    _fail()
                path = path.replace('{campaignId}', str(value))
            else:
                query[name] = value
        if ('{' in path or '}' in path or
                ('{campaignId}' in description['path'] and path_names != {'campaignId'})):
            _fail()
        cls._schema_params(description, body)
        schema = description.get('request_schema') or {}
        for name, value in body.items():
            cls._parameter_value(value, schema.get('properties', {}).get(name, {}))
        if description['method'] == 'GET' and body:
            _fail()
        return path, body, query

    async def _request(self, api, method, path, body, query):
        # Redirection is process-global, so serialize it across Gateway instances.
        with _TRANSPORT_LOCK, open(os.devnull, 'w', encoding='utf-8') as sink, redirect_stdout(sink), redirect_stderr(sink):
            ratelimit = importlib.import_module('ozon_mcp.transport.ratelimit')
            if api == 'seller':
                transport = importlib.import_module('ozon_mcp.transport.seller')
                context = transport.SellerClient(
                    self._env['OZON_CLIENT_ID'], self._env['OZON_API_KEY'],
                    rate_limits=ratelimit.RateLimitRegistry())
            elif api == 'performance':
                transport = importlib.import_module('ozon_mcp.transport.performance')
                oauth = importlib.import_module('ozon_mcp.transport.oauth')
                token = oauth.PerformanceTokenManager(
                    self._env['OZON_PERFORMANCE_CLIENT_ID'], self._env['OZON_PERFORMANCE_CLIENT_SECRET'])
                context = transport.PerformanceClient(token, rate_limits=ratelimit.RateLimitRegistry())
            else:
                _fail()
            async with context as client:
                strict = (api == 'seller' and method == 'POST'
                          and path in {entry[0] for entry in _SUPPLY.values()})
                if not strict:
                    return await asyncio.wait_for(client.request(
                        method, path, json_body=body, params=query, with_retry=False), _TIMEOUT)
                # Only this SellerClient instance is changed. A missing transport
                # or an uninvoked hook must never silently fall back to MCP JSON.
                httpx = importlib.import_module('httpx')
                raw_client = getattr(context, '_client', None)
                if not isinstance(raw_client, httpx.AsyncClient):
                    _fail()
                hooks = raw_client.event_hooks.get('response')
                if type(hooks) is not list:
                    _fail()
                previous_redirects = raw_client.follow_redirects
                raw_client.follow_redirects = False
                seen = 0
                validated = False

                async def validate(response):
                    nonlocal seen, validated
                    seen += 1
                    validated = False
                    if seen != 1 or not 200 <= response.status_code < 300 or response.history:
                        _fail()
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > _MAX_BYTES:
                            _fail()
                        raw.extend(chunk)
                    payload = bytes(raw)
                    _supply_raw(payload)
                    # As in httpx.Response.aread(): keep the consumed body for
                    # the existing MCP parser, without an unbounded aread().
                    response._content = payload
                    validated = True

                hooks.insert(0, validate)
                try:
                    result = await asyncio.wait_for(client.request(
                        method, path, json_body=body, params=query, with_retry=False), _TIMEOUT)
                    if seen != 1 or not validated:
                        _fail()
                    return result
                finally:
                    hooks.remove(validate)
                    raw_client.follow_redirects = previous_redirects

    async def _performance(self, path, params):
        if path == '/api/client/statistics/daily':
            path += '/json'
        return await self._request('performance', 'GET', path, None, params)

    def _execute(self, op, params, mode):
        try:
            _operation(op)
            if mode == 'read':
                api, method, path = _permission(op)
                safety = 'read'
            elif mode == 'supply':
                if op not in _SUPPLY:
                    _fail()
                api, method, path = 'seller', 'POST', _SUPPLY[op][0]
                safety = 'read'
            else:
                if mode not in ('submit', 'members'):
                    _fail()
                table = _WRITES if mode == 'submit' else _MEMBERS
                if op not in table:
                    _fail()
                api, method, path, safety = contracts.METHODS[op]
            if mode == 'submit' and os.environ.get('OZON_LITE_ENABLE_WRITES') != '1':
                _fail()
            self._params(op, params)
            params = json.loads(json.dumps(params))
            self._params(op, params)
            if mode == 'supply':
                self._supply_params(op, params)
            with self._lock:
                if self._closed:
                    _fail()
                self._binding(api)
                description = _json_object(self._tool('ozon_describe_method', {'operation_id': op}))
                if mode == 'supply':
                    self._supply_description(op, description)
                    safety = description['safety']
                expected = {'operation_id': op, 'api': api, 'method': method, 'path': path, 'safety': safety}
                if any(description.get(key) != value for key, value in expected.items()):
                    _fail('contract_mismatch')
                if op not in contracts.METHODS:
                    # Manually approved POSTs have only a described JSON body:
                    # no query/header/path channel or incomplete discovery.
                    if (description.get('parameters') != []
                            or 'request_schema' not in description
                            or type(description.get('response_schemas')) not in (dict, list)
                            or not description['response_schemas']):
                        _fail()
                # Mandatory for every execution, including semantic-read members.
                contracts.require(op, description)
                if mode in ('read', 'supply'):
                    params = self._supply_get_wire_params(op, description, params)
                route, body, query = self._split_params(description, params)
                if mode == 'submit' and os.environ.get('OZON_LITE_ENABLE_WRITES') != '1':
                    _fail()
                if method == 'GET' and api == 'performance':
                    return _json_object(asyncio.run(self._performance(route, query)))
                if mode != 'read' or method == 'GET':
                    return _json_object(asyncio.run(self._request(
                        api, method, route, None if method == 'GET' else body, query)))
                # Preserve the real MCP process for approved Seller read POSTs.
                result = self._tool('ozon_call_method', {'operation_id': op, 'params': params})
                if result.get('ok') is not True:
                    _fail(_remote_failure(result))
                if op in (POSTING_ACCRUALS, FBS_INDEX):
                    try:
                        _posting_response(op, params, _json_object(result.get('response')))
                    except ValueError:
                        _fail('upstream_failed')
                return _json_object(result.get('response'))
        except Exception as exc:
            from machine import report_failure
            if isinstance(exc, TimeoutError):
                report_failure('mcp_timeout')
            elif isinstance(exc, ConnectionError):
                report_failure('mcp_disconnected')
            elif isinstance(exc, contracts.ContractError):
                report_failure('contract_mismatch')
            elif getattr(exc, 'status_code', None) is not None:
                report_failure(_remote_failure({'status_code': exc.status_code}))
            raise ValueError('Gateway call failed') from None

    def call(self, op, params):
        return self._execute(op, params, 'read')

    def submit(self, op, params):
        return self._execute(op, params, 'submit')

    def members(self, op, params):
        return self._execute(op, params, 'members')

    def supply(self, op, params):
        """Audited, bounded supply reads; never use MCP execution or retries."""
        return self._execute(op, params, 'supply')
