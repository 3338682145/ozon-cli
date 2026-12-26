"""Five business views over selected normalized sources, without calling collectors."""
import copy
from .implementation import (_base, _records, _scalar, _file, _costs, _SOURCES)


def handle(command, opts, data):
    kind = command.split()[1]
    include = opts.get('include')
    if not include:
        raise ValueError('include is required')
    values = include if isinstance(include, list) else [include]
    if any(not isinstance(v, str) for v in values):
        raise ValueError('include must contain source names')
    names = list(dict.fromkeys(n.strip() for v in values for n in v.split(',') if n.strip()))
    if not names or set(names) - _SOURCES:
        raise ValueError('unsupported include source')
    if kind == 'sku' and not any(opts.get(k) for k in ('sku', 'offer_id', 'product_id')):
        raise ValueError('inspect sku requires product identifier')
    if kind == 'ads':
        _scalar(opts, 'campaign_id', True)
    if kind == 'promotion':
        _scalar(opts, 'action_id', True)
    if kind == 'batch':
        _scalar(opts, 'batch', True)
    if kind == 'change' and not (opts.get('plan') or opts.get('as_of')):
        raise ValueError('inspect change requires plan or as-of')
    if opts.get('plan') and not isinstance(_file(opts, 'plan'), dict):
        raise ValueError('plan must be JSON object')
    snapshots = data.get('snapshots', {})
    if not isinstance(snapshots, dict):
        raise ValueError('snapshots must be an object')
    sources = {}
    for name in names:
        snapshot = data.get('history') if name == 'history' else data.get('products') if name == 'products' else snapshots.get(name)
        source_opts = dict(opts)
        # Campaign/action membership applies to those sources, not to unrelated stock facts.
        if name != 'ads':
            source_opts.pop('campaign_id', None)
        if name != 'promotions':
            source_opts.pop('action_id', None)
        # Keep campaign totals beside explicitly requested SKU metrics, never sum them.
        if name == 'ads':
            for key in ('sku', 'offer_id', 'product_id'):
                source_opts.pop(key, None)
        try:
            src = _records(snapshot, source_opts, name)
            if name == 'ads' and any(opts.get(k) for k in ('sku', 'offer_id', 'product_id')):
                src['rows'] = [r for r in src['rows'] if r.get('level') == 'campaign' or
                               all(str(r.get(k, '')) == _scalar(opts, k) for k in ('sku', 'offer_id', 'product_id') if opts.get(k))]
                src['pagination']['returned'] = len(src['rows'])
            sources[name] = src
        except ValueError:
            sources[name] = dict(_base(opts), status='partial', rows=[],
                                 missing_reasons=['invalid_normalized_source'], completeness='unavailable',
                                 observed_at=None)
        src = sources[name]
        observations = list(dict.fromkeys(r.get('observed_at') for r in src['rows']))
        src['freshness'] = {'observed_at': src.get('observed_at'),
                            'row_observations': observations,
                            'staleness_threshold': None, 'assessment': 'caller_policy_required'}
        if src['rows'] and not any(observations):
            src['missing_reasons'].append('observation_time_unavailable')
            src.update(status='partial', completeness='partial')
    out = _base(opts)
    out.update(kind=kind, sources=sources, selected_sources=names,
               status='partial' if any(v['status'] != 'ok' for v in sources.values()) else 'ok',
               writes_performed=0, collection_performed=False)
    def rows(name):
        return copy.deepcopy(sources.get(name, {}).get('rows', []))
    if kind == 'sku':
        out['product_view'] = {'identifiers': {k: opts[k] for k in ('sku', 'offer_id', 'product_id') if k in opts},
                               'facts_by_source': {n: rows(n) for n in names},
                               'missing_values_imputed': False}
    elif kind == 'ads':
        campaign, product, unknown = [], [], []
        for r in rows('ads'):
            level = r.get('level')
            (campaign if level == 'campaign' else product if level == 'sku' else unknown).append(r)
        out['advertising_view'] = {'campaign_id': _scalar(opts, 'campaign_id'),
                                   'campaign_metrics': campaign, 'sku_metrics': product,
                                   'unclassified_metrics': unknown,
                                   'attribution_is_increment': False,
                                   'product_context': rows('products'), 'stock_context': rows('stocks')}
    elif kind == 'promotion':
        out['promotion_view'] = {'action_id': _scalar(opts, 'action_id'),
                                 'membership': rows('promotions'), 'price_observations': rows('prices'),
                                 'existing_profit_output': rows('profit'), 'profit_recalculated': False,
                                 'context_scope': 'price/profit are product context, not assumed promotion-attributable',
                                 'missing_profit_reason': None if rows('profit') else 'profit_snapshot_not_selected_or_unavailable'}
    elif kind == 'change':
        comparisons = []
        for r in rows('changes'):
            before, after, expected = r.get('before'), r.get('after'), r.get('expected')
            fields = []
            if isinstance(before, dict) and isinstance(after, dict):
                for field in sorted(before.keys() | after.keys()):
                    if field not in before or field not in after or before[field] != after[field]:
                        fields.append({'field': field, 'before_present': field in before,
                                       'after_present': field in after, 'before': before.get(field),
                                       'after': after.get(field)})
            expected_known = isinstance(expected, dict) and isinstance(after, dict)
            matches = expected_known and all(k in after and after[k] == v for k, v in expected.items())
            comparisons.append({'row_id': r.get('row_id'), 'sku': r.get('sku'), 'changed_fields': fields,
                                'readback': 'matches_expected' if matches else 'difference' if expected_known else 'unknown',
                                'business_effect': 'not_inferred_from_readback'})
        out['change_view'] = {'comparisons': comparisons, 'plan_provided': bool(opts.get('plan')),
                              'normalization_accepted_implicitly': False,
                              'missing_reason': None if comparisons else 'normalized_changes_unavailable'}
    else:
        groups = {}
        for name in names:
            for r in rows(name):
                key = str(r.get('group', 'unclassified'))
                groups.setdefault(key, []).append({'source': name, 'row': r})
        out['batch_view'] = {'batch': _scalar(opts, 'batch'), 'groups': groups,
                             'card_and_product_metrics_summed': False, 'missing_days_extrapolated': False}
    if opts.get('costs'):
        _, missing = _costs(opts)
        out['cost_coverage'] = {'missing': missing, 'profit_recalculated': False}
    return out
