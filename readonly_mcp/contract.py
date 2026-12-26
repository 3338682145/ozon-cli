"""Offline allowlist diagnostics; never changes policy or invokes MCP."""
from __future__ import annotations

import json
from pathlib import Path

from . import BASE, OPERATIONS, _SELLER_READS, _read_method

__all__ = ['audit', 'APPROVED_IDS']
_HTTP = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'trace'}


class _Invalid(ValueError):
    pass


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _Invalid('swagger_ambiguous')
        result[key] = value
    return result


def _resolve(spec, node, seen=()):
    if not isinstance(node, dict):
        raise _Invalid('schema_invalid')
    if '$ref' not in node:
        return node
    ref = node['$ref']
    if not isinstance(ref, str) or not ref.startswith('#/'):
        raise _Invalid('external_reference_forbidden')
    if ref in seen or len(seen) >= 64:
        raise _Invalid('reference_cycle')
    target = spec
    try:
        for part in ref[2:].split('/'):
            target = target[part.replace('~1', '/').replace('~0', '~')]
    except (KeyError, TypeError, IndexError):
        raise _Invalid('reference_unresolved') from None
    resolved = _resolve(spec, target, (*seen, ref))
    # Sibling constraints have version-dependent semantics: never silently ignore.
    if set(node) - {'$ref', 'description', 'summary'}:
        raise _Invalid('reference_siblings_unverified')
    return resolved


def _check_refs(spec, node, trail=()):
    if len(trail) >= 64 or id(node) in trail:
        raise _Invalid('reference_cycle')
    if isinstance(node, dict):
        trail = (*trail, id(node))
        resolved = _resolve(spec, node)
        if resolved is not node:
            _check_refs(spec, resolved, trail)
        else:
            for value in node.values():
                if isinstance(value, (dict, list)):
                    _check_refs(spec, value, trail)
    elif isinstance(node, list):
        for value in node:
            if isinstance(value, (dict, list)):
                _check_refs(spec, value, (*trail, id(node)))


def _required(spec, schema, trail=()):
    node = _resolve(spec, schema)
    if id(node) in trail or len(trail) >= 64:
        raise _Invalid('reference_cycle')
    trail = (*trail, id(node))
    if any(k in node for k in ('oneOf', 'anyOf', 'not', 'if', 'then', 'else', 'dependentRequired')):
        raise _Invalid('conditional_schema_unverified')
    required = node.get('required', [])
    if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
        raise _Invalid('schema_invalid')
    result = set(required)
    if 'allOf' in node:
        parts = node['allOf']
        if not isinstance(parts, list) or not parts:
            raise _Invalid('schema_invalid')
        for part in parts:
            result.update(_required(spec, part, trail))
    return result


def _parameters(spec, operation, inherited):
    parameters = operation.get('parameters', [])
    if not isinstance(parameters, list) or not isinstance(inherited, list):
        raise _Invalid('schema_invalid')
    effective = {}
    for scope in (inherited, parameters):
        local = {}
        for raw in scope:
            parameter = _resolve(spec, raw)
            _check_refs(spec, parameter)
            location, name = parameter.get('in'), parameter.get('name')
            if (not isinstance(location, str)
                    or location not in {'body', 'query', 'path', 'header', 'cookie'}
                    or not isinstance(name, str) or not name.strip()):
                raise _Invalid('parameter_unverified')
            required = parameter.get('required', False)
            if type(required) is not bool or (location == 'path' and not required):
                raise _Invalid('parameter_unverified')
            key = (location, name.lower() if location == 'header' else name)
            if key in local:
                raise _Invalid('parameter_ambiguous')
            local[key] = parameter
        # Operation parameters override matching path-item parameters.
        effective.update(local)
    for (location, name), parameter in effective.items():
        if (location != 'body' and parameter.get('required', False)
                and not (location == 'header' and name in {'client-id', 'api-key'})):
            raise _Invalid('unknown_required_parameter')
    return effective.values()


def _body_required(spec, operation, inherited, method):
    schemas = []
    for parameter in _parameters(spec, operation, inherited):
        if parameter.get('in') == 'body':
            if 'schema' not in parameter:
                raise _Invalid('request_body_unverified')
            schemas.append(parameter['schema'])
    if 'requestBody' in operation:
        body = _resolve(spec, operation['requestBody'])
        content = body.get('content')
        if not isinstance(content, dict) or 'application/json' not in content:
            raise _Invalid('request_body_unverified')
        media = content['application/json']
        if not isinstance(media, dict) or 'schema' not in media:
            raise _Invalid('request_body_unverified')
        schemas.append(media['schema'])
    if len(schemas) > 1:
        raise _Invalid('request_body_ambiguous')
    if not schemas:
        if method in {'GET', 'HEAD'}:
            return set()
        raise _Invalid('request_body_unverified')
    _check_refs(spec, schemas[0])
    return _required(spec, schemas[0])


def _expected():
    expected = {}
    for op, path in OPERATIONS.items():
        allowed = {'sku', 'offer_id', 'product_id'} if op == BASE else {'filter', 'limit'}
        expected[op] = ('POST', path, allowed)
    for op, (path, _, allowed) in _SELLER_READS.items():
        expected[op] = (_read_method(op), path, set(allowed))
    return expected


APPROVED_IDS = frozenset(_expected())


def _report_unavailable(expected, reason):
    checks = [{'operation_id': op, 'status': 'blocked', 'reason': reason,
               'lifecycle': 'unverified', 'request_body_check': 'unverified'}
              for op in expected]
    return {'status': 'blocked', 'checked': 0,
            'issues': [{'operation_id': op, 'reason': reason} for op in expected],
            'checks': checks, 'network_requests': 0}


def audit(root: str) -> dict:
    """Inspect repository/package data only. No paths or source bodies in output.

    Required-body comparison covers top-level names against accepted parameters;
    nested requirements, types, live availability and permissions remain unverified.
    Every allowlisted operation has an independent result, including legacy reads.
    """
    expected = _expected()
    if not isinstance(root, str) or not root.strip():
        return _report_unavailable(expected, 'swagger_source_unavailable')
    try:
        base = Path(root).expanduser()
        candidates = [base / 'data' / 'seller_swagger.json',
                      base / 'src' / 'ozon_mcp' / 'data' / 'seller_swagger.json']
        source = next((p for p in candidates if p.is_file()), None)
        if source is None:
            return _report_unavailable(expected, 'swagger_source_unavailable')
        spec = json.loads(source.read_text(encoding='utf-8'), object_pairs_hook=_object)
        if not isinstance(spec, dict) or not isinstance(spec.get('paths'), dict):
            raise _Invalid('swagger_invalid')
    except _Invalid as exc:
        return _report_unavailable(expected, str(exc))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return _report_unavailable(expected, 'swagger_unreadable_or_invalid')

    indexed = {}
    by_path = {}
    path_errors = {}
    for path, raw in spec['paths'].items():
        try:
            item = _resolve(spec, raw)
        except _Invalid as exc:
            path_errors[path] = str(exc)
            continue
        for method, raw_op in item.items():
            if method.lower() not in _HTTP:
                continue
            try:
                operation = _resolve(spec, raw_op)
            except _Invalid as exc:
                path_errors[path] = str(exc)
                continue
            record = (method.upper(), path, operation, item.get('parameters', []))
            by_path.setdefault(path, []).append(record)
            op = operation.get('operationId')
            if isinstance(op, str):
                indexed.setdefault(op, []).append(record)

    checks, issues = [], []
    for op, (method, path, allowed) in expected.items():
        reasons = []
        check = {'operation_id': op, 'status': 'ok', 'lifecycle': 'unverified',
                 'request_body_check': 'unverified'}
        matches = indexed.get(op, [])
        if len(matches) > 1:
            reasons.append('operation_ambiguous')
        elif not matches:
            reasons.append(path_errors.get(path, 'operation_id_mismatch' if by_path.get(path) else 'operation_missing'))
        else:
            actual_method, actual_path, operation, inherited = matches[0]
            if actual_method != method:
                reasons.append('method_mismatch')
            if actual_path != path:
                reasons.append('path_mismatch')
            deprecated = operation.get('deprecated', False)
            if type(deprecated) is not bool:
                reasons.append('deprecated_unverified')
            else:
                check['lifecycle'] = 'deprecated' if deprecated else 'current'
                if deprecated:
                    reasons.append('operation_deprecated')
            # A conflicting ID at the approved method/path is independently unsafe.
            if any(m == method and p == path and node.get('operationId') != op
                   for m, p, node, _ in by_path.get(path, [])):
                reasons.append('operation_id_mismatch')
            try:
                required = _body_required(spec, operation, inherited, actual_method)
                check['request_body_check'] = 'top_level_only'
                if required - allowed:
                    reasons.append('unknown_required_body_field')
            except (_Invalid, RecursionError) as exc:
                reasons.append(str(exc) if isinstance(exc, _Invalid) else 'schema_depth_unverified')
        if reasons:
            check['status'] = 'partial'
        check['reasons'] = list(dict.fromkeys(reasons))
        issues.extend({'operation_id': op, 'reason': reason} for reason in check['reasons'])
        checks.append(check)
    return {'status': 'partial' if issues else 'ok', 'checked': len(checks),
            'issues': issues, 'checks': checks, 'network_requests': 0,
            'limitations': ['nested_body_constraints_not_verified', 'types_not_verified',
                            'live_availability_not_verified', 'permissions_not_verified']}
