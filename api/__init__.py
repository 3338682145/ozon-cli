"""Offline API discovery, explicit read-only request construction and report snapshots."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import re
from pathlib import Path
from urllib.parse import quote, urlencode

__all__ = ['COMMANDS', 'handle', 'build_request', 'execute_readonly', 'classify_error']
_API_OPTIONS = ['api', 'mcp-root', 'query', 'path', 'method', 'workflow', 'params', 'params-file', 'path-params', 'query-params', 'limit', 'max-pages', 'cursor', 'source']
COMMANDS = {}
for verb in ('search', 'describe', 'workflow', 'call', 'doctor'):
    COMMANDS['api ' + verb] = {'id': {'call': 'A02', 'doctor': 'A03'}.get(verb, 'A01'), 'mode': 'R', 'help': '本地发现/安全只读；例 api ' + verb + ' --api seller --mcp-root ./snapshot --method GetInfo；JSON 参数用 --params 或 --params-file（二选一），默认不联网；仅 api call 显式 --source mcp 接核准 Seller 只读适配', 'options': list(_API_OPTIONS)}
COMMANDS['api doctor']['help'] += '；只读探测例 api doctor --api seller --store S --live seller，仅消费 core 提供的 seller/info 证据，不验证店铺别名、套餐或其他权限'
for verb in ('list', 'status', 'download', 'create'):
    COMMANDS['report ' + verb] = {'id': 'A04', 'mode': 'W' if verb == 'create' else 'R', 'help': '本地报表快照；例 report ' + verb + ' --type sales --report-id 001；create 用 --filters JSON 且只预览，不创建任务', 'options': ['type', 'report-id', 'filters', 'limit', 'max-pages', 'cursor', 'timeout', 'interval']}

# Reviewed semantic allowlist, NOT a general GET/POST heuristic.
_SAFE = {
    ('seller', 'POST', '/v1/seller/info'),
    ('seller', 'POST', '/v3/product/info/list'),
    ('seller', 'POST', '/v4/product/info/attributes'),
    ('seller', 'POST', '/v4/product/info/stocks'),
    ('seller', 'POST', '/v5/product/info/prices'),
    ('seller', 'POST', '/v1/product/import/info'),
    ('seller', 'POST', '/v1/report/info'),
    ('seller', 'POST', '/v1/report/list'),
    ('performance', 'GET', '/api/client/campaign'),
    ('performance', 'GET', '/api/client/statistics/{UUID}'),
}
_FORBIDDEN = {'apply', 'confirm', 'confirmation', 'confirm_stdin', 'execute', 'force', 'yes', 'authorization', 'client_id', 'api_key', 'access_token', 'client_secret', 'password'}


def _one(value, name, required=False):
    if isinstance(value, list) or isinstance(value, (dict, bool)):
        raise ValueError(name + ' 必须是单值')
    if required and (value is None or value == ''):
        raise ValueError('缺少 ' + name)
    return value


def _object(value, name):
    if value is None:
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError) as exc:
            raise ValueError(name + ' 必须为 JSON 对象') from exc
    if not isinstance(value, dict):
        raise ValueError(name + ' 必须为 JSON 对象')
    _check_nested(value)
    return copy.deepcopy(value)


def _check_nested(value):
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = re.sub(r'[-\s]', '_', str(key)).lower()
            if normalized in _FORBIDDEN or normalized.startswith('confirm'):
                raise ValueError('禁止确认、执行或凭据字段')
            _check_nested(child)
    elif isinstance(value, list):
        for child in value:
            _check_nested(child)


def _positive(value, default, name):
    if value is None:
        return default
    if isinstance(value, bool) or not re.fullmatch(r'[1-9][0-9]*', str(value)):
        raise ValueError(name + ' 必须是正整数')
    return int(value)


def _source_file(options, relative):
    """Locate data only; never import MCP code or inspect config/credentials."""
    root = _one(options.get('mcp_root'), 'mcp-root')
    if root is None:
        from ozon_runtime import get_path
        root = get_path('OZON_CLI_MCP_ROOT')
    if root is not None:
        base = Path(root).expanduser()
        roots = [base, base / 'src' / 'ozon_mcp']
    else:
        roots = [Path.home() / 'work' / 'ozon-mcp' / 'src' / 'ozon_mcp']
        try:
            installed = importlib.util.find_spec('ozon_mcp')
        except (ImportError, ValueError, AttributeError):
            installed = None
        if installed and installed.submodule_search_locations:
            roots.extend(Path(p) for p in installed.submodule_search_locations)
    for base in roots:
        candidate = base / relative
        if candidate.is_file():
            return candidate
    return None


def _load(options):
    api = _one(options.get('api', 'seller'), 'api', True)
    if api not in ('seller', 'performance'):
        raise ValueError('api 仅 seller 或 performance')
    file = _source_file(options, Path('data') / ('seller_swagger.json' if api == 'seller' else 'perf_swagger.json'))
    if file is None:
        return api, None, None
    try:
        spec = json.loads(file.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError('无法读取本地 Swagger') from exc
    if not isinstance(spec, dict) or not isinstance(spec.get('paths'), dict):
        raise ValueError('Swagger 缺少 paths 对象')
    return api, spec, str(file)


def _operations(spec):
    for path, methods in spec['paths'].items():
        if not isinstance(methods, dict):
            continue
        for http, operation in methods.items():
            if http.lower() in ('get', 'post', 'put', 'delete', 'patch', 'head', 'options') and isinstance(operation, dict):
                yield path, http.upper(), operation, methods.get('parameters', [])


def _resolve(spec, method=None, path=None):
    found = [(p, h, op, inherited) for p, h, op, inherited in _operations(spec)
             if (path is None or p == path) and (method is None or method in (op.get('operationId'), h, h.lower()))]
    if len(found) != 1:
        raise ValueError('方法不存在或不唯一；请指定 operationId 或 --path 与 --method')
    return found[0]


def _safe(api, path, http, op):
    # Unknown/write classifications override even reviewed paths.
    mode = op.get('x-cli-mode')
    if mode is not None and mode != 'R':
        return False
    # External Swagger extensions can restrict, but never grant trust.
    return (api, http, path) in _SAFE


def _deref(spec, value):
    if isinstance(value, dict) and '$ref' in value:
        ref = value['$ref']
        if not isinstance(ref, str) or not ref.startswith('#/'):
            raise ValueError('仅支持文档内引用')
        node = spec
        try:
            for part in ref[2:].split('/'):
                node = node[part.replace('~1', '/').replace('~0', '~')]
        except (KeyError, TypeError) as exc:
            raise ValueError('未解析的 schema 引用') from exc
        return node
    return value


def build_request(spec, api, method=None, *, path=None, params=None, path_params=None, query_params=None, store=None):
    """Build a relative request; never resolves hosts, credentials or network transports."""
    if api not in ('seller', 'performance'):
        raise ValueError('未知 API')
    p, http, op, inherited = _resolve(spec, method, path)
    if not _safe(api, p, http, op):
        raise ValueError('方法未明确列为安全只读，禁止调用')
    params = _object(params, 'params')
    pp = _object(path_params, 'path-params')
    qp = _object(query_params, 'query-params')
    variables = set(re.findall(r'\{([^{}]+)\}', p))
    if set(pp) != variables:
        raise ValueError('路径变量缺失或多余')
    for name in variables:
        val = _one(pp[name], name, True)
        p = p.replace('{' + name + '}', quote(str(val), safe=''))
    if http in ('GET', 'HEAD'):
        if set(params) & set(qp):
            raise ValueError('查询参数重复')
        qp = {**params, **qp}
        body = None
    else:
        body = params
    for item in list(inherited) + list(op.get('parameters', [])):
        item = _deref(spec, item)
        where, name = item.get('in'), item.get('name')
        # Seller identity headers are injected by the managed transport only.
        # Never accept their values from params or reflect them in requests.
        # Other headers (including required unknown ones) retain fail-closed validation.
        if (api == 'seller' and where == 'header' and isinstance(name, str)
                and name.lower() in ('client-id', 'api-key')):
            continue
        target = {'path': pp, 'query': qp, 'body': body}.get(where)
        if item.get('required') and (target is None or (where != 'body' and name not in target)):
            raise ValueError('缺少必填参数 ' + str(name))
        if where == 'body' and body is not None:
            schema = _deref(spec, item.get('schema', {}))
            for key in schema.get('required', []):
                if key not in body:
                    raise ValueError('缺少必填体字段 ' + key)
    rb = _deref(spec, op.get('requestBody', {}))
    if rb:
        schema = _deref(spec, rb.get('content', {}).get('application/json', {}).get('schema', {}))
        for key in schema.get('required', []):
            if body is None or key not in body:
                raise ValueError('缺少必填体字段 ' + key)
    for value in qp.values():
        values = value if isinstance(value, list) else [value]
        if any(isinstance(v, (dict, list)) or v is None for v in values):
            raise ValueError('查询值仅支持标量或标量列表')
    query = urlencode(qp, doseq=True)
    return {'api': api, 'store': _one(store, 'store', True), 'method': http, 'path': p,
            'query': qp, 'url': p + ('?' + query if query else ''), 'body': body, 'operation_id': op.get('operationId')}


def classify_error(code=None, reason=None):
    if reason in ('missing_credentials', 'store_mismatch', 'subscription_insufficient', 'version_unsupported', 'timeout'):
        return reason
    return {401: 'missing_credentials', 403: 'permission_denied', 404: 'version_unsupported', 429: 'rate_limited'}.get(code, 'server_error' if isinstance(code, int) and code >= 500 else 'request_failed')


def execute_readonly(spec, api, method=None, *, transport=None, max_pages=1, limit=100, cursor=None, **kwargs):
    """Inject transport(request)->{status_code,data,next_cursor,total}. No retries or implicit transport."""
    max_pages = _positive(max_pages, 1, 'max-pages')
    limit = _positive(limit, 100, 'limit')
    base = build_request(spec, api, method, **kwargs)
    if transport is None:
        return {'status': 'partial', 'request': base, 'source': 'request_builder', 'missing_reason': 'transport_unavailable', 'pages': 0, 'items': []}
    results, seen = [], set()
    pages, total = 0, None
    while pages < max_pages:
        req = copy.deepcopy(base)
        target = req['query'] if req['method'] in ('GET', 'HEAD') else req['body']
        target['limit'] = limit
        if cursor is not None:
            target['cursor'] = cursor
        query = urlencode(req['query'], doseq=True)
        req['url'] = req['path'] + ('?' + query if query else '')
        try:
            response = transport(req)
        except (TimeoutError, OSError):
            return {'status': 'partial', 'items': results, 'pages': pages, 'missing_reason': 'transport_timeout_or_error', 'source': 'injected_readonly_transport'}
        if not isinstance(response, dict):
            raise ValueError('传输响应必须为对象')
        if response.get('status_code', 200) != 200:
            return {'status': 'partial', 'items': results, 'pages': pages, 'missing_reason': classify_error(response.get('status_code'), response.get('reason')), 'source': 'injected_readonly_transport'}
        pages += 1
        payload = response.get('data')
        results.append(payload)
        total = response.get('total', total)
        nxt = response.get('next_cursor')
        if nxt in (None, ''):
            return {'status': 'ok', 'items': results, 'pages': pages, 'total': total, 'total_basis': 'transport_reported' if total is not None else 'unknown', 'source': 'injected_readonly_transport'}
        marker = json.dumps(nxt, sort_keys=True)
        if marker in seen or nxt == cursor:
            reason = 'repeated_cursor'
            break
        if payload in (None, [], {}):
            reason = 'empty_page_with_cursor'
            break
        seen.add(marker)
        cursor = nxt
    else:
        reason = 'max_pages'
    return {'status': 'partial', 'items': results, 'pages': pages, 'total': total, 'missing_reason': reason, 'next_cursor': cursor, 'source': 'injected_readonly_transport'}


def _workflow(options):
    path = _source_file(options, Path('knowledge') / 'workflows.yaml')
    if path is None:
        return {'status': 'partial', 'source': None, 'missing_reason': 'workflow_source_unavailable', 'executable': False}
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        raise ValueError('无法读取本地 workflow') from exc
    selector = _one(options.get('workflow'), 'workflow')
    # Actual MCP format: unindented list items. Preserve each complete block.
    starts = list(re.finditer(r'^- name:[ \t]*([^\r\n]+)[ \t]*\r?$', text, re.MULTILINE))
    blocks = []
    for i, match in enumerate(starts):
        name = match.group(1).strip()
        if len(name) >= 2 and name[0] == name[-1] and name[0] in ('\"', "'"):
            name = name[1:-1]
        if selector is None or name == selector:
            end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
            blocks.append(text[match.start():end])
    if selector is not None and len(blocks) != 1:
        return {'status': 'partial', 'source': str(path), 'missing_reason': 'workflow_not_found' if not blocks else 'workflow_name_ambiguous', 'executable': False}
    if selector is not None:
        text = blocks[0]
    return {'status': 'ok', 'source': str(path), 'format': 'yaml', 'content': text, 'selector': selector, 'executable': False, 'execution_reason': 'documentation_only_no_workflow_executor', 'version': hashlib.sha256(text.encode()).hexdigest()}


def _reports(command, o, data):
    kind = _one(o.get('type'), 'type', True)
    store = _one(o.get('store'), 'store', True)
    rid = _one(o.get('report_id'), 'report-id', command in ('report status', 'report download'))
    records = data.get('reports')
    if records is not None and not isinstance(records, list):
        raise ValueError('reports 必须为列表')
    matches = [copy.deepcopy(r) for r in (records or []) if r.get('store') == store and r.get('type') == kind and (rid is None or str(r.get('report_id')) == str(rid))]
    if command == 'report create':
        filters = _object(o.get('filters'), 'filters')
        if o.get('filters') is None:
            raise ValueError('缺少 filters（允许显式 {}）')
        if records is None:
            return {'status': 'blocked', 'missing_reason': 'existing_report_snapshot_required', 'source': 'fixture.reports'}
        duplicates = [r['report_id'] for r in matches if r.get('filters') == filters and r.get('state') not in ('failed', 'expired')]
        if duplicates:
            return {'status': 'skipped', 'report_ids': duplicates, 'reason': 'reuse_existing_report', 'source': 'fixture.reports'}
        return {'status': 'preview', 'before': {'existing_report_ids': [r.get('report_id') for r in matches]}, 'after': {'type': kind, 'filters': filters, 'state': 'requested'}, 'impact': {'store': store, 'server_tasks_created': 1, 'side_effects': ['创建异步报表任务'], 'reversible': False, 'readback': 'report status --report-id <返回ID>', 'dependency': 'platform_adapter_unavailable'}, 'request': {'action': 'report.create', 'store': store, 'type': kind, 'filters': filters}, 'source': 'fixture.reports', 'missing_reason': 'no_platform_sender'}
    if not matches and command != 'report list':
        return {'status': 'partial', 'report_id': rid, 'source': 'fixture.reports', 'missing_reason': 'report_not_found'}
    if command == 'report list':
        limit = _positive(o.get('limit'), 100, 'limit')
        pages = _positive(o.get('max_pages'), 1, 'max-pages')
        cursor = o.get('cursor', '0')
        if not re.fullmatch(r'[0-9]+', str(cursor)):
            raise ValueError('本地 cursor 必须为非负偏移')
        start = int(cursor)
        end = start + limit * pages
        return {'status': 'partial' if records is None or end < len(matches) else 'ok', 'items': matches[start:end], 'total': len(matches) if records is not None else None, 'total_basis': 'local_snapshot_only', 'pages': (len(matches[start:end]) + limit - 1) // limit, 'next_cursor': str(end) if end < len(matches) else None, 'missing_reason': 'snapshot_unavailable' if records is None else ('max_pages' if end < len(matches) else None), 'source': 'fixture.reports'}
    if len(matches) != 1:
        raise ValueError('报表 ID 不唯一')
    record = matches[0]
    state = record.get('state', 'unknown')
    status = 'failed' if state == 'failed' else ('ok' if state == 'ready' else 'pending')
    if command == 'report download':
        if state == 'expired':
            return {'status': 'pending', 'report_id': rid, 'missing_reason': 'download_expired_recheck_existing_id', 'source': 'fixture.reports'}
        if state != 'ready' or 'content' not in record:
            return {'status': status if status != 'ok' else 'partial', 'report_id': rid, 'state': state, 'missing_reason': 'download_not_available', 'source': 'fixture.reports'}
        return {'status': 'ok', 'report_id': rid, 'content': record['content'], 'observed_at': record.get('observed_at'), 'source': 'fixture.reports', 'network_requests': 0}
    return {'status': status, 'report': record, 'report_id': rid, 'source': 'fixture.reports', 'missing_reason': 'no_polling_transport' if status == 'pending' else None}


_MCP_OPERATIONS = {
    'ProductAPI_GetProductInfoList': '/v3/product/info/list',
    'ProductAPI_GetProductAttributesV4': '/v4/product/info/attributes',
    'ProductAPI_GetProductInfoStocks': '/v4/product/info/stocks',
    'ProductAPI_GetProductInfoPrices': '/v5/product/info/prices',
}


def _mcp_call(request):
    op = request['operation_id']
    if (request['api'] != 'seller' or request['method'] != 'POST'
            or op not in _MCP_OPERATIONS or _MCP_OPERATIONS[op] != request['path']
            or request['query']):
        raise ValueError('MCP 仅支持核准的四个 Seller POST 方法/路径配对，且禁止查询参数')
    try:
        from readonly_mcp import call, AdapterError
    except ImportError:
        return {'status': 'partial', 'source': 'mcp', 'missing_reason': 'readonly_adapter_unavailable', 'network_requests': 0}
    try:
        response = call(request['store'], op, request['body'])
    except ValueError:
        raise
    except AdapterError as exc:
        return {'status': 'partial', 'source': 'mcp', 'missing_reason': str(exc), 'network_requests': None}
    except Exception:
        return {'status': 'partial', 'source': 'mcp', 'missing_reason': 'readonly_adapter_failed', 'network_requests': None}
    return {'status': 'ok', 'source': 'mcp', 'store': request['store'], 'operation_id': op,
            'response': response, 'pages': 1, 'completeness': 'single_response_only'}


def _seller_doctor_probe(o, data):
    """Consume core's dedicated seller/info evidence; never call a transport."""
    store = o.get('store')
    if (o.get('live') != 'seller' or o.get('api') != 'seller'
            or not isinstance(store, str) or not store.strip()
            or o.get('source', 'offline') != 'offline'
            or any(o.get(k) is not None for k in
                   ('method', 'path', 'fixture', 'as_of', 'from', 'to', 'window'))):
        return {'status': 'blocked', 'source': 'core.seller_probe',
                'checks': [], 'missing_reason': 'seller_info_only_scope_required',
                'network_requests': 0}
    probe = data.get('seller_probe')
    if (not isinstance(probe, dict) or probe.get('available') is not True
            or probe.get('scope') != 'seller_info_only'):
        return {'status': 'blocked', 'source': 'core.seller_probe',
                'checks': [], 'missing_reason': 'seller_probe_evidence_unavailable',
                'network_requests': 0}
    # Fixed output only: do not reflect raw response, credentials, or claims
    # about identity, subscriptions, or permissions beyond this one endpoint.
    return {'status': 'ok', 'source': 'core.seller_probe', 'store': store,
            'scope': 'seller_info_only', 'network_requests': 1,
            'checks': [{'check': 'seller_info_readonly', 'status': 'ok',
                        'http_method': 'POST', 'path': '/v1/seller/info',
                        'live_probe': True}],
            'limitations': ['store_alias_not_verified', 'subscription_not_verified',
                            'other_permissions_not_probed']}


def handle(command, options, row, data):
    if command not in COMMANDS:
        raise ValueError('未知命令')
    o = {**options, **row}
    if command != 'report create' and o.get('apply'):
        raise ValueError('只读命令禁止 apply')
    if command.startswith('report '):
        for name in ('timeout', 'interval'):
            if o.get(name) is not None:
                _positive(o[name], 1, name)
        return _reports(command, o, data)
    selected_source = _one(o.get('source', 'offline'), 'source', True)
    if selected_source not in ('offline', 'mcp'):
        raise ValueError('source 仅 offline 或 mcp')
    if selected_source == 'mcp':
        if command != 'api call' or options.get('source') != 'mcp':
            raise ValueError('MCP 只允许 api call 显式全局 --source mcp，禁止输入行触发')
        if data or any(source_options.get(k) is not None
                       for source_options in (options, o)
                       for k in ('fixture', 'as_of', 'from', 'to', 'window')):
            raise ValueError('MCP 当前读取禁止混用夹具或历史窗口')
        if any(o.get(k) for k in ('simulate', 'confirm_stdin', 'plan')):
            raise ValueError('只读 MCP 不接受执行或确认参数')
    if command == 'api doctor' and 'live' in o:
        return _seller_doctor_probe(o, data)
    if command == 'api workflow':
        return _workflow(o)
    api, spec, source = _load(o)
    if spec is None:
        return {'status': 'partial', 'source': source, 'missing_reason': 'swagger_source_unavailable', 'network_requests': 0}
    if command == 'api doctor':
        if o.get('method'):
            _resolve(spec, o['method'], o.get('path'))
        diagnostics = data.get('api_diagnostics', [])
        records = [r for r in diagnostics if r.get('api') == api and r.get('store') == o.get('store')]
        # Whitelist output fields; never echo diagnostics or credential material.
        checks = [{'reason': classify_error(r.get('status_code'), r.get('reason')), 'observed_at': r.get('observed_at'), 'source': 'fixture.api_diagnostics', 'live_probe': False} for r in records]
        return {'status': 'partial', 'checks': checks, 'missing_reason': 'not_probed', 'source': source, 'network_requests': 0}
    if command == 'api call':
        if o.get('params') is not None and o.get('params_file') is not None:
            raise ValueError('params 与 params-file 互斥')
        params = o.get('params')
        if o.get('params_file') is not None:
            filename = _one(o['params_file'], 'params-file', True)
            try:
                params = Path(filename).read_text(encoding='utf-8')
            except OSError as exc:
                raise ValueError('无法读取 params-file') from exc
        if not o.get('method') and not o.get('path'):
            raise ValueError('必须指定 method 或 path')
        if selected_source == 'mcp':
            _positive(o.get('limit'), 100, 'limit')
            if _positive(o.get('max_pages'), 1, 'max-pages') != 1 or o.get('cursor') is not None:
                raise ValueError('MCP 单次响应模式不支持自动分页或 cursor')
            request = build_request(spec, api, o.get('method'), path=o.get('path'), params=params,
                                    path_params=o.get('path_params'), query_params=o.get('query_params'), store=o.get('store'))
            return _mcp_call(request)
        return execute_readonly(spec, api, o.get('method'), path=o.get('path'), params=params, path_params=o.get('path_params'), query_params=o.get('query_params'), store=o.get('store'), limit=o.get('limit', 100), max_pages=o.get('max_pages', 1), cursor=o.get('cursor'))
    query = str(_one(o.get('query', ''), 'query')).casefold()
    if command == 'api describe':
        if not o.get('method') and not o.get('path'):
            raise ValueError('describe 必须指定 method 或 path')
        selected = [_resolve(spec, o.get('method'), o.get('path'))]
    else:
        selected = [(p, h, op, inherited) for p, h, op, inherited in _operations(spec) if (not o.get('path') or p == o['path']) and (not o.get('method') or o['method'] in (op.get('operationId'), h, h.lower())) and query in json.dumps([p, op.get('operationId'), op.get('summary'), op.get('description')], ensure_ascii=False).casefold()]
    items = [{'path': p, 'http_method': h, 'operation_id': op.get('operationId'), 'safe_readonly': _safe(api, p, h, op), 'schema': op, 'inherited_parameters': inherited, 'alternatives': op.get('x-alternatives', []), 'restrictions': op.get('x-restrictions', []), 'permission': 'not_probed'} for p, h, op, inherited in selected]
    limit = _positive(o.get('limit'), 100, 'limit')
    max_pages = _positive(o.get('max_pages'), 1, 'max-pages')
    cursor = str(_one(o.get('cursor', '0'), 'cursor'))
    if not cursor.isdigit():
        raise ValueError('本地 cursor 必须为非负偏移')
    start, capacity = int(cursor), limit * max_pages
    end = start + capacity
    return {'status': 'partial' if end < len(items) else 'ok', 'items': items[start:end], 'total': len(items), 'total_basis': 'local_swagger', 'pages': (len(items[start:end]) + limit - 1) // limit, 'next_cursor': str(end) if end < len(items) else None, 'missing_reason': 'max_pages' if end < len(items) else None, 'source': source, 'version': spec.get('info', {}).get('version'), 'index_sha256': hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest(), 'network_requests': 0}
