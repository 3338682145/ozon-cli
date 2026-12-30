"""Offline, explicit contract baselines; no automatic learning or transport calls."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat

# This inventory is deliberately independent of discovery and permissions.json.
_ROWS = """
ActionsAutoAddProductsListV2 seller POST /v2/actions/auto-add/products/list read
SellerAPI_SellerInfo seller POST /v1/seller/info read
ProductAPI_GetProductInfoList seller POST /v3/product/info/list read
ProductAPI_GetProductAttributesV4 seller POST /v4/product/info/attributes read
ProductAPI_GetProductInfoStocks seller POST /v4/product/info/stocks read
ProductAPI_GetProductInfoPrices seller POST /v5/product/info/prices read
SupplyOrderList seller POST /v3/supply-order/list read
SupplyOrderGet seller POST /v3/supply-order/get read
SupplyOrderBundle seller POST /v1/supply-order/bundle write
returnsList seller POST /v1/returns/list read
GetFinanceAccrualByDay seller POST /v1/finance/accrual/by-day read
GetFinanceAccrualPostings seller POST /v1/finance/accrual/postings read
RatingAPI_ListFBSRatingIndexPostingsV1 seller POST /v1/rating/index/fbs/posting/list read
GetFinanceAccrualTypes seller POST /v1/finance/accrual/types read
PostingAPI_GetFboPosting seller POST /v2/posting/fbo/get read
PostingAPI_GetFbsPostingV3 seller POST /v3/posting/fbs/get read
PostingFbsList seller POST /v4/posting/fbs/list read
PostingFboList seller POST /v3/posting/fbo/list read
GetCampaignDailyStats performance GET /api/client/statistics/daily read
ProductAPI_GetProductList seller POST /v3/product/list read
ListCampaigns performance GET /api/client/campaign read
ListCampaignObjects performance GET /api/client/campaign/{campaignId}/objects read
GetProductsV2 performance GET /api/client/campaign/{campaignId}/v2/products read
CreateProductCampaignCPCV2 performance POST /api/client/campaign/cpc/v2/product write
ActivateCampaign performance POST /api/client/campaign/{campaignId}/activate write
DeactivateCampaign performance POST /api/client/campaign/{campaignId}/deactivate write
PatchProductCampaign performance PATCH /api/client/campaign/{campaignId} write
AddProducts performance POST /api/client/campaign/{campaignId}/products write
UpdateProducts performance PUT /api/client/campaign/{campaignId}/products write
DeleteProducts performance POST /api/client/campaign/{campaignId}/products/delete destructive
ProductAPI_ImportProductsV3 seller POST /v3/product/import write
ProductAPI_GetImportProductsInfo seller POST /v1/product/import/info read
ProductImportPicturesV2 seller POST /v2/product/pictures/import write
ProductAPI_ProductArchive seller POST /v1/product/archive destructive
ProductAPI_ProductUnarchive seller POST /v1/product/unarchive destructive
ProductAPI_ProductInfoPicturesV2 seller POST /v2/product/pictures/info read
ProductAPI_ProductsStocksV2 seller POST /v2/products/stocks write
ProductAPI_GetProductInfoStocksByWarehouseFbsV2 seller POST /v2/product/info/stocks-by-warehouse/fbs read
ProductAPI_ImportProductsPrices seller POST /v1/product/import/prices write
Promos seller GET /v1/actions read
ActionsCandidates seller POST /v2/actions/candidates write
ActionsProducts seller POST /v2/actions/products write
ActionsProductsUpdate seller POST /v1/actions/products/update write
WarehouseListV2 seller POST /v2/warehouse/list read
"""
METHODS = {row[0]: tuple(row[1:]) for row in (line.split() for line in _ROWS.splitlines()) if row}
_META = ('operation_id', 'api', 'method', 'path', 'safety')
SUPPLY_BUNDLE_REASON = 'POST without read indicators (default-to-write)'
_EMPTY_RESPONSES = frozenset({'AddProducts', 'DeleteProducts', 'UpdateProducts'})
_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,127}\Z')
_TYPES = ('null', 'boolean', 'object', 'array', 'number', 'integer', 'string')
# Documentation is not part of a wire contract. Keep schema structure, not examples.
_ANNOTATIONS = {'title', 'description', 'example', 'examples', 'default', 'externalDocs', 'deprecated'}


class ContractError(ValueError):
    pass


def _reject(code, path=None):
    error = ContractError('Contract rejected: ' + code + ((' at ' + path) if path else ''))
    error.code = code
    error.path = path
    raise error from None


def _path(parent, key):
    return parent + '/' + str(key).replace('~', '~0').replace('/', '~1')


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _reject('duplicate_key')
        result[key] = value
    return result


def _invalid_constant(value):
    _reject('json_invalid')


def _finite_float(value):
    import math
    number = float(value)
    if not math.isfinite(number):
        _reject('json_invalid')
    return number


def _read_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            _reject('asset_invalid')
        raw = source.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        _reject('asset_too_large')
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant,
                      parse_float=_finite_float)


def _read(name):
    return _read_file(Path(__file__).absolute().with_name(name))


def _permissions():
    table = _read('permissions.json')
    if type(table) is not dict:
        _reject('permissions_invalid')
    for op in table:
        if not _NAME.fullmatch(op):
            _reject('permissions_invalid')
    return table


def _compact(value, depth=0):
    if depth > 64:
        _reject('schema_depth')
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            if key in _ANNOTATIONS:
                continue
            # Property names can themselves be "description" or "default".
            if key in ('properties', '$defs', 'definitions') and type(item) is dict:
                result[key] = {k: _compact(v, depth + 1) for k, v in item.items()}
            else:
                result[key] = _compact(item, depth + 1)
        return result
    if type(value) is list:
        return [_compact(item, depth + 1) for item in value]
    if value is None or type(value) in (str, int, float, bool):
        return value
    _reject('schema_invalid')


def _metadata(op, description):
    result = {key: description.get(key) for key in _META}
    if op == 'SupplyOrderBundle':
        # Preserve only the reviewed heuristic. Never export arbitrary MCP prose.
        reason = description.get('safety_reason')
        result['safety_reason'] = SUPPLY_BUNDLE_REASON if reason == SUPPLY_BUNDLE_REASON else None
    return result


def _description(op, description):
    if type(description) is not dict:
        _reject('description_missing')
    if op in METHODS:
        expected = dict(zip(_META, (op,) + METHODS[op]))
        for key, value in expected.items():
            if description.get(key) != value:
                _reject('identity_or_permission_changed', '/' + key)
    elif description.get('operation_id') != op:
        _reject('identity_changed')
    return _compact_description(op, description)


def _compact_description(op, description):
    """Check shape independently of identity so a changed route can still be diffed."""
    for key in ('request_schema', 'parameters', 'response_schemas'):
        if key not in description:
            _reject('description_incomplete', '/' + key)
    request, parameters, responses = (description[k] for k in ('request_schema', 'parameters', 'response_schemas'))
    if request is not None and type(request) is not dict:
        _reject('description_incomplete', '/request_schema')
    if type(parameters) is not list:
        _reject('description_incomplete', '/parameters')
    if (type(responses) not in (dict, list)
            or (not responses and not (op in _EMPTY_RESPONSES and type(responses) is dict))):
        _reject('description_incomplete', '/response_schemas')
    seen = set()
    for index, parameter in enumerate(parameters):
        if (type(parameter) is not dict or type(parameter.get('name')) is not str
                or type(parameter.get('in')) is not str):
            _reject('parameter_invalid', _path('/parameters', index))
        ident = (parameter['in'], parameter['name'])
        if ident in seen:
            _reject('parameter_duplicate', _path('/parameters', index))
        seen.add(ident)
    return {**_metadata(op, description),
            'request_schema': _compact(request), 'parameters': _compact(parameters),
            'response_schemas': _compact(responses)}


def _baseline():
    asset = _read('contracts.json')
    if (type(asset) is not dict or type(asset.get('version')) is not int or asset['version'] != 1
            or type(asset.get('methods')) is not dict
            or set(asset['methods']) - METHODS.keys()):
        _reject('baseline_invalid')
    return asset['methods']


def _compare(old, new, request, location='/schema', field_map=False):
    """Retain consumed structure; allow only additive optional properties."""
    def fail(reason, path=location):
        _reject('schema:' + reason, path)

    if type(old) is not type(new):
        fail('type_changed')
    if type(old) is dict:
        if field_map:
            for key, value in old.items():
                if key not in new:
                    fail('consumed_field_missing', _path(location, key))
                _compare(value, new[key], request, _path(location, key))
            return
        old_required, new_required = old.get('required', []), new.get('required', [])
        # Parameter required is boolean, object required is a list.
        if type(old_required) is bool or type(new_required) is bool:
            if type(old_required) is not type(new_required) or old_required != new_required:
                fail('required_changed', _path(location, 'required'))
        else:
            if (type(old_required) is not list or type(new_required) is not list
                    or any(type(x) is not str for x in old_required + new_required)):
                fail('required_invalid', _path(location, 'required'))
            if request and not set(new_required) <= set(old_required):
                fail('new_required', _path(location, 'required'))
            if not request and not set(old_required) <= set(new_required):
                fail('required_removed', _path(location, 'required'))
        for key, value in old.items():
            if key == 'required':
                continue
            if key not in new:
                fail('consumed_field_missing', _path(location, key))
            _compare(value, new[key], request, _path(location, key),
                     field_map=key in ('properties', '$defs', 'definitions'))
        # A newly introduced type/constraint is not an optional field addition.
        for key in new.keys() - old.keys():
            if key not in ('required', 'properties', '$defs', 'definitions'):
                fail('constraint_added', _path(location, key))
    elif type(old) is list:
        if len(old) != len(new):
            fail('structure_changed')
        for index, (a, b) in enumerate(zip(old, new)):
            _compare(a, b, request, _path(location, index))
    elif old != new:
        fail('value_changed')


def _schema(old, new, request):
    _compare(old, new, request, '/request_schema' if request else '/response_schemas')


def unsupported_parameters(description):
    """The gateway splits one flat input into body, query and template fields."""
    path = description.get('path')
    schema = description.get('request_schema')
    properties = schema.get('properties', {}) if type(schema) is dict else {}
    if type(properties) is not dict:
        _reject('schema_invalid')
    seen, unsupported = set(properties), set()
    for parameter in description.get('parameters', []):
        name, location = parameter['name'], parameter['in']
        template = (location == 'path' and name == 'campaignId'
                    and type(path) is str and '{campaignId}' in path)
        if name in seen or not name or (location != 'query' and not template):
            unsupported.add(name)
        seen.add(name)
    return unsupported


def _parameters(old, new):
    previous = {(p['in'], p['name']): (i, p) for i, p in enumerate(old['parameters'])}
    current = {(p['in'], p['name']): (i, p) for i, p in enumerate(new['parameters'])}
    for ident, (index, parameter) in previous.items():
        if ident not in current:
            _reject('parameter_missing', _path('/parameters', index))
        index, present = current[ident]
        _compare(parameter, present, True, _path('/parameters', index))
    for ident in current.keys() - previous.keys():
        index, parameter = current[ident]
        if parameter.get('required', False):
            _reject('new_required_parameter', _path(_path('/parameters', index), 'required'))
    unsupported = unsupported_parameters(new) - unsupported_parameters(old)
    for index, parameter in enumerate(new['parameters']):
        if parameter['name'] in unsupported:
            _reject('unsupported_parameter', _path('/parameters', index))


def _bundle_reason_invalid(old, new):
    return old['operation_id'] == 'SupplyOrderBundle' and (
        old['safety_reason'] != SUPPLY_BUNDLE_REASON or new['safety_reason'] != SUPPLY_BUNDLE_REASON)


def _compare_method(old, new):
    if _bundle_reason_invalid(old, new):
        _reject('identity_or_permission_changed', '/safety_reason')
    _schema(old['request_schema'], new['request_schema'], True)
    _parameters(old, new)
    _schema(old['response_schemas'], new['response_schemas'], False)


def _unknown(op, description, permissions):
    # Preserve only the existing manual seller POST read authorization exception.
    entry = permissions.get(op)
    if (type(entry) is not list or len(entry) != 3 or entry[:2] != ['seller', 'POST']
            or not re.fullmatch(r'/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', entry[2])
            or any(description.get(k) != v for k, v in zip(_META, (op, *entry, 'read')))):
        _reject('unknown_operation')
    import gateway
    if not gateway.approved(op):
        _reject('unknown_operation')


def require(op, description):
    """Execution always reads a fresh reviewed asset, independent of diagnostics."""
    return _require(op, description, None)


def _require(op, description, methods):
    try:
        if type(op) is not str or not _NAME.fullmatch(op):
            _reject('operation_invalid')
        if op not in METHODS:
            if type(description) is not dict:
                _reject('description_missing')
            _unknown(op, description, _permissions())
            return None
        current = _description(op, description)
        baseline = (_baseline() if methods is None else methods).get(op)
        if baseline is None:
            _reject('baseline_missing')
        previous = _description(op, baseline)
        _compare_method(previous, current)
        return None
    except ValueError as exc:
        if isinstance(exc, ContractError):
            from machine import report_failure
            report_failure('contract_mismatch')
            raise
        _reject('invalid_asset_or_description')
    except Exception:
        _reject('invalid_asset_or_description')


# Gateway._supply_description requires exact root-level membership on this route.
_EXACT_REQUIRED = frozenset({"SupplyOrderList", "SupplyOrderGet", "SupplyOrderBundle"})
_DIFF_PER_METHOD = 512
_DIFF_TOTAL = 4096
_DIFF_OPERATIONS = 1024
_FIELD = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,127}')
_SENSITIVE = re.compile(
    r'authorization|credential|passwd|password|secret|token|apikey|clientid|bearer|cookie|privatekey|accesskey',
    re.I)


def _safe_name(name):
    if (type(name) is str and _FIELD.fullmatch(name)
            and not _SENSITIVE.search(re.sub('[^a-zA-Z]', '', name))):
        return name
    return '[redacted]'


def _check_diff_size(value):
    """Bound traversal even for in-memory descriptions with aliases or cycles."""
    remaining = 32768
    text_remaining = 8 * 1024 * 1024

    def visit(node, depth):
        nonlocal remaining, text_remaining
        remaining -= 1
        if type(node) is str:
            text_remaining -= len(node)
            if text_remaining < 0:
                _reject('diff_limit')
        if depth > 128 or remaining < 0:
            _reject('diff_limit')
        if type(node) is dict:
            for key, child in node.items():
                if type(key) is not str:
                    _reject('schema_invalid')
                if len(key) > 512:
                    _reject('diff_limit')
                visit(child, depth + 1)
        elif type(node) is list:
            for child in node:
                visit(child, depth + 1)
    visit(value, 0)


def _field_path(parent, name):
    path = (parent + '.' if parent else '') + _safe_name(name)
    if len(path) > 512:
        _reject('diff_limit')
    return path


def _required_paths(schema, field):
    """Collect mandatory paths from a conjunct, including nested object rules."""
    if not isinstance(schema, dict):
        return
    required = schema.get('required', [])
    if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
        _reject('schema:required_invalid')
    for name in required:
        yield _field_path(field, name)
    properties, branches = schema.get('properties', {}), schema.get('allOf', [])
    if not isinstance(properties, dict) or not isinstance(branches, list):
        _reject('schema_invalid')
    for key, child in properties.items():
        yield from _required_paths(child, _field_path(field, key))
    if 'items' in schema:
        yield from _required_paths(schema['items'], field + '[]')
    for child in branches:
        yield from _required_paths(child, field)


def _schema_changes(old, new, emit, field='', *, request, exact_required=False):
    """Report changes at the wire field, without echoing constraint values."""
    if type(old) is not dict and type(new) is not dict:
        if type(old) is not type(new) or old != new:
            emit('constraint_changed', field)
        return
    # Adding a previously absent body can introduce required parameters as well.
    replaced = type(old) is not type(new)
    old = old if type(old) is dict else {}
    new = new if type(new) is dict else {}
    if replaced or ('type' in old) != ('type' in new) or old.get('type') != new.get('type'):
        emit('type_changed', field, before=old.get('type'), after=new.get('type'))

    before, after = old.get('required', []), new.get('required', [])
    if type(before) is bool or type(after) is bool:
        if before != after:
            emit('new_required_params' if request and after is True else 'constraint_changed', field)
        before = after = []
    if any(type(v) is not list or any(type(s) is not str for s in v) for v in (before, after)):
        _reject('schema:required_invalid')
    before, after = set(before), set(after)
    added, dropped = after - before, before - after
    for key in ('properties', '$defs', 'definitions'):
        left, right = old.get(key, {}), new.get(key, {})
        if type(left) is not dict or type(right) is not dict:
            _reject('schema_invalid')
        names = left.keys() | right.keys()
        if key == 'properties':
            names |= before ^ after
        for name in sorted(names):
            path = _field_path(field, name)
            if name in left and name not in right:
                emit('removed_fields', path)
                continue
            if key == 'properties' and name in added:
                if request:
                    emit('new_required_params', path)
                else:
                    kind = 'required_field_added' if name in right and name not in left else 'constraint_changed'
                    emit(kind, path, breaking=False)
            elif key == 'properties' and name in dropped:
                emit('constraint_changed', path, breaking=exact_required or not request,
                     exact=exact_required)
            elif name not in left:
                emit('optional_added', path, breaking=False)
            if name in left:
                _schema_changes(left[name], right[name], emit, path, request=request)
        if key in old and key not in new and not left:
            emit('constraint_changed', field)

    for key in ('items', 'schema', 'additionalProperties'):
        path = field + '[]' if key == 'items' else field
        if key in old and key in new:
            _schema_changes(old[key], new[key], emit, path, request=request)
        elif key in old or key in new:
            emit('constraint_changed', path)

    # Alternatives can impose required fields on their containing object.
    alternatives = ('oneOf', 'anyOf', 'allOf')
    for key in alternatives:
        if key not in old and key not in new:
            continue
        left, right = old.get(key), new.get(key)
        if key == 'allOf' and request and isinstance(right, list):
            # Every appended conjunct applies. A new oneOf/anyOf alternative
            # does not, by itself, make a parameter universally required.
            start = len(left) if isinstance(left, list) else 0
            # The branch narrows the containing object. Its properties
            # are not necessarily newly introduced fields.
            if len(right) > start:
                mandatory = {path for branch in right[start:] for path in _required_paths(branch, field)}
                for path in sorted(mandatory.difference(_required_paths(old, field))):
                    emit('new_required_params', path)
        if type(left) is list and type(right) is list:
            if len(left) != len(right):
                emit('constraint_changed', field)
            for a, b in zip(left, right):
                _schema_changes(a, b, emit, field, request=request)
        elif left != right:
            emit('constraint_changed', field)

    # Group opaque constraint changes (enum, format, bounds, etc.) by field.
    structural = {'type', 'required', 'properties', '$defs', 'definitions',
                  'items', 'schema', 'additionalProperties', *alternatives}
    for key in sorted((old.keys() | new.keys()) - structural):
        try:
            if key in old and key in new:
                _compare(old[key], new[key], request)
                continue
        except ContractError:
            pass
        emit('constraint_changed', field)
        break


def diff_contracts(baseline, latest_describe):
    """Diff two descriptions of one operation. Only a snapshot proves removal."""
    if type(baseline) is not dict or type(latest_describe) is not dict:
        _reject('description_missing')
    _check_diff_size(baseline)
    _check_diff_size(latest_describe)
    op = baseline.get('operation_id')
    if type(op) is not str:
        _reject('operation_invalid')
    old = _compact_description(op, baseline)
    new = _compact_description(op, latest_describe)
    unsupported = unsupported_parameters(new) - unsupported_parameters(old)
    changes = []

    def emit(kind, field, *, breaking=True, before=None, after=None, exact=False):
        if len(changes) >= _DIFF_PER_METHOD or len(field) > 512:
            _reject('diff_limit')
        if scope == 'request' and kind == 'optional_added' and field in unsupported:
            kind, breaking = 'unsupported_parameter', True
        item = dict(kind=kind, scope=scope, field=field, breaking=breaking)
        if exact:
            item['reason'] = 'supply_required_set'
        if scope == 'response' and type(code) is str:
            item['status_code'] = code if re.fullmatch('[1-5][0-9]{2}|default', code) else '[redacted]'
        for key, value in (('before', before), ('after', after)):
            if type(value) is str and value in _TYPES:
                item[key] = value
            elif type(value) is list and value and all(type(t) is str and t in _TYPES for t in value):
                item[key] = list(dict.fromkeys(value))
        changes.append(item)

    scope, code = 'operation', None
    for key in _META:
        if old[key] != new[key]:
            emit('permission_changed', key)
    if _bundle_reason_invalid(old, new):
        emit('permission_changed', 'safety_reason')
    scope = 'request'
    _schema_changes(old['request_schema'], new['request_schema'], emit, request=True,
                    exact_required=op in _EXACT_REQUIRED)
    left, right = ({(p['in'], p['name']): p for p in row['parameters']} for row in (old, new))
    for ident in sorted(left.keys() | right.keys()):
        location, name = ident
        scope = location if location in ('query', 'path', 'header') else 'request'
        field = _safe_name(name)
        if ident not in right:
            emit('removed_fields', field)
        elif ident not in left:
            required = bool(right[ident].get('required'))
            if required:
                emit('new_required_params', field)
            elif name in unsupported:
                emit('unsupported_parameter', field)
            else:
                emit('optional_added', field, breaking=False)
        else:
            _schema_changes(left[ident], right[ident], emit, field, request=True)

    scope = 'response'
    left, right = old['response_schemas'], new['response_schemas']
    if type(left) is not type(right):
        code = None
        emit('constraint_changed', '')
    else:
        if type(left) is list:
            left, right = dict(enumerate(left)), dict(enumerate(right))
        for code in sorted(left.keys() | right.keys()):
            if code not in right:
                emit('removed_fields', '')
            elif code not in left:
                emit('constraint_changed', '')
            else:
                _schema_changes(left[code], right[code], emit, request=False)
    return changes


def _append_changes(item, errors, previous, current, remaining):
    """Keep the strict check's first error even when the report cannot be built."""
    item['changes'] = []
    name = item['operation_id']
    try:
        if name in previous and name not in current:
            changes = [dict(kind='operation_removed', scope='operation', field='', breaking=True)]
        elif name in previous and type(current[name]) is dict:
            changes = diff_contracts(previous[name], current[name])
        else:
            return remaining
        if len(changes) > remaining:
            _reject('diff_limit')
        item['changes'] = changes
        if item['status'] in ('ok', 'deprecated') and any(c['breaking'] for c in changes):
            item['status'] = 'incompatible'
            errors.append({'operation_id': name, 'code': 'contract_mismatch'})
        return remaining - len(changes)
    except ContractError as exc:
        if item['status'] != 'incompatible' or (
                exc.code == 'diff_limit' and errors[-1]['code'] != 'diff_limit'):
            errors.append({'operation_id': name, 'code': exc.code})
            item['status'] = 'incompatible'
        return remaining


def check(g, op=None, *, include_diff=False, _methods=None):
    """Inspect independently: one incompatible method never hides healthy ones."""
    items, errors = [], []
    try:
        permissions = _permissions()
    except Exception:
        permissions = {}
        errors.append({'code': 'permissions_invalid', 'path': '/permissions.json'})
    if op is not None and (type(op) is not str or not _NAME.fullmatch(op)):
        return {'complete': False, 'items': [], 'errors': [{'code': 'operation_invalid'}], 'meta': {}}
    operations = [op] if op is not None else sorted(set(METHODS) | set(permissions))
    if include_diff:
        if len(operations) > _DIFF_OPERATIONS:
            return {'complete': False, 'items': [], 'errors': [{'code': 'diff_limit'}], 'meta': {}}
        remaining = _DIFF_TOTAL
    try:
        previous = _baseline() if _methods is None else _methods
    except Exception as exc:
        code = exc.code if isinstance(exc, ContractError) else 'baseline_invalid'
        return {'complete': False, 'items': [], 'errors': [{'code': code}], 'meta': {}}
    pending = []
    for name in operations:
        description = None
        try:
            permission_path = _path('/permissions.json', name)
            if name in METHODS and METHODS[name][-1] == 'read' and name not in permissions:
                _reject('permissions_missing', permission_path)
            if name in permissions:
                entry = permissions[name]
                if (type(entry) is not list or len(entry) != 3
                        or any(type(v) is not str for v in entry)):
                    _reject('permissions_invalid', permission_path)
                if name in METHODS:
                    for index, expected in enumerate(METHODS[name][:3]):
                        if entry[index] != expected:
                            _reject('permissions_mismatch', _path(permission_path, index))
            description = g.describe(name)
            if include_diff:
                _check_diff_size(description)
            if name in permissions:
                if type(description) is not dict:
                    _reject('description_missing')
                for key, expected in zip(('api', 'method', 'path', 'safety'), (*entry, 'read')):
                    if description.get(key) != expected:
                        _reject('permissions_mismatch', '/' + key)
                import gateway
                if not gateway.approved(name):
                    _reject('permissions_unsupported', permission_path)
            _require(name, description, previous)
            if include_diff:
                # Optional additions bypass the legacy comparison. Validate
                # their shape just as strictly as an offline candidate.
                try:
                    _validate_snapshot({'version': 1, 'methods': {name: description}}, include_diff=True)
                except ContractError:
                    description = None  # An invalid schema is not an optional addition.
                    raise
            if name not in METHODS:
                pending.append(name)
                errors.append({'operation_id': name, 'code': 'baseline_pending'})
                item = {'operation_id': name, 'status': 'baseline_pending'}
            else:
                item = {'operation_id': name, 'status': 'ok'}
            # Discovery may still describe deprecated operations. This is a
            # warning, not incompatibility, authorization, or baseline learning.
            if description.get('deprecated') is True:
                note = description.get('deprecation_note')
                item.update(deprecated=True, deprecation_note=(
                    note if not include_diff and type(note) is str and note.strip()
                    else 'Operation is deprecated; review API migration guidance.'))
                if item['status'] == 'ok':
                    item['status'] = 'deprecated'
            items.append(item)
        except Exception as exc:
            error = {'operation_id': name, 'code': 'description_unavailable'}
            if isinstance(exc, ContractError):
                error['code'] = exc.code
                if exc.path is not None and not include_diff:
                    error['path'] = exc.path
            errors.append(error)
            items.append({'operation_id': name, 'status': 'incompatible'})
        if include_diff:
            # An unavailable description never proves that an operation was removed.
            remaining = _append_changes(items[-1], errors, previous, {name: description}, remaining)
    return {'complete': not errors, 'items': items, 'errors': errors,
            'meta': {'baseline_pending': pending, 'checked': len(operations)}}


def _validate_snapshot(asset, *, include_diff=False):
    """Validate the shared v1 baseline/export envelope, including unselected rows."""
    if (type(asset) is not dict or type(asset.get('version')) is not int
            or asset['version'] != 1 or type(asset.get('methods')) is not dict):
        _reject('snapshot_invalid')
    methods = {}
    if include_diff and len(asset['methods']) > _DIFF_OPERATIONS:
        _reject('diff_limit')
    for name, row in asset['methods'].items():
        if include_diff:
            _check_diff_size(row)
        if type(name) is not str or not _NAME.fullmatch(name) or type(row) is not dict:
            _reject('snapshot_invalid')
        for key in _META:
            if type(row.get(key)) is not str or not row[key]:
                _reject('snapshot_invalid', _path(_path('/methods', name), key))
        if (row['operation_id'] != name or row['api'] not in ('seller', 'performance')
                or row['method'] not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS')
                or not row['path'].startswith('/')
                or row['safety'] not in ('read', 'write', 'destructive')):
            _reject('snapshot_invalid', _path('/methods', name))
        # Candidate identities may differ from the reviewed inventory; report
        # those as incompatibilities in compare_file, not malformed snapshots.
        # Validate shape without consulting permissions or approving operations.
        for key in ('request_schema', 'parameters', 'response_schemas'):
            if key not in row:
                _reject('description_incomplete', '/' + key)
        if row['request_schema'] is not None and type(row['request_schema']) is not dict:
            _reject('description_incomplete', '/request_schema')
        if type(row['parameters']) is not list:
            _reject('description_incomplete', '/parameters')
        responses = row['response_schemas']
        if (type(responses) not in (dict, list)
                or (not responses and not (name in _EMPTY_RESPONSES and type(responses) is dict))):
            _reject('description_incomplete', '/response_schemas')
        response_values = responses.values() if type(responses) is dict else responses
        if any(type(value) not in (dict, bool) for value in response_values):
            _reject('schema_invalid', '/response_schemas')
        seen = set()
        for index, parameter in enumerate(row['parameters']):
            if (type(parameter) is not dict or type(parameter.get('name')) is not str
                    or not parameter['name'] or type(parameter.get('in')) is not str
                    or not parameter['in']
                    or ('required' in parameter and type(parameter['required']) is not bool)):
                _reject('parameter_invalid', _path('/parameters', index))
            ident = (parameter['in'], parameter['name'])
            if ident in seen:
                _reject('parameter_duplicate', _path('/parameters', index))
            seen.add(ident)
        methods[name] = {**_metadata(name, row),
                         **{key: _compact(row[key]) for key in
                            ('request_schema', 'parameters', 'response_schemas')}}
        _validate_structure(methods[name])
    return methods


def _validate_structure(value, location='', depth=0):
    """Reject malformed structural keywords without assuming a schema dialect."""
    if depth > 64:
        _reject('schema_depth', location)
    if type(value) is dict:
        for key, item in value.items():
            here = _path(location, key)
            if key in ('properties', '$defs', 'definitions'):
                if type(item) is not dict or any(type(v) not in (dict, bool) for v in item.values()):
                    _reject('schema_invalid', here)
                for name, schema in item.items():
                    _validate_structure(schema, _path(here, name), depth + 1)
                continue
            if key == 'type':
                types = item if type(item) is list else [item]
                if not types or any(type(t) is not str or t not in _TYPES for t in types):
                    _reject('schema_invalid', here)
            if key in ('schema', 'items', 'additionalProperties') and type(item) not in (dict, bool):
                _reject('schema_invalid', here)
            if key == 'required' and not (type(item) is bool or
                    (type(item) is list and all(type(x) is str for x in item)
                     and len(item) == len(set(item)))):
                _reject('schema_invalid', here)
            _validate_structure(item, here, depth + 1)
    elif type(value) is list:
        for index, item in enumerate(value):
            _validate_structure(item, _path(location, index), depth + 1)
    elif type(value) is float:
        import math
        if not math.isfinite(value):
            _reject('schema_invalid', location)


def compare_file(path, op=None, *, include_diff=False, _methods=None):
    """Compare the reviewed sibling baseline (old) to candidate FILE (new).

    Used before upgrading: missing candidate operations/consumed fields fail.
    Additions are informational, never authorization or baseline learning.
    Compatible structural changes carry a short compatible_changes marker.
    The return envelope matches check(); no gateway is created or consulted.
    """
    if op is not None and (type(op) is not str or not _NAME.fullmatch(op)):
        return {'complete': False, 'items': [], 'errors': [{'code': 'operation_invalid'}], 'meta': {}}
    try:
        baseline = _read('contracts.json') if _methods is None else {'version': 1, 'methods': _methods}
        previous = _validate_snapshot(baseline, include_diff=include_diff)
        current = _validate_snapshot(_read_file(path), include_diff=include_diff)
    except Exception as exc:
        error = {'code': exc.code if isinstance(exc, ContractError) else 'snapshot_unavailable'}
        if isinstance(exc, ContractError) and exc.path is not None and not include_diff:
            error['path'] = exc.path
        return {'complete': False, 'items': [], 'errors': [error], 'meta': {}}
    operations = [op] if op is not None else sorted(set(previous) | set(current))
    items, errors, added = [], [], []
    remaining = _DIFF_TOTAL
    for name in operations:
        try:
            if name not in current:
                _reject('operation_removed' if name in previous else 'operation_missing')
            if name not in previous:
                identifier = _safe_name(name) if include_diff else name
                added.append(identifier)
                items.append({'operation_id': identifier, 'status': 'added'})
                if include_diff:
                    items[-1]['changes'] = []
                continue
            old, new = previous[name], current[name]
            for key in _META:
                if old[key] != new[key]:
                    _reject('identity_or_permission_changed', '/' + key)
            _compare_method(old, new)
            item = {'operation_id': name, 'status': 'ok'}
            if old != new:
                item['compatible_changes'] = True
            items.append(item)
        except ContractError as exc:
            error = {'operation_id': name, 'code': exc.code}
            if exc.path is not None and not include_diff:
                error['path'] = exc.path
            errors.append(error)
            items.append({'operation_id': name, 'status': 'incompatible'})
        if include_diff:
            remaining = _append_changes(items[-1], errors, previous, current, remaining)
    return {'complete': not errors, 'items': items, 'errors': errors,
            'meta': {'baseline_pending': [], 'checked': len(operations), 'added': added}}


def snapshot(g):
    """Explicit export only. Never called by check/require; never writes files."""
    return {'version': 1, 'methods': {op: _description(op, g.describe(op)) for op in METHODS}}


def main(argv=None):
    import sys
    args = sys.argv[1:] if argv is None else argv
    if args != ['--snapshot']:
        return 2
    try:
        from contextlib import redirect_stdout, redirect_stderr
        from gateway import Gateway
        # Discovery diagnostics must not contaminate the JSON stream.
        with open(os.devnull, 'w') as sink, redirect_stdout(sink), redirect_stderr(sink):
            with Gateway(None) as g:
                result = snapshot(g)
        output = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        print(output)
        return 0
    except Exception:
        print('Contract snapshot failed', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
