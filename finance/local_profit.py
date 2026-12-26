"""Opt-in, hash-pinned adapter; no financial formulas and no fixture code loading."""
import copy
import contextlib
import io
import hashlib
import math
from pathlib import Path
import types

from ozon_runtime import get_path

from . import implementation as impl

ENGINE_SHA256 = '4ea01f2b0955fac8658e4ae8af443aa73097720745f69c563fa4bf87560da5f8'
FIELDS = ('purchase', 'domestic_logistics', 'labeling', 'tax_pct', 'extra_fee_rub', 'ads_rub')


class EngineUnavailable(Exception):
    pass


def _path_error_reason(exc):
    reason = getattr(exc, 'reason', None)
    if reason == 'empty':
        return 'engine_path_unavailable'
    if reason == 'relative':
        return 'engine_path_not_absolute'
    return 'engine_path_configuration_invalid'


def _load_engine():
    """Compile exactly the bytes verified, never reopen the path to execute it."""
    try:
        name = get_path('OZON_FINANCE_PROFIT_FILE', default=None)
    except ValueError as exc:
        raise EngineUnavailable(_path_error_reason(exc)) from None
    if not name:
        raise EngineUnavailable('engine_path_unavailable')
    path = Path(name)
    if not path.is_absolute():
        raise EngineUnavailable('engine_path_not_absolute')
    try:
        with path.open('rb') as stream:
            content = stream.read(16 * 1024 * 1024 + 1)
    except OSError:
        raise EngineUnavailable('engine_file_unavailable') from None
    if len(content) > 16 * 1024 * 1024 or hashlib.sha256(content).hexdigest() != ENGINE_SHA256:
        raise EngineUnavailable('engine_sha256_mismatch')
    module = types.ModuleType('_ozon_finance_profit_verified_local')
    module.__file__ = str(path)
    try:
        # A non-main namespace avoids executing the legacy CLI entry point.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            exec(compile(content, str(path), 'exec'), module.__dict__)
    except (ImportError, SystemExit):
        raise EngineUnavailable('engine_dependency_unavailable') from None
    except Exception:
        raise EngineUnavailable('engine_load_failed') from None
    if not callable(getattr(module, 'analyze', None)) or not callable(getattr(module, 'compute_profit', None)):
        raise EngineUnavailable('engine_functions_unavailable')
    return module.analyze, module.compute_profit


def _number(value, name):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError('nonfinite ' + name)
        value = repr(value)
    n = impl._money(value, name)
    f = float(n)
    if not math.isfinite(f):
        raise ValueError(name + ' exceeds legacy float range')
    return f


def _output(value):
    # The legacy engine uses floats. Preserve repr, never silently round money.
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError('nonfinite engine output')
        return repr(value)
    if isinstance(value, dict):
        return {str(k): _output(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_output(v) for v in value]
    return impl._jsonable(value)


def profit(opts, data):
    if impl._scalar(opts, 'engine', True) != 'ozon-finance-profit':
        raise ValueError('unsupported finance profit engine')
    level = impl._scalar(opts, 'level', True)
    if level not in ('sku', 'store'):
        raise ValueError('level must be sku or store')
    # SKU is necessary for an unambiguous legacy native-cost scope. No inferred
    # product mapping or apportioning of a multi-product accrual is performed.
    sku = impl._scalar(opts, 'sku')
    if level == 'sku' and not sku:
        raise ValueError('local engine sku level requires explicit sku')
    if opts.get('posting') is not None or opts.get('type') is not None:
        raise ValueError('local profit requires complete scoped accruals; posting/type filters unsupported')
    if opts.get('currency') is not None and impl._scalar(opts, 'currency') != 'RUB':
        raise ValueError('local profit accrual currency must be RUB')
    if opts.get('scheme') is not None and impl._scalar(opts, 'scheme') not in ('fbo', 'fbs'):
        raise ValueError('scheme must be fbo or fbs')
    costs, fx = impl._file(opts, 'costs'), impl._file(opts, 'fx_source')
    if not isinstance(costs, dict) or not isinstance(fx, dict):
        raise ValueError('costs and fx-source must be objects')
    if 'items' in costs:
        raise ValueError('local engine requires native_costs schema, not legacy items')
    finance = data.get('finance', {})
    if not isinstance(finance, dict):
        raise ValueError('finance must be an object')
    out = impl._base(opts)
    reasons = out['missing_reasons']
    out.update(level=level, result=None, net_profit_confirmed=False,
               calculation_source='ozon-finance-profit', engine_sha256=ENGINE_SHA256,
               numeric_rule='explicit decimal to legacy float; finite output floats serialized by repr without rounding',
               collection_performed=False, writes_performed=0)
    source = finance.get('profit_accruals')
    # Raw posting is an object, not the normalized posting string. Apply only
    # source time/pagination/store filters here, then prove whole-row SKU scope.
    filtered = {k: v for k, v in opts.items() if k not in
                ('sku', 'offer_id', 'product_id', 'posting', 'type', 'currency', 'batch', 'scheme')}
    ledger = impl._records(source, filtered, 'finance.profit_accruals')
    out['accruals'] = ledger
    reasons.extend(ledger['missing_reasons'])
    a, b, cutoff, _ = impl._window(opts)
    start = end = None
    if not isinstance(source, dict) or not source.get('period_start') or not source.get('period_end'):
        reasons.append('accrual_period_evidence_unavailable')
    else:
        start, end = impl._stamp(source['period_start']), impl._stamp(source['period_end'])
        if start >= end:
            raise ValueError('accrual period must be nonempty and half-open')
        if a and (a != start or b != end):
            reasons.append('requested_period_does_not_match_accrual_period')
        if cutoff and end > cutoff:
            reasons.append('future_window')
    if not ledger['rows']:
        reasons.append('accruals_unavailable')
    raw_rows, skus, seen = [], set(), set()
    for raw in ledger['rows']:
        r = copy.deepcopy(raw)
        ref = r.get('row_id')
        if not isinstance(ref, str) or not ref:
            reasons.append('accrual_row_id_unavailable')
        elif ref in seen:
            raise ValueError('duplicate profit accrual row_id')
        seen.add(ref)
        event = r.get('occurred_at')
        observed = r.get('observed_at')
        if not event or not observed:
            reasons.append('accrual_time_evidence_unavailable')
        else:
            at, obs = impl._stamp(event), impl._stamp(observed)
            if start and not start <= at < end:
                reasons.append('accrual_outside_period')
            if obs < at:
                reasons.append('accrual_observed_before_event')
        for key in ('batch', 'scheme'):
            if opts.get(key) is not None and str(r.get(key, '')) != impl._scalar(opts, key):
                reasons.append('accrual_' + key + '_unproven')
        if r.get('total_amount') is None:
            reasons.append('total_amount_unavailable')
        else:
            total = r['total_amount']
            if isinstance(total, dict):
                if total.get('currency') != 'RUB' or total.get('amount') is None:
                    reasons.append('total_amount_currency_or_amount_unavailable')
                else:
                    total['amount'] = _number(total['amount'], 'total_amount')
            else:
                if r.get('currency') != 'RUB':
                    reasons.append('accrual_currency_unproven')
                r['total_amount'] = _number(total, 'total_amount')
        posting = r.get('posting')
        products = posting.get('products') if isinstance(posting, dict) else None
        if not isinstance(products, list) or not products:
            reasons.append('posting_products_unavailable')
        else:
            for product in products:
                if not isinstance(product, dict):
                    raise ValueError('posting products must be objects')
                product_sku = product.get('sku')
                if not isinstance(product_sku, str) or not product_sku:
                    raise ValueError('product sku must be nonempty string')
                skus.add(product_sku)
                qty = product.get('quantity')
                if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                    raise ValueError('product quantity must be positive integer')
                commission = product.get('commission')
                if not isinstance(commission, dict):
                    reasons.append('commission_unavailable')
                    continue
                for key in ('sale_amount', 'sale_price', 'sale_commission'):
                    if commission.get(key) is None:
                        reasons.append('commission_missing:' + key)
                    else:
                        commission[key] = _number(commission[key], key)
        raw_rows.append(r)
    # Do not split total_amount or invent allocation formulas for mixed SKUs.
    if len(skus) != 1 or (sku and skus != {sku}):
        reasons.append('single_sku_scope_unproven; multi_sku_allocation_unsupported')
    native = costs.get('native_costs')
    if not isinstance(native, dict):
        native = {}
        reasons.append('native_costs_unavailable')
    elif set(native) - set(FIELDS):
        raise ValueError('unknown native_costs fields')
    converted = {}
    for key in FIELDS:
        if native.get(key) is None:
            reasons.append('cost_missing:' + key)
        else:
            amount = impl._money(native[key], key)
            if amount < 0 or (key == 'tax_pct' and amount > 100):
                raise ValueError('invalid cost range: ' + key)
            converted[key] = _number(native[key], key)
    if costs.get('schema') != 'ozon-finance-profit/v1':
        reasons.append('native_cost_schema_unproven')
    if costs.get('store') != out['store']:
        reasons.append('cost_store_unproven')
    if skus != {costs.get('sku')}:
        reasons.append('cost_product_unproven')
    if costs.get('currency') != 'CNY' or not costs.get('source'):
        reasons.append('cost_currency_or_source_unavailable')
    for key in ('batch', 'scheme'):
        if opts.get(key) is not None and costs.get(key) != impl._scalar(opts, key):
            reasons.append('cost_' + key + '_unproven')
    if costs.get('allocation_policy') != 'actual_supersedes_estimate':
        reasons.append('actual_estimate_allocation_unproven')
    # Each supplementary RUB amount must be outside the accrual ledger. An
    # already-booked actual is represented by explicit zero, never deducted twice.
    evidence = costs.get('supplemental_evidence', {})
    if not isinstance(evidence, dict):
        raise ValueError('supplemental_evidence must be object')
    for key in FIELDS:
        item = evidence.get(key)
        if not isinstance(item, dict) or not item.get('source') or item.get('basis') not in ('outside_accruals', 'already_in_accruals', 'explicit_zero'):
            reasons.append('supplemental_evidence_missing:' + key)
        elif item['basis'] != 'outside_accruals' and key in converted and converted[key] != 0:
            raise ValueError('already booked/zero supplemental cost must be explicit zero')
    if fx.get('method') != 'batch' or not fx.get('source'):
        reasons.append('single_batch_fx_evidence_unavailable')
    if fx.get('store') != out['store'] or fx.get('sku') != costs.get('sku'):
        reasons.append('fx_scope_unproven')
    if not fx.get('batch') or fx.get('batch') != costs.get('batch'):
        reasons.append('fx_cost_batch_unproven')
    rate = None
    if fx.get('rub_to_cny') is None:
        reasons.append('fx_rate_unavailable')
    else:
        rate = _number(fx['rub_to_cny'], 'rub_to_cny')
        if rate <= 0:
            raise ValueError('rub_to_cny must be positive')
    for label, env in (('cost', costs), ('fx', fx)):
        for key, expected in (('period_start', start), ('period_end', end)):
            if not env.get(key):
                reasons.append(label + '_period_evidence_unavailable')
            elif impl._stamp(env[key]) != expected:
                reasons.append(label + '_period_mismatch')
        if not env.get('observed_at'):
            reasons.append(label + '_observation_unavailable')
        elif cutoff and impl._stamp(env['observed_at']) > cutoff:
            reasons.append(label + '_history_unavailable')
        else:
            impl._stamp(env['observed_at'])
    accrual_types = finance.get('types')
    if not isinstance(accrual_types, dict) or not accrual_types:
        reasons.append('accrual_types_unavailable')
    out['fx'] = fx
    out['cost_input'] = costs
    if reasons:
        out.update(status='partial', missing_reasons=sorted(set(reasons)),
                   next_step='provide complete native accruals, single-SKU aligned costs and single-batch FX; no engine invoked')
        return out
    try:
        analyze, compute = _load_engine()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            analyzed = analyze(raw_rows, copy.deepcopy(accrual_types))
            value = compute(analyzed, converted, rub_to_cny=rate)
        out.update(result=_output(value), analyzed=_output(analyzed),
                   qualification='local established engine calculation, not a platform-tested or independently confirmed net profit')
    except EngineUnavailable as exc:
        reasons.append(str(exc))
        out['status'] = 'partial'
    except (ImportError, SystemExit):
        reasons.append('engine_dependency_unavailable')
        out['status'] = 'partial'
    except Exception as exc:
        reasons.append('profit_engine_failed:' + type(exc).__name__)
        out.update(status='partial', result=None)
    return out
