"""Read-only checks for a listing draft and a single promotion.

Catalog evidence is a local, operator-supplied snapshot for one category/type.
It contains complete=true, description_category_id, type_id, attributes
[{id, is_required, dictionary_value_ids}] (empty ids mean free text), and
qualification {offer_id, status: verified | not_required}. It is never sent.
"""
from datetime import datetime
from decimal import Decimal
import re

import listing
from machine import report_failure
import trade


def _report(**meta):
    return dict(items=[], errors=[], warnings=[], unverified=[], meta=meta, complete=False)


def _finish(report):
    report['complete'] = not (report['errors'] or report['unverified'])
    return report


def _positive(value, bits=64):
    return type(value) is int and 0 < value < 2 ** (bits - 1)


def _rules(catalog):
    rules = {}
    attrs = catalog.get('attributes')
    if type(attrs) is not list:
        raise ValueError
    for rule in attrs:
        if type(rule) is not dict or rule.keys() != {'id', 'is_required', 'dictionary_value_ids'}:
            raise ValueError
        ident, ids = rule['id'], rule['dictionary_value_ids']
        if (not _positive(ident) or ident in rules or type(rule['is_required']) is not bool
                or type(ids) is not list or not all(_positive(n) for n in ids) or len(set(ids)) != len(ids)):
            raise ValueError
        rules[ident] = (rule['is_required'], set(ids))
    return rules


def _check_attributes(attrs, rules, report):
    # Match listing's single-product attribute subset. No path or raw values
    # are accepted from, or returned to, the caller as diagnostic evidence.
    seen = set()
    errors = report['errors']
    if type(attrs) is not list or len(attrs) > 100:
        errors.append({'code': 'invalid_attributes'})
        return
    for index, attr in enumerate(attrs):
        issue = {'index': index}
        if (type(attr) is not dict or not attr.keys() <= {'id', 'complex_id', 'values'}
                or not _positive(attr.get('id')) or attr['id'] in seen
                or type(attr.get('values')) is not list or not 1 <= len(attr['values']) <= 100):
            errors.append(dict(issue, code='invalid_attribute'))
            continue
        ident = attr['id']
        seen.add(ident)
        if type(attr.get('complex_id', 0)) is not int or attr.get('complex_id', 0) != 0:
            report['unverified'].append(dict(issue, code='complex_attribute'))
        if rules is not None and ident not in rules:
            errors.append(dict(issue, code='attribute_not_in_catalog'))
            continue
        ids = rules[ident][1] if rules is not None else None
        for value in attr['values']:
            try:
                if (type(value) is not dict or not value or not value.keys() <= {'dictionary_value_id', 'value'}):
                    raise ValueError
                if 'value' in value:
                    listing._attribute_text(ident, value['value'])
                if 'dictionary_value_id' in value and not _positive(value['dictionary_value_id']):
                    raise ValueError
            except ValueError:
                errors.append(dict(issue, code='invalid_attribute_value'))
                break
            if ids is not None and (value.get('dictionary_value_id') not in ids
                                    if ids else 'dictionary_value_id' in value):
                errors.append(dict(issue, code='dictionary_value_mismatch'))
                break
    for ident, (required, _) in (rules or {}).items():
        if required and ident not in seen:
            errors.append(dict(code='required_attribute_missing', attribute_id=ident))


def validate(draft: dict, catalog: dict | None = None) -> dict:
    """Check the native single item produced by listing create, offline only."""
    report = _report(scope='offline_listing', platform_verified=False)
    errors, gaps = report['errors'], report['unverified']
    if type(draft) is not dict:
        errors.append({'code': 'invalid_draft'})
        return report
    dimensions = ('depth', 'width', 'height', 'weight')
    category = ('description_category_id', 'type_id')
    allowed = {'offer_id', 'name', 'currency_code', 'price', 'old_price', 'vat', 'primary_image',
               'images', 'attributes', 'weight_unit', 'dimension_unit', *dimensions, *category}
    if draft.keys() - allowed:
        gaps.append({'code': 'unsupported_draft_fields'})
    for key in ('offer_id', 'name'):
        try:
            listing._text(draft.get(key))
        except ValueError:
            errors.append(dict(code='invalid_text', field=key))
    for key in (*category, *dimensions):
        if not _positive(draft.get(key), 32 if key in dimensions else 64):
            errors.append(dict(code='invalid_integer', field=key))
    for key, unit in [('dimension_unit', 'mm'), ('weight_unit', 'g')]:
        if draft.get(key) != unit:
            errors.append(dict(code='invalid_unit', field=key))
    if type(draft.get('currency_code')) is not str or draft['currency_code'] not in trade.CURRENCIES:
        errors.append({'code': 'invalid_currency'})
    try:
        price = Decimal(listing._decimal(draft.get('price'), True))
        if 'old_price' in draft:
            old = Decimal(listing._decimal(draft['old_price']))
            if old and old < price:
                raise ValueError
    except ValueError:
        errors.append({'code': 'invalid_price'})
    try:
        vat = Decimal(listing._decimal(draft.get('vat')))
        if vat not in {Decimal(v) for v in ('0', '0.05', '0.07', '0.1', '0.2', '0.22')}:
            raise ValueError
    except ValueError:
        errors.append({'code': 'invalid_vat'})
    try:
        images = draft.get('images', [])
        if type(images) is not list:
            raise ValueError
        listing._images([draft.get('primary_image'), *images])
    except ValueError:
        errors.append({'code': 'invalid_images'})

    rules = None
    # The local format is a whole snapshot. Never discard pagination,
    # projection or error metadata from a raw response to make it fit.
    fields = {'complete', *category, 'attributes', 'qualification'}
    if type(catalog) is not dict or catalog.keys() != fields or catalog.get('complete') is not True:
        gaps.append({'code': 'catalog_incomplete'})
    elif not all(_positive(catalog.get(k)) and catalog[k] == draft.get(k) for k in category):
        errors.append({'code': 'category_type_mismatch'})
    else:
        try:
            rules = _rules(catalog)
        except ValueError:
            gaps.append({'code': 'invalid_catalog_attributes'})
        qualification = catalog.get('qualification')
        if (type(qualification) is not dict or qualification.keys() != {'offer_id', 'status'}
                or qualification.get('offer_id') != draft.get('offer_id')
                or qualification.get('status') not in ('verified', 'not_required')):
            gaps.append({'code': 'qualification_unverified'})
    attrs = draft.get('attributes', [])
    _check_attributes(attrs, rules, report)
    report['items'].append(dict(attribute_count=len(attrs) if type(attrs) is list else None))
    return _finish(report)


def _read(g, op, params):
    return trade._request(g, op, params, members=op in (trade.MEMBERS, trade.CANDIDATES))


_AUTO = 'ActionsAutoAddProductsListV2'
_SWITCH = 'auto_add_to_ozon_actions_list_enabled'


def _bad_page():
    report_failure('pagination_incomplete')
    raise ValueError


def _products(g, op, **params):
    # trade.read loses the pagination evidence. Require a stable total,
    # explicit terminal cursor (or offset == total) and unique product IDs.
    collection, ident, cursor = {
        trade.MEMBERS: ('products', 'id', 'last_id'),
        trade.CANDIDATES: ('products', 'id', 'last_id'),
        _AUTO: ('products', 'product_id', None),
        trade.PRICES: ('items', 'product_id', 'cursor'),
    }[op]
    rows, cursors = {}, set()
    total = None
    for _ in range(20):
        if cursor is None:
            params['offset'] = len(rows)
        page = _read(g, op, dict(params, limit=100))
        products = page.get(collection)
        count = page.get('total', page.get('total_items') if op == trade.PRICES else None)
        if (type(products) is not list or len(products) > 100 or type(count) is not int or not 0 <= count <= 2000
                or total is not None and count != total
                or type(page.get('total_items', count)) is not int or page.get('total_items', count) != count):
            _bad_page()
        total = count
        for row in products:
            if type(row) is not dict or not _positive(row.get(ident)) or row[ident] in rows:
                _bad_page()
            rows[row[ident]] = row
        more = len(rows) < total
        if len(rows) > total or page.get('has_next', more) is not more or (more and not products):
            _bad_page()
        if cursor:
            token = page.get(cursor)
            if (type(token) is not str or len(token) > 4096 or token.strip() != token
                    or token in cursors or bool(token) != more):
                _bad_page()
            cursors.add(token)
            params[cursor] = token
        if not more:
            return rows
    _bad_page()


def _dates(dates):
    if type(dates) is not list or len(dates) > 20:
        raise ValueError
    seen = set()
    for date in dates:
        if (type(date) is not str or not re.fullmatch(
                r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?'
                r'(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])', date)):
            raise ValueError
        instant = datetime.fromisoformat(date.replace('Z', '+00:00'))
        if instant in seen:
            raise ValueError
        seen.add(instant)
    return list(dates)


def _audit_row(pid, row, scope, report, date=None):
    item = dict(product_id=pid, scope=scope)
    gaps = report['unverified']
    if scope == 'member':
        if row.get('add_mode') in ('AUTO', 'SELLER'):
            item['add_mode'] = row['add_mode']
        else:
            gaps.append(dict(item, code='add_mode_unverified'))
    if date:
        item['auto_add_date'] = date
    key = 'action_price_to_auto_add' if date else 'action_price'
    try:
        price, action = row.get('price'), row.get(key)
        if type(price) is not dict or type(action) is not dict:
            raise ValueError
        currency = price.get('currency')
        if (type(currency) is not str or currency not in trade.CURRENCIES or action.get('currency') != currency
                or row.get('currency', currency) != currency):
            raise ValueError
        base = listing._decimal(price.get('amount'), True)
        actual = listing._decimal(action.get('amount'), True)
        item[key] = actual
        item.update(price=base, currency=currency, action_price_delta=format(Decimal(actual) - Decimal(base), 'f'))
    except ValueError:
        gaps.append(dict(item, code='price_comparison_unverified'))
    report['items'].append(item)


def _scheduled(g, aid, report):
    offers = {}
    counts = report['meta']['auto_add_counts']
    scheduled = 0
    for date in report['meta']['auto_add_dates'] or []:
        try:
            rows = _products(g, _AUTO, action_id=aid, auto_add_date=date)
        except Exception:
            report['errors'].append(dict(code='auto_add_list_incomplete', auto_add_date=date))
            counts.append(dict(auto_add_date=date, count=None))
            continue
        scheduled += len(rows)
        if scheduled > 2000:
            report['errors'].append({'code': 'auto_add_limit_exceeded'})
            break
        counts.append(dict(auto_add_date=date, count=len(rows)))
        for pid, row in rows.items():
            if 'offer_id' in row:
                offer = row['offer_id']
                if type(offer) is not str or not offer.strip() or offers.get(pid, offer) != offer:
                    offers[pid] = None
                else:
                    offers[pid] = offer
            _audit_row(pid, row, 'auto_add', report, date)
    return offers


def _switches(g, report, offers):
    # The price endpoint supplies the automatic-entry switch only. Its price
    # must never replace either side of a comparison returned by an action.
    ids = sorted({row['product_id'] for row in report['items']})
    flags, by_offer, conflicts = {}, {}, set()
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        try:
            rows = _products(g, trade.PRICES, filter=dict(product_id=list(map(str, batch)), visibility='ALL'))
            if rows.keys() != set(batch):
                raise ValueError
        except Exception:
            report['errors'].append(dict(code='switch_batch_incomplete', batch=start // 100))
            continue
        for pid, row in rows.items():
            price = row.get('price')
            offer = row.get('offer_id')
            if 'offer_id' in row or pid in offers:
                if type(offer) is not str or not offer.strip() or offers.get(pid, offer) != offer:
                    conflicts.add(pid)
                elif by_offer.setdefault(offer, pid) != pid:
                    conflicts.update((by_offer[offer], pid))
            if type(price) is not dict or type(price.get(_SWITCH)) is not bool:
                report['unverified'].append(dict(code='auto_add_switch_unverified', product_id=pid))
            else:
                flags[pid] = price[_SWITCH]
    for pid in sorted(conflicts):
        report['unverified'].append(dict(code='offer_identity_mismatch', product_id=pid))
        flags.pop(pid, None)
    for item in report['items']:
        if item['product_id'] in flags:
            item[_SWITCH] = flags[item['product_id']]


def audit(g, opts: dict) -> dict:
    """Inspect one promotion. A candidate is not evidence of automatic entry."""
    trade._options(opts, ('action_id',))
    aid = trade._integer(opts['action_id'])
    report = _report(action_id=aid, auto_add_dates=None, auto_add_counts=[], member_count=None, candidate_count=None)
    report['warnings'].append({'code': 'auto_add_schedule_does_not_confirm_future_membership'})
    try:
        actions = _read(g, trade.ACTIONS, {})['result']
        if type(actions) is not list:
            raise ValueError
        matches = []
        for row in actions:
            ident = row['id']
            # Promos.id is a double in the local contract. Accept only exact
            # integral values, rejecting floats beyond the safe integer range.
            if type(ident) is float and ident.is_integer() and ident < 2**53:
                ident = int(ident)
            if not _positive(ident):
                raise ValueError
            if ident == aid:
                matches.append(row)
        action, = matches
    except Exception:
        report['errors'].append({'code': 'action_unavailable_or_ambiguous'})
        return report
    try:
        report['meta']['auto_add_dates'] = _dates(action.get('auto_add_dates'))
    except ValueError:
        report['unverified'].append({'code': 'auto_add_dates_unverified'})
    member_ids = set()
    for scope, op in [('member', trade.MEMBERS), ('candidate', trade.CANDIDATES)]:
        try:
            products = _products(g, op, action_id=aid)
        except Exception:
            report['errors'].append(dict(scope=scope, code='incomplete_product_list'))
            continue
        report['meta'][scope + '_count'] = len(products)
        if scope == 'member':
            member_ids.update(products)
            count = action.get('participating_products_count', len(products))
            if type(count) not in (int, float) or count != len(products):
                report['unverified'].append({'code': 'member_count_conflict'})
        else:
            for pid in sorted(member_ids.intersection(products)):
                report['unverified'].append(dict(code='membership_conflict', product_id=pid))
        for pid, row in products.items():
            _audit_row(pid, row, scope, report)
    offers = _scheduled(g, aid, report)
    _switches(g, report, offers)
    return _finish(report)
