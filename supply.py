"""Bounded read-only, complete-only FBO supply export.

The three Seller operations share one dedicated Gateway.supply session.  No
persistence, generic call fallback, or dependency on the retired implementation.
"""
from datetime import datetime, timezone, timedelta
import argparse
import json
import re

from gateway import Gateway

STATES = ('DATA_FILLING', 'READY_TO_SUPPLY', 'ACCEPTED_AT_SUPPLY_WAREHOUSE',
          'IN_TRANSIT', 'ACCEPTANCE_AT_STORAGE_WAREHOUSE', 'REPORTS_CONFIRMATION_AWAITING',
          'REPORT_REJECTED', 'COMPLETED', 'REJECTED_AT_SUPPLY_WAREHOUSE', 'CANCELLED', 'OVERDUE')
COMMANDS = {
    'supply export': '--store STORE --live seller [--supply-id ID | --status STATE ...] [--sort-by ORDER_STATE_UPDATED_AT] [--max-pages 1..100]',
}


class _Unavailable(Exception):
    pass


class AdapterError(Exception):
    """Sanitized transport boundary; never serialize arbitrary exception text."""


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise ValueError(name + ' must be one nonempty string')
    return value


def _integer(value, name, maximum=2**63-1):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).isascii() or not str(value).isdigit():
        raise ValueError(name + ' must be a positive integer')
    number = int(value)
    if not 1 <= number <= maximum:
        raise ValueError(name + ' out of range')
    return number


def _body(response):
    if not isinstance(response, dict):
        raise _Unavailable('invalid_response')
    if response.get('error') or response.get('errors'):
        raise _Unavailable('seller_response_error')
    body = response.get('result', response)
    if not isinstance(body, dict):
        raise _Unavailable('invalid_response')
    if body.get('error') or body.get('errors'):
        raise _Unavailable('seller_response_error')
    return body


def _records(body, key):
    records = body.get(key) if isinstance(body, dict) else None
    if not isinstance(records, list) or any(not isinstance(x, dict) for x in records):
        raise _Unavailable('response_records_missing')
    return records


def failure_reason(exc):
    reason = str(exc)
    if reason in {'seller_permission_denied', 'seller_contract_rejected',
                  'seller_rate_limited', 'fbo_transport_failed',
                  'seller_read_unavailable_or_denied'}:
        return reason
    if reason in {'seller_http_401', 'seller_http_403'}:
        return 'seller_permission_denied'
    if reason in {'seller_schema_rejected', 'invalid_seller_params'}:
        return 'seller_contract_rejected'
    if reason == 'seller_http_429':
        return 'seller_rate_limited'
    if reason == 'accrual_transport_failed':
        return 'fbo_transport_failed'
    if reason in {'method_metadata_not_approved', 'credentials_missing', 'store_mismatch',
                  'mcp_transport_failed', 'mcp_timeout'}:
        return reason
    if re.fullmatch(r'seller_http_[1-5][0-9]{2}', reason):
        return reason
    return 'seller_read_unavailable_or_denied'


def _safe_fetch(fetch):
    def read(op, params):
        try:
            return fetch(op, params)
        except _Unavailable:
            raise
        except Exception as exc:
            raise AdapterError(failure_reason(exc)) from None
    return read


def identifier(value):
    return str(_integer(value, 'identifier'))


def membership(node, **expected):
    if not isinstance(node, dict):
        raise _Unavailable('invalid_response')
    for key, value in expected.items():
        if value is not None and key in node:
            actual = node[key]
            if key in {'order_id', 'supply_id'}:
                actual = identifier(actual)
                value = identifier(value)
            if actual != value:
                raise _Unavailable(key + '_membership_conflict')


def verified_body(response, **expected):
    membership(response, **expected)
    body = _body(response)
    membership(body, **expected)
    return body


def _cursor(value):
    if not isinstance(value, str) or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise _Unavailable('invalid_next_cursor')
    return value


def _supply_ids(fetch, params, limit, max_pages, cursor, meta, missing):
    output, unique, seen = [], set(), {cursor}
    token, complete = cursor, False
    for _ in range(max_pages):
        request = {**params, 'limit': limit}
        if token:
            request['last_id'] = token
        try:
            body = fetch('SupplyOrderList', request)
            ids = body.get('order_ids') if isinstance(body, dict) else None
            if not isinstance(ids, list) or len(ids) > limit:
                raise _Unavailable('supply_order_ids_missing_or_invalid')
            try:
                clean = [identifier(x) for x in ids]
            except (ValueError, TypeError):
                raise _Unavailable('supply_order_ids_missing_or_invalid') from None
            for value in clean:
                if value not in unique:
                    output.append(value)
                    unique.add(value)
            next_token = _cursor(body.get('last_id'))
            if 'has_next' in body and (type(body['has_next']) is not bool or body['has_next'] != bool(next_token)):
                raise _Unavailable('pagination_cursor_contradiction')
            if not next_token:
                complete = True
                meta['next_cursor'] = None
                break
            meta['next_cursor'] = next_token
            if not ids or next_token in seen:
                raise _Unavailable('pagination_empty_or_repeated_cursor')
            seen.add(next_token)
            token = next_token
        except _Unavailable as exc:
            missing(str(exc))
            break
    else:
        missing('max_pages_reached')
    if cursor:
        complete = False
        missing('resumed_page_not_full_dataset')
    return output, complete


def _bundle_composition(order, fetch, max_pages, provenance, *, store=None, order_id=None):
    sid, bid = order
    proof = {'supply_id': sid, 'bundle_id': bid, 'pages': 0, 'line_count': 0, 'complete': False}
    provenance.append(proof)
    lines, cursors, token, total = {}, {''}, '', None
    for _ in range(max_pages):
        params = {'bundle_ids': [bid], 'limit': 100}
        if token:
            params['last_id'] = token
        expected = dict(store=store, order_id=order_id, supply_id=sid, bundle_id=bid)
        body = verified_body(fetch('SupplyOrderBundle', params), **expected)
        proof['pages'] += 1
        batch = _records(body, 'items')
        count = body.get('total_count')
        if type(count) is not int or count < 0 or (total is not None and total != count):
            raise _Unavailable('bundle_total_missing_or_changed')
        total = count
        for line in batch:
            membership(line, **expected)
            sku = identifier(line.get('sku'))
            offer = _text(line.get('offer_id'), 'offer_id')
            quantity = line.get('quantity')
            if type(quantity) is not int or not 0 < quantity <= 2**63 - 1:
                raise _Unavailable('invalid_bundle_quantity')
            clean = {'sku': sku, 'offer_id': offer, 'quantity': quantity}
            if sku in lines and lines[sku] != clean:
                raise _Unavailable('ambiguous_bundle_line')
            lines[sku] = clean
        proof['line_count'] = len(lines)
        more, next_token = body.get('has_next'), body.get('last_id')
        if type(more) is not bool or not isinstance(next_token, str):
            raise _Unavailable('bundle_cursor_missing')
        _cursor(next_token)
        if not more:
            # Bundle last_id may identify the terminal line, not a next page.
            # has_next is authoritative; total and nonempty lines prove closure.
            if len(lines) != total or not lines:
                raise _Unavailable('bundle_empty_or_total_mismatch')
            proof['lines'] = list(lines.values())
            proof['complete'] = True
            break
        if not batch or not next_token or next_token in cursors:
            raise _Unavailable('bundle_cursor_loop_or_empty')
        cursors.add(next_token)
        token = next_token
    else:
        raise _Unavailable('bundle_max_pages_reached')
    return list(lines.values())


def composition(order, fetch, max_pages, provenance, *, store=None, bundle_id=None):
    """Visit every child after a gap; never return an incomplete composition."""
    fetch = _safe_fetch(fetch)
    children = _records(order, 'supplies')
    if not children:
        raise _Unavailable('supply_children_missing')
    oid = identifier(order.get('order_id'))
    membership(order, store=store, order_id=oid)
    child_ids, bundle_ids = set(), set()
    for child in children:
        sid = identifier(child.get('supply_id'))
        bid = _text(child.get('bundle_id'), 'bundle_id')
        membership(child, store=store, order_id=oid)
        if sid in child_ids or bid in bundle_ids:
            raise _Unavailable('ambiguous_child_or_bundle_membership')
        child_ids.add(sid)
        bundle_ids.add(bid)
    if bundle_id is not None:
        if bundle_id not in bundle_ids:
            raise _Unavailable('bundle_membership_not_verified')
        children = [child for child in children if child['bundle_id'] == bundle_id]
    sums, errors = {}, []
    for child in children:
        before = len(provenance)
        try:
            sid = identifier(child.get('supply_id'))
            bid = _text(child.get('bundle_id'), 'bundle_id')
            lines = _bundle_composition((sid, bid), fetch, max_pages, provenance, store=store, order_id=oid)
            for line in lines:
                sku = line['sku']
                if sku in sums:
                    if sums[sku]['offer_id'] != line['offer_id']:
                        raise _Unavailable('cross_bundle_offer_conflict')
                    sums[sku]['quantity'] += line['quantity']
                    if sums[sku]['quantity'] > 2**63 - 1:
                        raise _Unavailable('invalid_bundle_quantity')
                else:
                    sums[sku] = dict(line)
            continue
        except AdapterError as exc:
            reason = failure_reason(exc)
        except _Unavailable as exc:
            reason = str(exc)
        except (ValueError, TypeError, KeyError):
            reason = 'required_order_or_line_fields_invalid'
        errors.append(reason)
        if len(provenance) == before:
            provenance.append({'complete': False, 'reason': reason, 'line_count': 0, 'pages': 0})
        else:
            provenance[-1].update(complete=False, reason=reason)
    if errors:
        raise _Unavailable(errors[0])
    return list(sums.values())


def _order_row(order, store):
    oid = identifier(order.get('order_id'))
    membership(order, store=store, order_id=oid)
    row = {'order_id': oid}
    for source, target in (('order_number', 'order_number'), ('state', 'state'),
                           ('created_date', 'created'), ('state_updated_date', 'state_updated')):
        row[target] = _text(order.get(source), source)
    if row['state'] not in STATES:
        raise _Unavailable('unknown_order_state')
    dates = []
    for key in ('created', 'state_updated'):
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z', row[key]):
            raise ValueError('invalid timestamp')
        dates.append(datetime.fromisoformat(row[key].replace('Z', '+00:00')))
    if not dates[0] <= dates[1] <= datetime.now(timezone.utc):
        raise ValueError('invalid chronology')
    return row


def _captured():
    captured = datetime.now(timezone.utc)
    if captured.microsecond % 1000:
        captured += timedelta(microseconds=1000 - captured.microsecond % 1000)
    return captured.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def collect(store, fetch, *, supply_id=None, statuses=None, sort_by='ORDER_STATE_UPDATED_AT', max_pages=100):
    """Reference export algorithm: batched discovery, whole-order isolation."""
    fetch = _safe_fetch(fetch)
    rows, gaps, proofs = [], [], []
    owners = set()
    coverage = {'complete': True, 'discovered': 0, 'verified': 0, 'list_pages': 0,
                'max_pages_per_sequence': max_pages,
                'states': list(statuses or STATES) if supply_id is None else [], 'sort_by': sort_by}
    def gap(reason, order_id=None):
        gaps.append({'reason': reason, **({'order_id': order_id} if order_id else {})})
        coverage['complete'] = False
    try:
        if supply_id is not None:
            ids = [identifier(supply_id)]
        else:
            meta, reasons = {}, []
            def discover(op, params):
                coverage['list_pages'] += 1
                try:
                    return verified_body(fetch(op, params), store=store)
                except AdapterError as exc:
                    raise _Unavailable(failure_reason(exc)) from None
            ids, complete = _supply_ids(discover,
                {'filter': {'states': list(statuses or STATES)}, 'sort_by': sort_by, 'sort_dir': 'DESC'},
                100, max_pages, '', meta, reasons.append)
            ids = list(dict.fromkeys(identifier(x) for x in ids))
            if not complete:
                for reason in reasons:
                    gap(reason)
        coverage['discovered'] = len(ids)
        for start in range(0, len(ids), 50):
            wanted = ids[start:start + 50]
            try:
                orders = _records(verified_body(fetch('SupplyOrderGet', {'order_ids': [int(x) for x in wanted]}),
                    store=store, order_id=wanted[0] if len(wanted) == 1 else None), 'orders')
                mapped = {}
                for order in orders:
                    oid = identifier(order.get('order_id'))
                    if oid not in wanted or oid in mapped:
                        raise _Unavailable('order_membership_conflict')
                    mapped[oid] = order
            except (AdapterError, _Unavailable, ValueError) as exc:
                reason = failure_reason(exc) if isinstance(exc, AdapterError) else 'order_get_unavailable_or_invalid'
                for oid in wanted:
                    gap(reason, oid)
                continue
            for oid in wanted:
                proof = {'order_id': oid, 'children': [], 'complete': False}
                proofs.append(proof)
                try:
                    order = mapped.get(oid)
                    if order is None:
                        raise _Unavailable('requested_order_missing')
                    row = _order_row(order, store)
                    if supply_id is None and row['state'] not in (statuses or STATES):
                        raise _Unavailable('requested_state_mismatch')
                    for child in _records(order, 'supplies'):
                        keys = {('supply', identifier(child.get('supply_id'))),
                                ('bundle', _text(child.get('bundle_id'), 'bundle_id'))}
                        if keys & owners:
                            raise _Unavailable('ambiguous_child_or_bundle_membership')
                        owners.update(keys)
                    row['items'] = composition(order, fetch, max_pages, proof['children'], store=store)
                    rows.append(row)
                    proof['complete'] = True
                except AdapterError as exc:
                    gap(failure_reason(exc), oid)
                except _Unavailable as exc:
                    gap(str(exc), oid)
                except (ValueError, TypeError, KeyError):
                    gap('required_order_or_line_fields_invalid', oid)
    except AdapterError as exc:
        gap(failure_reason(exc))
    except (_Unavailable, ValueError, TypeError):
        gap('supply_discovery_invalid')
    coverage['verified'] = len(rows)
    envelope = {'schemaVersion': 'fbo-supply.v1', 'store': store,
                'capturedAt': _captured(), 'scope': 'id' if supply_id is not None else 'recent',
                'withBundle': True, 'rows': rows}
    manifest = {'status': ('partial' if rows else 'blocked') if gaps else 'ok',
                'coverage': coverage, 'gaps': gaps, 'orders': proofs}
    if gaps:
        envelope['rows'] = []
    return envelope, manifest


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('invalid_supply_arguments')


def _parser(command):
    p = Parser(prog=command, allow_abbrev=False, add_help=False)
    p.add_argument('--store', required=True)
    p.add_argument('--live', required=True, choices=['seller'])
    p.add_argument('--status', action='append', choices=STATES)
    p.add_argument('--sort-by', choices=['ORDER_STATE_UPDATED_AT'], default='ORDER_STATE_UPDATED_AT')
    p.add_argument('--max-pages', type=int, default=100)
    p.add_argument('--supply-id')
    return p


def run(command, argv, stdin, stdout, stderr, environ):
    """Validate before opening the sole, store-bound read-only gateway."""
    code, reason = 2, 'invalid_supply_arguments'
    try:
        if command not in COMMANDS:
            raise ValueError('command')
        parser = _parser(command)
        if argv == ['--help']:
            stdout.write(parser.format_help())
            return 0
        names = [x.split('=', 1)[0] for x in argv if x.startswith('--')]
        if any(names.count(x) > 1 for x in names if x != '--status'):
            raise ValueError('duplicate_option')
        args = parser.parse_args(argv)
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', args.store):
            raise ValueError('store')
        if not 1 <= getattr(args, 'max_pages', 1) <= 100:
            raise ValueError('max_pages')
        if getattr(args, 'supply_id', None) is not None:
            _integer(args.supply_id, 'supply_id')
        if args.supply_id is not None and args.status:
            raise ValueError('scope')
        if environ.get('OZON_CLI_STORE') != args.store:
            reason, code = 'store_mismatch', 3
            raise _Unavailable(reason)
    except (ValueError, TypeError, _Unavailable):
        stderr.write(json.dumps({'status': 'blocked', 'gaps': [{'reason': reason}],
                                 'coverage': {'complete': False}}) + '\n')
        return code
    try:
        # Gateway owns real environment/credential binding; no second transport.
        with Gateway(args.store) as gateway:
            data, manifest = collect(args.store, gateway.supply, supply_id=args.supply_id,
                statuses=args.status, sort_by=args.sort_by, max_pages=args.max_pages)
        serialized = json.dumps(data, ensure_ascii=False, allow_nan=False) + '\n'
        diagnostic = json.dumps(manifest, ensure_ascii=False, allow_nan=False) + '\n'
        if manifest['status'] == 'ok':
            stdout.write(serialized)
        stderr.write(diagnostic)
        return 0 if manifest['status'] == 'ok' else 3
    except _Unavailable as exc:
        reason = str(exc)
    except (ValueError, TypeError, KeyError):
        reason = 'required_order_or_line_fields_invalid'
    except Exception as exc:
        reason = failure_reason(exc)
    stderr.write(json.dumps({'status': 'blocked', 'gaps': [{'reason': reason}],
                             'coverage': {'complete': False}}) + '\n')
    return 3
