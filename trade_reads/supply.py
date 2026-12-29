"""FBO inbound order reads, not consumer FBO postings. No transport or writes."""
from copy import deepcopy
import json

from . import _Unavailable, _integer, _records, _supply_ids, _text

STATES = (
    'DATA_FILLING', 'READY_TO_SUPPLY', 'ACCEPTED_AT_SUPPLY_WAREHOUSE',
    'IN_TRANSIT', 'ACCEPTANCE_AT_STORAGE_WAREHOUSE',
    'REPORTS_CONFIRMATION_AWAITING', 'REPORT_REJECTED', 'COMPLETED',
    'REJECTED_AT_SUPPLY_WAREHOUSE', 'CANCELLED', 'OVERDUE',
)
SORTS = ('ORDER_CREATION', 'ORDER_STATE_UPDATED_AT', 'TIMESLOT_FROM_UTC', 'TIMESLOT_FROM_LOCAL')


def _id(value):
    return type(value) in (str, int) and str(value).isascii() and str(value).isdigit() and 0 < int(value) < 2**63


def _scalar_fields(item, fields):
    return {k: deepcopy(item[k]) for k in fields if type(item.get(k)) in (str, int, bool)}


def _bundle(fetch, bundle_id, limit, max_pages):
    """One bundle per request: response items have no bundle identifier."""
    lines, conflicts, reasons, seen = {}, set(), [], {''}
    token, complete, total = '', False, None
    for _ in range(max_pages):
        request = {'bundle_ids': [bundle_id], 'limit': limit}
        if token:
            request['last_id'] = token
        try:
            body = fetch('SupplyOrderBundle', request)
            batch = _records(body, 'items')
        except _Unavailable as exc:
            reasons.append(str(exc))
            break
        count = body.get('total_count')
        if type(count) is not int or count < 0 or (total is not None and count != total):
            reasons.append('bundle_total_missing_invalid_or_changed')
        else:
            total = count
        before = len(lines)
        for item in batch:
            sku, quantity, offer = item.get('sku'), item.get('quantity'), item.get('offer_id')
            if not _id(sku) or type(quantity) is not int or quantity <= 0 or quantity >= 2**31:
                reasons.append('bundle_item_identifier_or_quantity_invalid')
                if _id(sku):
                    conflicts.add(str(sku))
                continue
            try:
                _text(offer, 'offer_id')
            except ValueError:
                reasons.append('bundle_item_offer_id_missing_or_invalid')
                conflicts.add(str(sku))
                continue
            line = {'sku': str(sku), 'offer_id': offer, 'quantity': quantity}
            key = line['sku']
            if key in lines and lines[key] != line:
                reasons.append('bundle_sku_conflict')
                conflicts.add(key)
            else:
                lines[key] = line  # Exact cross-page replay does not add quantity.
        more = body.get('has_next')
        if type(more) is not bool:
            reasons.append('bundle_has_next_missing_or_invalid')
            break
        if not more:
            if total is None or len(lines) != total:
                reasons.append('bundle_total_mismatch')
            complete = not reasons
            break
        next_token = body.get('last_id')
        if not isinstance(next_token, str) or not next_token or len(next_token) > 4096 or any(ord(c) < 32 for c in next_token):
            reasons.append('bundle_next_cursor_missing_or_invalid')
            break
        if not batch or next_token in seen or len(lines) == before:
            reasons.append('bundle_empty_or_repeated_page_or_cursor')
            break
        seen.add(next_token)
        token = next_token
    else:
        reasons.append('bundle_max_pages_reached')
    items = [line for sku, line in lines.items() if sku not in conflicts]
    return {'bundle_id': bundle_id, 'items': items, 'complete': complete,
            'known_quantity_subtotal': sum(x['quantity'] for x in items) if items or complete else None,
            'quantity_total': sum(x['quantity'] for x in items) if complete else None,
            'missing_reasons': list(dict.fromkeys(reasons))}


def _items(fetch, order, args, limit, max_pages, missing):
    raw = order.get('supplies')
    if not isinstance(raw, list) or not raw or any(not isinstance(x, dict) for x in raw):
        missing('supply_children_missing_or_invalid')
        return {'items_complete': False, 'quantity_total': None, 'known_quantity_subtotal': None,
                'bundle_reads': [], 'items': []}
    seen_supplies, seen_bundles, bundles, issues = set(), set(), [], []
    requested = args.get('bundle_id')
    for child in raw:
        sid, bid = child.get('supply_id'), child.get('bundle_id')
        if not _id(sid) or not isinstance(bid, str) or not bid.strip() or len(bid) > 256 or any(ord(c) < 32 for c in bid):
            issues.append('supply_bundle_membership_missing_or_invalid')
            continue
        # Child IDs are numeric: aliases such as 101 and "0101" cannot
        # establish independent supplies, even when their bundle IDs differ.
        if int(sid) in seen_supplies or bid in seen_bundles:
            issues.append('supply_bundle_membership_ambiguous')
            continue
        seen_supplies.add(int(sid))
        seen_bundles.add(bid)
    # Ambiguous ownership invalidates the set, not merely the repeated child.
    if issues:
        for reason in issues:
            missing(reason)
        return {'items_complete': False, 'quantity_total': None, 'known_quantity_subtotal': None,
                'bundle_reads': [], 'items': []}
    if requested and requested not in seen_bundles:
        missing('bundle_membership_not_verified')
        return {'items_complete': False, 'quantity_total': None, 'known_quantity_subtotal': None,
                'bundle_reads': [], 'items': []}
    for child in raw:
        if requested and child['bundle_id'] != requested:
            continue
        result = _bundle(fetch, child['bundle_id'], limit, max_pages)
        result.update(supply_id=str(child['supply_id']), state=child.get('state') if child.get('state') in STATES else None,
                      in_transit=True if child.get('state') == 'IN_TRANSIT' else (False if child.get('state') in STATES else None))
        bundles.append(result)
        for reason in result['missing_reasons']:
            missing(reason)
    # Addition is justified only by unique child-supply/bundle membership and
    # consistent per-SKU identity. Keep per-bundle provenance even after summing.
    merged, conflicts = {}, set()
    for bundle in bundles:
        for line in bundle['items']:
            sku = line['sku']
            source = {'supply_id': bundle['supply_id'], 'bundle_id': bundle['bundle_id'], 'quantity': line['quantity']}
            if sku in merged:
                if merged[sku]['offer_id'] != line['offer_id']:
                    conflicts.add(sku)
                    continue
                merged[sku]['quantity'] += line['quantity']
                merged[sku]['sources'].append(source)
            else:
                merged[sku] = {**line, 'sources': [source]}
    if conflicts:
        missing('cross_bundle_sku_identity_conflict')
    items = [line for sku, line in merged.items() if sku not in conflicts]
    complete = bool(bundles) and all(b['complete'] for b in bundles) and not conflicts
    subtotal = sum(x['quantity'] for x in items) if items or complete else None
    return {'items': items, 'bundle_reads': bundles, 'items_complete': complete,
            'known_quantity_subtotal': subtotal, 'quantity_total': subtotal if complete else None,
            'items_scope': 'bundle' if requested else 'order'}


def collect(command, args, fetch, stamp, limit, max_pages, cursor, meta, missing):
    """Return projected order rows and explicit completeness to the trade seam."""
    listing = command == 'supply list'
    with_items = command == 'supply items' or args.get('with_items') is True
    if 'with_items' in args and (not listing or args['with_items'] is not True):
        raise ValueError('--with-items is a supply list switch')
    status = args.get('status')
    if status is not None and status not in STATES:
        raise ValueError('status must be an official supply order state')
    if not listing and cursor:
        raise ValueError('supply detail reads cannot resume an order-list cursor')
    if listing:
        if args.get('supply_id') or args.get('bundle_id'):
            raise ValueError('supply list does not accept supply-id/bundle-id; use items/show')
        filt = args.get('filter', {'states': [status] if status else list(STATES)})
        if isinstance(filt, str):
            try:
                filt = json.loads(filt)
            except ValueError:
                raise ValueError('filter must be a JSON object') from None
        if not isinstance(filt, dict) or not isinstance(filt.get('states'), list) or not filt['states'] or any(x not in STATES for x in filt['states']):
            raise ValueError('filter.states must be a nonempty array of official states')
        if status and filt['states'] != [status]:
            raise ValueError('status conflicts with filter.states')
        sort_by, sort_dir = args.get('sort_by', 'ORDER_CREATION'), args.get('sort_dir', 'DESC')
        if sort_by not in SORTS or sort_dir not in ('ASC', 'DESC'):
            raise ValueError('invalid supply sort enum')
        ids, complete = _supply_ids(fetch, {'filter': deepcopy(filt), 'sort_by': sort_by, 'sort_dir': sort_dir},
                                    limit, max_pages, cursor, meta, missing)
    else:
        if not args.get('supply_id'):
            raise _Unavailable('supply_id_required_bundle_only_not_supported')
        ident = _text(args['supply_id'], 'supply_id')
        ids, complete = [_integer(ident, 'supply_id')], True
    output = []
    for offset in range(0, len(ids), 50):
        wanted = [int(x) for x in ids[offset:offset + 50]]
        try:
            orders = _records(fetch('SupplyOrderGet', {'order_ids': wanted}), 'orders')
        except _Unavailable as exc:
            missing(str(exc))
            orders, complete = [], False
        for ident in wanted:
            matches = [x for x in orders if _id(x.get('order_id')) and int(x['order_id']) == ident]
            if len(matches) != 1 or matches[0].get('store', args['store']) != args['store']:
                missing('supply_missing_ambiguous_or_identifier_conflict')
                complete = False
                if listing:
                    output.append(stamp({'order_id': str(ident), 'supply_id': str(ident), 'details_complete': False,
                                         'in_transit': None, 'quantity_total': None}))
                continue
            order = matches[0]
            state = order.get('state')
            if state not in STATES:
                missing('supply_state_missing_or_unknown')
                complete = False
            # If a listed order changed state between List and Get, do not
            # silently drop it or claim a complete snapshot of the filter.
            expected_states = filt['states'] if listing else ([status] if status else None)
            if expected_states and state not in expected_states:
                missing('supply_state_filter_mismatch_or_changed')
                complete = False
            record = stamp(_scalar_fields(order, ('created_date', 'state_updated_date', 'order_number')))
            record.update(order_id=str(ident), supply_id=str(ident), details_complete=True,
                          status=state if state in STATES else None, in_transit=True if state == 'IN_TRANSIT' else (False if state in STATES else None))
            record['matches_status_filter'] = state in expected_states if expected_states and state in STATES else None
            children = order.get('supplies')
            if isinstance(children, list):
                record['child_supplies'] = [_scalar_fields(x, ('supply_id', 'bundle_id', 'state')) for x in children if isinstance(x, dict)]
                if any(not isinstance(x, dict) or x.get('state') not in STATES for x in children):
                    missing('supply_child_state_missing_or_unknown')
                    complete = False
            # Plan only; never label a booking or deprecated arrival_date as ETA.
            slot = order.get('timeslot')
            if isinstance(slot, dict) and isinstance(slot.get('timeslot'), dict):
                record['planned_timeslot'] = _scalar_fields(slot['timeslot'], ('from', 'to'))
            record['confirmed_eta'] = None
            if with_items:
                record.update(_items(fetch, order, args, limit, max_pages, missing))
                complete = complete and record['items_complete']
                if args.get('bundle_id') and record['bundle_reads']:
                    record['bundle_id'] = args['bundle_id']
            elif command == 'supply acceptance':
                missing('supply_section_not_available_in_allowlisted_get')
            elif args.get('bundle_id'):
                missing('bundle_membership_not_verified')
            output.append(record)
    meta['scope'] = 'orders_and_items' if with_items else 'order_summaries'
    return output, complete
