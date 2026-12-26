"""Shared validation boundary for the public package handler."""
from datetime import date
from . import implementation as impl
from . import inspection


def handle(command, options, row, data):
    from . import COMMANDS
    if command not in COMMANDS:
        raise ValueError('unknown finance command')
    if not all(isinstance(x, dict) for x in (options, row, data)):
        raise ValueError('options, row, data must be objects')
    opts = dict(options)
    opts.update(row)
    if opts.get('apply'):
        raise ValueError('read-only commands reject apply')
    impl._base(opts)
    impl._positive(opts, 'limit', 1000)
    impl._positive(opts, 'max_pages', 100)
    ids = {}
    for key in ('store', 'sku', 'offer_id', 'product_id', 'posting', 'campaign_id', 'action_id', 'batch'):
        if key in opts:
            val = impl._scalar(opts, key, True)
            if key in ('sku', 'offer_id', 'product_id'):
                ids[key] = val
    if len(ids) > 1:
        products = data.get('products', [])
        if isinstance(products, dict):
            products = products.get('rows', [])
        if not isinstance(products, list):
            raise ValueError('products must be a list or snapshot')
        matches = [p for p in products if isinstance(p, dict) and str(p.get('store')) == impl._scalar(opts, 'store')
                   and all(str(p.get(k, '')) == v for k, v in ids.items())]
        if len(matches) != 1:
            raise ValueError('product identifiers conflict or ownership is unproven')
    if command == 'finance reconcile' and opts.get('archive_kind') is not None:
        from .logistics_archive import reconcile
        result = reconcile(opts, data)
    elif opts.get('archive_kind') is not None or opts.get('archive_store') is not None:
        raise ValueError('archive options require finance reconcile --archive-kind logistics')
    elif command.startswith('inspect '):
        result = inspection.handle(command, opts, data)
    elif command == 'finance profit' and opts.get('engine') is not None:
        from .local_profit import profit
        result = profit(opts, data)
    elif command == 'finance profit':
        # Require explicit alignment evidence before invoking an external net-profit engine.
        level = impl._scalar(opts, 'level', True)
        if level not in ('sku', 'store') or (level == 'sku' and not ids):
            raise ValueError('profit requires level sku/store and identifier for sku level')
        costs, _ = impl._costs(opts)
        fx = impl._file(opts, 'fx_source')
        if not isinstance(fx, dict) or not all(k in fx for k in ('rub_to_cny', 'source', 'method', 'observed_at')):
            raise ValueError('invalid fx-source schema')
        if impl._money(fx['rub_to_cny']) <= 0 or fx['method'] not in ('batch', 'transaction'):
            raise ValueError('positive batch/transaction FX required')
        impl._stamp(fx['observed_at'])
        finance = data.get('finance', {})
        if not isinstance(finance, dict):
            raise ValueError('finance must be an object')
        source = finance.get('accruals')
        reasons = []
        if not isinstance(source, dict) or not source.get('period_start') or not source.get('period_end'):
            reasons.append('accrual_period_evidence_unavailable')
        else:
            start, end = impl._stamp(source['period_start']), impl._stamp(source['period_end'])
            if start > end:
                raise ValueError('reversed accrual period')
            a, b, cutoff, _ = impl._window(opts)
            if a and (a != start or b != end):
                reasons.append('requested_period_does_not_match_accrual_period')
            for cost in costs['items']:
                if not cost.get('period_start') or not cost.get('period_end'):
                    reasons.append('cost_period_evidence_unavailable')
                elif impl._stamp(cost['period_start']) != start or impl._stamp(cost['period_end']) != end:
                    reasons.append('cost_period_mismatch')
                if str(cost.get('store', '')) != impl._scalar(opts, 'store'):
                    reasons.append('cost_store_unproven')
                if ids and not all(str(cost.get(k, '')) == v for k, v in ids.items()):
                    reasons.append('cost_product_unproven')
                if opts.get('batch') and str(cost.get('batch', '')) != impl._scalar(opts, 'batch'):
                    reasons.append('cost_batch_mismatch')
                if cutoff and (not cost.get('observed_at') or impl._stamp(cost['observed_at']) > cutoff):
                    reasons.append('cost_history_unavailable')
        if costs.get('allocation_policy') != 'actual_supersedes_estimate':
            reasons.append('actual_estimate_allocation_unproven')
        if reasons:
            result = impl._base(opts)
            result.update(status='partial', result=None, net_profit_confirmed=False,
                          missing_reasons=sorted(set(reasons)),
                          next_step='provide aligned source/cost evidence and actual_supersedes_estimate policy; no engine invoked')
        else:
            result = impl.handle(command, opts, row, data)
    elif command == 'price simulate' and (opts.get('engine') is not None or opts.get('form') is not None):
        from .local_quote import simulate
        result = simulate(opts)
    elif command == 'price simulate':
        scenarios, rates = impl._file(opts, 'scenarios'), impl._file(opts, 'rates')
        if isinstance(rates, dict) and rates.get('effective_from') and rates.get('effective_to'):
            try:
                first, last = date.fromisoformat(rates['effective_from']), date.fromisoformat(rates['effective_to'])
                if first > last:
                    raise ValueError('reversed rate validity')
                if not isinstance(scenarios, list):
                    raise ValueError('scenarios must be list')
                for scenario in scenarios:
                    if not isinstance(scenario, dict) or not scenario.get('at'):
                        raise ValueError('each scenario requires at YYYY-MM-DD')
                    at = date.fromisoformat(scenario['at'])
                    if not first <= at <= last:
                        raise ValueError('scenario outside rate validity')
            except (TypeError, ValueError) as exc:
                raise ValueError('invalid scenario/rate validity dates') from exc
        result = impl.handle(command, opts, row, data)
    else:
        result = impl.handle(command, opts, row, data)
    if row.get('row_id') is not None:
        result['row_id'] = row['row_id']
    return result
