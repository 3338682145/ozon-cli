"""Deterministic local adapters. No transport, credentials, subprocess, or imports of plugins."""
import copy
import json
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_ANALYZE = _COMPUTE = _PRICING = None


def configure_adapters(*, analyze=None, compute_profit=None, pricing=None):
    """Host injection of established read-only engines; never import a fixture module.

    analyze(accruals, types); compute_profit(result, costs, rub_to_cny=...)
    pricing(context) -> existing engine's JSON-compatible result. Host must ensure
    these callables are pure/local and do not perform collection or business writes.
    Passing no arguments resets all adapters.
    """
    global _ANALYZE, _COMPUTE, _PRICING
    if any(x is not None and not callable(x) for x in (analyze, compute_profit, pricing)):
        raise ValueError('adapter must be callable')
    if (analyze is None) != (compute_profit is None):
        raise ValueError('analyze and compute_profit must be configured together')
    _ANALYZE, _COMPUTE, _PRICING = analyze, compute_profit, pricing


def _scalar(opts, key, required=False):
    v = opts.get(key)
    if isinstance(v, list):
        if len(v) != 1:
            raise ValueError(key + ' requires one value per row')
        v = v[0]
    if required and (v is None or v == ''):
        raise ValueError('missing ' + key)
    if v is not None and (isinstance(v, (dict, list, bool)) or not isinstance(v, (str, int))):
        raise ValueError('invalid ' + key)
    return str(v) if v is not None else None


def _money(value, name='amount'):
    if isinstance(value, (bool, float)) or value is None:
        raise ValueError(name + ' must be an exact decimal string or integer')
    try:
        n = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('invalid ' + name) from exc
    if not n.is_finite():
        raise ValueError('non-finite ' + name)
    return n


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, float):
        raise ValueError('engine must return decimal strings, not floating point amounts')
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise ValueError('engine result is not JSON compatible')


def _file(opts, key):
    name = _scalar(opts, key, True)
    try:
        p = Path(name)
        if not p.is_file() or p.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('invalid/oversized ' + key + ' JSON file')
        with p.open(encoding='utf-8') as f:
            return json.load(f, parse_float=str)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('cannot read ' + key + ' JSON file') from exc


def _stamp(value):
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (ValueError, TypeError) as exc:
        raise ValueError('timestamp must be RFC3339 with timezone') from exc
    if dt.tzinfo is None:
        raise ValueError('timestamp must have timezone')
    return dt.astimezone(timezone.utc)


def _window(opts):
    start, end = _scalar(opts, 'from'), _scalar(opts, 'to')
    if bool(start) != bool(end):
        raise ValueError('from and to are required together')
    tzname = _scalar(opts, 'tz') or 'UTC'
    try:
        tz = ZoneInfo(tzname)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('invalid IANA tz') from exc
    a = b = None
    if start:
        try:
            d1, d2 = date.fromisoformat(start), date.fromisoformat(end)
            if d2 < d1:
                raise ValueError('reversed dates')
            a = datetime.combine(d1, time.min, tz).astimezone(timezone.utc)
            b = datetime.combine(d2 + timedelta(days=1), time.min, tz).astimezone(timezone.utc)
        except (ValueError, OverflowError) as exc:
            raise ValueError('invalid business date window') from exc
    cutoff = _scalar(opts, 'as_of')
    return a, b, _stamp(cutoff) if cutoff else None, tzname


def _base(opts):
    a, b, cutoff, tz = _window(opts)
    return {'status': 'ok', 'store': _scalar(opts, 'store', True),
            'source': {'kind': 'local_snapshot', 'platform_verified': False},
            'window': {'from_inclusive': a.isoformat() if a else None,
                       'to_exclusive': b.isoformat() if b else None, 'tz': tz,
                       'as_of': cutoff.isoformat() if cutoff else None},
            'missing_reasons': []}


def _positive(opts, key, default):
    value = _scalar(opts, key)
    if value is None:
        return default
    if not value.isdigit() or int(value) < 1:
        raise ValueError(key + ' must be a positive integer')
    return int(value)


def _records(snapshot, opts, name):
    """Read a normalized source. Never fill absent dates/metrics with current/zero."""
    result = _base(opts)
    result['source']['key'] = name
    missing = result['missing_reasons']
    if snapshot is None:
        result.update(status='partial', rows=[], observed_at=None, completeness='unavailable')
        missing.append('history_unavailable' if opts.get('as_of') else 'source_unavailable')
        return result
    if isinstance(snapshot, list):
        env = {'rows': snapshot}
    elif isinstance(snapshot, dict):
        env = snapshot
    else:
        raise ValueError(name + ' must be a list or snapshot object')
    if env.get('error'):
        missing.append(str(env['error']))
    rows = env.get('rows', [])
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ValueError(name + '.rows must be a list of objects')
    a, b, cutoff, tzname = _window(opts)
    allowed = []
    excluded = {}
    def reject(reason):
        excluded[reason] = excluded.get(reason, 0) + 1
    for raw in rows:
        r = copy.deepcopy(raw)
        # Exact string comparison intentionally preserves leading zero identifiers.
        if str(r.get('store', '')) != result['store']:
            continue
        if any(opts.get(k) is not None and str(r.get(k, '')) != _scalar(opts, k)
               for k in ('sku', 'offer_id', 'product_id', 'posting', 'type', 'currency',
                         'batch', 'campaign_id', 'action_id', 'scheme')):
            continue
        observed = r.get('observed_at', env.get('observed_at'))
        if cutoff and (not observed or _stamp(observed) > cutoff):
            reject('history_unavailable')
            continue
        # Complete statistical windows cannot leak future data into a replay.
        end = r.get('period_end', env.get('period_end'))
        if cutoff and end and _stamp(end) > cutoff:
            reject('future_window')
            continue
        event = r.get('occurred_at', r.get('date', r.get('period_start', env.get('period_start'))))
        if event:
            if len(str(event)) == 10:
                try:
                    dt = datetime.combine(date.fromisoformat(event), time.min, ZoneInfo(tzname)).astimezone(timezone.utc)
                except ValueError as exc:
                    raise ValueError('invalid row date') from exc
            else:
                dt = _stamp(event)
            if cutoff and dt > cutoff:
                reject('future_event')
                continue
            if (a and dt < a) or (b and dt >= b):
                continue
        elif a or cutoff:
            reject('event_time_unavailable')
            continue
        if observed is not None:
            r.setdefault('observed_at', observed)
        allowed.append(r)
    limit = _positive(opts, 'limit', 1000)
    max_pages = _positive(opts, 'max_pages', 100)
    cursor = _scalar(opts, 'cursor')
    if cursor is not None and cursor != str(env.get('cursor', '')):
        raise ValueError('cursor does not match supplied snapshot page')
    pages = env.get('pages_fetched', 1 if rows else 0)
    if not isinstance(pages, int) or isinstance(pages, bool) or pages < 0:
        raise ValueError('pages_fetched must be a nonnegative integer')
    # A premerged snapshot cannot be sliced into invented source pages.
    if pages > max_pages:
        allowed = []
        missing.append('snapshot_exceeds_max_pages; provide bounded source snapshot')
    truncated = len(allowed) > limit
    output = allowed[:limit]
    if truncated:
        missing.append('limit')
    if env.get('complete') is not True:
        missing.append('source_completeness_unknown' if 'complete' not in env else 'source_incomplete')
    if env.get('next_cursor'):
        missing.append('more_source_pages')
    missing.extend(excluded)
    result.update(rows=output, observed_at=env.get('observed_at'),
                  coverage=copy.deepcopy(env.get('coverage')), excluded=excluded,
                  pagination={'pages_fetched': pages, 'returned': len(output),
                              'matching_known': len(allowed), 'total': env.get('total'),
                              'total_basis': env.get('total_basis', 'snapshot_only'),
                              'next_cursor': env.get('next_cursor'), 'truncated': truncated},
                  completeness='partial' if missing else 'complete')
    if missing:
        result['status'] = 'partial'
    return result


def _finance(command, opts, data):
    verb = command.split()[1]
    key = 'transactions' if verb == 'export' else verb
    finance = data.get('finance', {})
    if not isinstance(finance, dict):
        raise ValueError('finance must be an object')
    result = _records(finance.get(key), opts, 'finance.' + key)
    totals = {}
    for r in result['rows']:
        if r.get('amount') is None or not r.get('currency'):
            result['missing_reasons'].append('amount_or_currency_missing')
            continue
        n = _money(r['amount'])
        totals[r['currency']] = totals.get(r['currency'], Decimal(0)) + n
    # A balance is a point-in-time stock, never a flow summed across dates.
    result['measure'] = {'transactions': 'transaction_flow', 'accruals': 'accrual_flow',
                         'settlement': 'settlement_net', 'cashflow': 'cash_flow',
                         'balance': 'closing_balance'}[key]
    # Only source-envelope provenance can qualify the transactions projection.
    # Options, row fields and other finance sources cannot relabel its measure.
    snapshot = finance.get(key)
    if (key == 'transactions' and isinstance(snapshot, dict)
            and snapshot.get('source_basis') == 'seller_accrual_projection'):
        result['source_basis'] = 'seller_accrual_projection'
        result['source']['source_basis'] = 'seller_accrual_projection'
        result['measure'] = 'accrual_flow'
        result['legacy_transaction_equivalent'] = False
        result['qualification'] = (
            'Seller accrual projection, not native transactions, settlement, '
            'balance or net profit; totals cover known accrual rows only')
    result['known_row_totals'] = None if key == 'balance' else {k: str(v) for k, v in totals.items()}
    if key == 'balance':
        result['balance_rows_not_summed'] = True
    if verb == 'export':
        result['export_rows'] = copy.deepcopy(result['rows'])
        result['traceability'] = (
            'original row_id/accrual_id and source rows retained; no synthetic transaction_id or platform receipt'
            if result.get('source_basis') == 'seller_accrual_projection' else
            'original row_id/transaction_id retained; no synthetic platform receipt')
    if result['missing_reasons']:
        result['status'] = 'partial'
    return result


def _reconcile(opts):
    basis, statement = _file(opts, 'basis'), _file(opts, 'statement')
    left = _records(basis, opts, 'basis')
    right = _records(statement, opts, 'statement')
    def index(rows):
        groups, seen = {}, {}
        for r in rows:
            required = ('row_id', 'posting', 'sku', 'component', 'currency', 'amount')
            if any(r.get(k) is None or r.get(k) == '' for k in required):
                raise ValueError('reconcile rows require ' + ','.join(required))
            ref = str(r['row_id'])
            if ref in seen:
                if seen[ref] != r:
                    raise ValueError('conflicting reconciliation row_id')
                continue
            seen[ref] = r
            key = tuple(str(r[k]) for k in ('store', 'posting', 'sku', 'component', 'currency'))
            group = groups.setdefault(key, {'amount': Decimal(0), 'row_ids': []})
            group['amount'] += _money(r['amount'])
            group['row_ids'].append(ref)
        return groups
    l, r = index(left['rows']), index(right['rows'])
    matches = []
    for key in sorted(l.keys() | r.keys()):
        x, y = l.get(key), r.get(key)
        diff = y['amount'] - x['amount'] if x and y else None
        matches.append(dict(zip(('store', 'posting', 'sku', 'component', 'currency'), key),
                            basis_amount=str(x['amount']) if x else None,
                            statement_amount=str(y['amount']) if y else None,
                            difference=str(diff) if diff is not None else None,
                            basis_rows=x['row_ids'] if x else [],
                            statement_rows=y['row_ids'] if y else [],
                            status='matched' if diff == 0 else 'missing_basis' if not x else 'missing_statement' if not y else 'difference'))
    out = _base(opts)
    out.update(status='ok' if left['status'] == right['status'] == 'ok' and all(x['status'] == 'matched' for x in matches) else 'partial',
               matches=matches, sources={'basis': left, 'statement': right},
               difference_rule='statement minus basis, exact decimals, per currency/component; absence is null',
               return_quantity_inferred=False)
    return out


def _costs(opts):
    costs = _file(opts, 'costs')
    if not isinstance(costs, dict) or not isinstance(costs.get('items'), list) or not costs['items']:
        raise ValueError('costs must contain nonempty items list')
    missing = []
    for item in costs['items']:
        if not isinstance(item, dict):
            raise ValueError('cost items must be objects')
        for key in ('procurement', 'logistics', 'tax'):
            if item.get(key) is None:
                missing.append(key)
            else:
                if _money(item[key], key) < 0:
                    raise ValueError('negative ' + key)
        for key in ('currency', 'source', 'period_start', 'period_end'):
            if not item.get(key):
                missing.append(key)
    return costs, sorted(set(missing))


def _profit(opts, data):
    level = _scalar(opts, 'level', True)
    if level not in ('sku', 'store'):
        raise ValueError('level must be sku or store')
    if level == 'sku' and not any(opts.get(k) for k in ('sku', 'offer_id', 'product_id')):
        raise ValueError('sku level requires product identifier')
    costs, missing_costs = _costs(opts)
    fx = _file(opts, 'fx_source')
    if not isinstance(fx, dict) or not all(k in fx for k in ('rub_to_cny', 'source', 'method', 'observed_at')):
        raise ValueError('fx-source requires rub_to_cny, source, method, observed_at')
    rate = _money(fx['rub_to_cny'], 'rub_to_cny')
    if rate <= 0 or fx['method'] not in ('batch', 'transaction'):
        raise ValueError('positive batch/transaction exchange rate required')
    cutoff = _window(opts)[2]
    finance = data.get('finance', {})
    ledger = _records(finance.get('accruals'), opts, 'finance.accruals')
    out = _base(opts)
    reasons = list(ledger['missing_reasons'])
    reasons.extend('cost_missing:' + k for k in missing_costs)
    if cutoff and _stamp(fx['observed_at']) > cutoff:
        reasons.append('fx_history_unavailable')
    types = finance.get('types')
    if types is None:
        reasons.append('accrual_types_unavailable')
    if not ledger['rows']:
        reasons.append('accruals_unavailable')
    if _ANALYZE is None or _COMPUTE is None:
        reasons.append('external_profit_engine_unavailable')
    out.update(level=level, accruals=ledger, fx=fx, result=None,
               net_profit_confirmed=False, missing_reasons=reasons)
    # Incomplete accounts are not sent to the profit engine as a complete net-profit claim.
    if reasons:
        out['status'] = 'partial'
        out['next_step'] = 'provide period-aligned complete accruals/costs/FX and established local engine'
        return out
    try:
        analyzed = _ANALYZE(copy.deepcopy(ledger['rows']), copy.deepcopy(types))
        value = _COMPUTE(analyzed, copy.deepcopy(costs), rub_to_cny=rate)
        out['result'] = _jsonable(value)
        out['calculation_source'] = 'host_injected_existing_analyze_compute_profit'
        out['net_profit_confirmed'] = False
        out['qualification'] = 'existing engine output; cost-period alignment and actual-versus-estimate allocation require engine evidence'
    except Exception as exc:
        out.update(status='partial', result=None)
        reasons.append('profit_engine_failed:' + type(exc).__name__)
    return out


def _simulate(opts):
    scenarios, rates = _file(opts, 'scenarios'), _file(opts, 'rates')
    costs, missing = _costs(opts)
    currency, scheme = _scalar(opts, 'currency', True), _scalar(opts, 'scheme', True)
    if scheme not in ('fbo', 'fbs'):
        raise ValueError('scheme must be fbo or fbs')
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError('scenarios must be nonempty list')
    ids = set()
    for s in scenarios:
        if not isinstance(s, dict) or not s.get('id') or s['id'] in ids:
            raise ValueError('each scenario requires unique id')
        ids.add(s['id'])
        if _money(s.get('price'), 'price') <= 0:
            raise ValueError('scenario price must be positive')
        if s.get('currency', currency) != currency:
            raise ValueError('scenario currency mismatch')
        if s.get('promotion_price') is not None and _money(s['promotion_price']) <= 0:
            raise ValueError('promotion_price must be positive')
    if not isinstance(rates, dict):
        raise ValueError('rates must be object')
    for key in ('category_id', 'dimensions', 'scheme', 'effective_from', 'effective_to', 'source', 'currency'):
        if not rates.get(key):
            missing.append('rates.' + key)
    if rates.get('scheme', scheme) != scheme or rates.get('currency', currency) != currency:
        raise ValueError('rates scheme/currency mismatch')
    if opts.get('ad_spend') is not None and _money(_scalar(opts, 'ad_spend')) < 0:
        raise ValueError('ad-spend must not be negative')
    if opts.get('return_rate') is not None and not Decimal(0) <= _money(_scalar(opts, 'return_rate')) <= Decimal(1):
        raise ValueError('return-rate must be fraction 0..1')
    out = _base(opts)
    out.update(scenarios=scenarios, result=None, kind='forecast_not_actual_or_ad_increment',
               missing_reasons=sorted(set(missing)))
    if _PRICING is None:
        out['missing_reasons'].append('external_pricing_engine_unavailable')
    if out['missing_reasons']:
        out['status'] = 'partial'
        return out
    context = {'scenarios': scenarios, 'rates': rates, 'costs': costs, 'currency': currency,
               'scheme': scheme, 'ad_spend': opts.get('ad_spend'), 'return_rate': opts.get('return_rate'),
               'window': out['window'], 'store': out['store']}
    try:
        out['result'] = _jsonable(_PRICING(copy.deepcopy(context)))
        out['calculation_source'] = 'host_injected_existing_pricing_engine'
    except Exception as exc:
        out['status'] = 'partial'
        out['missing_reasons'].append('pricing_engine_failed:' + type(exc).__name__)
    return out


_SOURCES = {'products', 'listing', 'prices', 'stocks', 'orders', 'returns', 'ads',
            'promotions', 'history', 'keywords', 'finance', 'profit', 'changes', 'batches'}


def _inspect(command, opts, data):
    kind = command.split()[1]
    include = opts.get('include')
    if not include:
        raise ValueError('include is required; no implicit collection')
    values = include if isinstance(include, list) else [include]
    names = list(dict.fromkeys(n.strip() for v in values for n in str(v).split(',') if n.strip()))
    if not names or set(names) - _SOURCES:
        raise ValueError('unsupported include source')
    if kind == 'sku' and not any(opts.get(k) for k in ('sku', 'offer_id', 'product_id')):
        raise ValueError('inspect sku requires product identifier')
    if kind == 'ads':
        _scalar(opts, 'campaign_id', True)
    if kind == 'promotion':
        _scalar(opts, 'action_id', True)
    if kind == 'change' and not (opts.get('plan') or opts.get('as_of')):
        raise ValueError('inspect change requires plan or as-of')
    if kind == 'batch':
        _scalar(opts, 'batch', True)
    snapshots = data.get('snapshots', {})
    if not isinstance(snapshots, dict):
        raise ValueError('snapshots must be an object')
    sources = {}
    for name in names:
        # Only named sources are examined. History never falls back to current data.
        snapshot = data.get('history') if name == 'history' else data.get('products') if name == 'products' else snapshots.get(name)
        sources[name] = _records(snapshot, opts, name)
    out = _base(opts)
    out.update(kind=kind, sources=sources, selected_sources=names,
               status='partial' if any(v['status'] != 'ok' for v in sources.values()) else 'ok',
               writes_performed=0, collection_performed=False,
               interpretation={'ads': 'campaign and SKU/model metrics retained separately, never summed',
                               'promotion': 'price and profit snapshots remain distinct; no new profit formula',
                               'change': 'readback status is not evidence of business effect',
                               'batch': 'per-product and whole-card totals not added together',
                               'sku': 'known source rows only; no absent values imputed'}[kind])
    if opts.get('plan'):
        plan = _file(opts, 'plan')
        if not isinstance(plan, dict):
            raise ValueError('plan must be JSON object')
        # Do not expose potentially sensitive request bodies from another module's plan.
        out['plan_reference'] = {'provided': True, 'execution': 'not_permitted_by_inspect'}
    if opts.get('costs'):
        _, missing = _costs(opts)
        out['cost_coverage'] = {'missing': missing, 'profit_recalculated': False}
    return out


def handle(command, options, row, data):
    from . import COMMANDS
    if command not in COMMANDS:
        raise ValueError('unknown finance command')
    if not all(isinstance(x, dict) for x in (options, row, data)):
        raise ValueError('options, row, and data must be objects')
    opts = dict(options)
    opts.update(row)
    if opts.get('apply'):
        raise ValueError('read-only finance/inspection commands reject apply')
    _base(opts)
    # Multiple product identifiers must resolve to the same same-store object.
    identifiers = {k: _scalar(opts, k) for k in ('sku', 'offer_id', 'product_id') if opts.get(k) is not None}
    if len(identifiers) > 1:
        products = data.get('products', [])
        if isinstance(products, dict):
            products = products.get('rows', [])
        if not isinstance(products, list):
            raise ValueError('products must be list or snapshot')
        matches = [p for p in products if isinstance(p, dict) and str(p.get('store')) == _scalar(opts, 'store')
                   and all(str(p.get(k, '')) == v for k, v in identifiers.items())]
        if len(matches) != 1:
            raise ValueError('product identifiers conflict or ownership is unproven')
    if command.startswith('inspect '):
        result = _inspect(command, opts, data)
    elif command == 'finance reconcile':
        result = _reconcile(opts)
    elif command == 'finance profit':
        result = _profit(opts, data)
    elif command == 'price simulate':
        result = _simulate(opts)
    else:
        result = _finance(command, opts, data)
    if row.get('row_id') is not None:
        result['row_id'] = row['row_id']
    return result
