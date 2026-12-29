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
_EMPTY_RESPONSES = frozenset({'AddProducts', 'DeleteProducts', 'UpdateProducts'})
_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,127}\Z')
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
    return {**{key: description.get(key) for key in _META},
            'request_schema': _compact(request), 'parameters': _compact(parameters),
            'response_schemas': _compact(responses)}


def _baseline():
    asset = _read('contracts.json')
    if (type(asset) is not dict or asset.get('version') != 1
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


def _parameters(old, new):
    previous = {(p['in'], p['name']): (i, p) for i, p in enumerate(old)}
    current = {(p['in'], p['name']): (i, p) for i, p in enumerate(new)}
    for ident, (index, parameter) in previous.items():
        if ident not in current:
            _reject('parameter_missing', _path('/parameters', index))
        index, present = current[ident]
        _compare(parameter, present, True, _path('/parameters', index))
    for ident in current.keys() - previous.keys():
        index, parameter = current[ident]
        if parameter.get('required', False):
            _reject('new_required_parameter', _path(_path('/parameters', index), 'required'))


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
    """Validate the current description against the confirmed sibling asset."""
    try:
        if type(op) is not str or not _NAME.fullmatch(op):
            _reject('operation_invalid')
        if op not in METHODS:
            if type(description) is not dict:
                _reject('description_missing')
            _unknown(op, description, _permissions())
            return None
        current = _description(op, description)
        baseline = _baseline().get(op)
        if baseline is None:
            _reject('baseline_missing')
        previous = _description(op, baseline)
        _schema(previous['request_schema'], current['request_schema'], True)
        _parameters(previous['parameters'], current['parameters'])
        _schema(previous['response_schemas'], current['response_schemas'], False)
        return None
    except ValueError as exc:
        if isinstance(exc, ContractError):
            from machine import report_failure
            report_failure('contract_mismatch')
            raise
        _reject('invalid_asset_or_description')
    except Exception:
        _reject('invalid_asset_or_description')


def check(g, op=None):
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
    pending = []
    for name in operations:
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
            if name in permissions:
                if type(description) is not dict:
                    _reject('description_missing')
                for key, expected in zip(('api', 'method', 'path', 'safety'), (*entry, 'read')):
                    if description.get(key) != expected:
                        _reject('permissions_mismatch', '/' + key)
                import gateway
                if not gateway.approved(name):
                    _reject('permissions_unsupported', permission_path)
            require(name, description)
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
                    note if type(note) is str and note.strip()
                    else 'Operation is deprecated; review API migration guidance.'))
                if item['status'] == 'ok':
                    item['status'] = 'deprecated'
            items.append(item)
        except Exception as exc:
            error = {'operation_id': name, 'code': 'description_unavailable'}
            if isinstance(exc, ContractError):
                error['code'] = exc.code
                if exc.path is not None:
                    error['path'] = exc.path
            errors.append(error)
            items.append({'operation_id': name, 'status': 'incompatible'})
    return {'complete': not errors, 'items': items, 'errors': errors,
            'meta': {'baseline_pending': pending, 'checked': len(operations)}}


def _validate_snapshot(asset):
    """Validate the shared v1 baseline/export envelope, including unselected rows."""
    if (type(asset) is not dict or type(asset.get('version')) is not int
            or asset['version'] != 1 or type(asset.get('methods')) is not dict):
        _reject('snapshot_invalid')
    methods = {}
    for name, row in asset['methods'].items():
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
        methods[name] = {**{key: row[key] for key in _META},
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
                if (not types or any(type(t) is not str or t not in
                        ('null', 'boolean', 'object', 'array', 'number', 'integer', 'string')
                        for t in types)):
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


def compare_file(path, op=None):
    """Compare the reviewed sibling baseline (old) to candidate FILE (new).

    Used before upgrading: missing candidate operations/consumed fields fail.
    Additions are informational, never authorization or baseline learning.
    Compatible structural changes carry a short compatible_changes marker.
    The return envelope matches check(); no gateway is created or consulted.
    """
    if op is not None and (type(op) is not str or not _NAME.fullmatch(op)):
        return {'complete': False, 'items': [], 'errors': [{'code': 'operation_invalid'}], 'meta': {}}
    try:
        previous = _validate_snapshot(_read('contracts.json'))
        current = _validate_snapshot(_read_file(path))
    except Exception as exc:
        error = {'code': exc.code if isinstance(exc, ContractError) else 'snapshot_unavailable'}
        if isinstance(exc, ContractError) and exc.path is not None:
            error['path'] = exc.path
        return {'complete': False, 'items': [], 'errors': [error], 'meta': {}}
    operations = [op] if op is not None else sorted(set(previous) | set(current))
    items, errors, added = [], [], []
    for name in operations:
        try:
            if name not in current:
                _reject('operation_removed' if name in previous else 'operation_missing')
            if name not in previous:
                added.append(name)
                items.append({'operation_id': name, 'status': 'added'})
                continue
            old, new = previous[name], current[name]
            for key in _META:
                if old[key] != new[key]:
                    _reject('identity_or_permission_changed', '/' + key)
            _schema(old['request_schema'], new['request_schema'], True)
            _parameters(old['parameters'], new['parameters'])
            _schema(old['response_schemas'], new['response_schemas'], False)
            item = {'operation_id': name, 'status': 'ok'}
            if old != new:
                item['compatible_changes'] = True
            items.append(item)
        except ContractError as exc:
            error = {'operation_id': name, 'code': exc.code}
            if exc.path is not None:
                error['path'] = exc.path
            errors.append(error)
            items.append({'operation_id': name, 'status': 'incompatible'})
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
