"""Boundary validation and completeness normalization for the growth module."""
from copy import deepcopy
import json
from pathlib import Path
from . import implementation as impl

COMMANDS = deepcopy(impl.COMMANDS)
for _command in ('market search', 'market product', 'ops daily', 'ops weekly'):
    COMMANDS[_command]['options'] += ['archive-kind', 'archive-store', 'observed-at']
    COMMANDS[_command]['help'] += '；授权本地归档：--archive-kind wordstat|seerfar|wts（market search/product）、ozon-market --source ozon-market（仅 market search）或 cockpit|workbook（ops daily/weekly） --snapshot PATH；互斥与示例见 growth/README_archive.md'


def handle(command, options, row, data):
    if command not in COMMANDS:
        raise ValueError('未知 growth 命令')
    merged = {**options, **row}
    impl._ident(merged, 'store', True)
    if command.startswith('analytics '):
        impl._require(merged, 'shop_id')
        if command != 'analytics funnel':
            impl._require(merged, 'sku')
    # Validate common options on every path, including blocked paths.
    for key in ('limit', 'max_pages', 'cursor'):
        v = impl._one(merged, key)
        if v is not None:
            try:
                n = int(v)
                if isinstance(v, bool) or str(n) != str(v) or n < (0 if key == 'cursor' else 1):
                    raise ValueError()
            except (TypeError, ValueError):
                raise ValueError(f'{key}: 无效整数') from None
    window = impl._window(merged)
    impl._window(merged, 'baseline_')
    impl._window(merged, 'after_')
    as_of = impl._stamp(impl._one(merged, 'as_of')) if merged.get('as_of') else None
    for key in ('confirm_report_access', 'collect'):
        if key in merged and not isinstance(merged[key], bool):
            raise ValueError(f'{key}: 必须是布尔开关')
    if merged.get('include') and command not in ('ops daily', 'ops weekly', 'ops batch', 'ops compare'):
        raise ValueError('该命令不支持 include；仅 ops 组合查询支持逐源选择')
    if command.startswith('ads ') and command.split()[1] in ('stats', 'expense', 'attribution', 'compare', 'increment', 'health') and not merged.get('from'):
        raise ValueError('广告统计和比较必须提供 from/to')
    if (command.startswith('analytics ') or command in ('ops daily', 'ops weekly', 'ops batch', 'ops compare')) and not merged.get('from'):
        raise ValueError('analytics 和经营汇总必须提供 from/to')
    if merged.get('rules') is not None:
        # Rules remain descriptive: never interpreted as executable strategy.
        try:
            path = Path(impl._one(merged, 'rules'))
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
                raise ValueError('rules 必须为至多1MB的普通JSON文件')
            rules = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, TypeError, json.JSONDecodeError) as e:
            raise ValueError(f'rules 读取失败: {type(e).__name__}') from None
        if not isinstance(rules, dict):
            raise ValueError('rules 必须为JSON对象')
    else:
        rules = None
    from .archive_route import adapt, KEYS
    archive = adapt(command, merged, data)
    if archive is not None:
        # The adapter reads the external file exactly once. Neither _load nor
        # the domain implementation may reopen the original archive.
        local = deepcopy(archive)
        for key in ('snapshot', 'fixture', *KEYS):
            merged.pop(key, None)
    else:
        local = deepcopy(impl._load(merged, data))
        merged.pop('snapshot', None)
    # Shared fixture convention: history can be an array at data.history.
    if 'history' in local and 'history' not in local.get('growth', {}):
        if not isinstance(local['history'], list):
            raise ValueError('data.history 必须是列表')
        local.setdefault('growth', {})['history'] = {
            'complete': False, 'records': local['history'],
            'provenance': 'data.history; coverage not declared',
        }
    # Reject identifier disagreement before reading business facts.
    product = None
    if any(merged.get(k) is not None for k in ('sku', 'offer_id', 'product_id')):
        product, error = impl._product(local, merged)
        if error:
            base = impl._result(command, merged, window, as_of, [])
            base['requests_sent'] = 0
            return impl._blocked(base, error)
        if command.startswith('analytics ') and product.get('shop_id') != impl._ident(merged, 'shop_id'):
            base = impl._result(command, merged, window, as_of, [])
            base['requests_sent'] = 0
            return impl._blocked(base, 'product_shop_ownership_unverified')
    # A single-SKU intent cannot silently become a campaign-wide change.
    if command in ('ads budget', 'ads activate', 'ads deactivate') and product is not None:
        base = impl._result(command, merged, window, as_of, [])
        base['requests_sent'] = 0
        return impl._blocked(base, 'single_sku_intent_must_not_expand_to_campaign')
    call_row = dict(merged)
    if command == 'analytics funnel':
        # Access belongs to the account/shop, not to an individual SKU. Always
        # retain the independently supplied shop total, even in a SKU request.
        for key in ('sku', 'offer_id', 'product_id'):
            call_row.pop(key, None)
        if merged.get('confirm_report_access') is True:
            access = impl._read(local, 'report_access', call_row, window, as_of)
            if any(r.get('account_verified') is not True for r in access['records']):
                base = impl._result(command, merged, window, as_of, [access])
                base['requests_sent'] = 0
                return impl._blocked(base, 'account_not_verified; requests=0')
    result = impl.handle(command, {}, call_row, local)
    if command == 'analytics funnel' and product is not None and 'sku_metrics' in result:
        result['sku_metrics'] = [r for r in result['sku_metrics'] if str(r.get('sku', '')) == str(product['sku'])]
    if rules is not None:
        result['rules'] = rules
        result['rules_policy'] = '仅展示人工规则；无自动操作或隐式阈值决策'
    # Keep all missing reasons synchronized even after comparison sources were added.
    reasons = set(result.get('missing_reasons', []))
    for source in result.get('sources', []):
        reasons.update(source.get('missing_reasons', []))
        if source['source'] == 'history' and result.get('window'):
            period = result['window']
            dates = sorted({r['date'] for r in source['records'] if r.get('date')})
            expected = (impl._day(period['to']) - impl._day(period['from'])).days + 1
            source['coverage'] = {'visible_days': len(dates), 'expected_days': expected, 'dates': dates}
            if len(dates) != expected:
                source['complete'] = False
                source['missing_reasons'] = sorted(set(source['missing_reasons'] + ['missing_days']))
                reasons.add('missing_days')
        if command in ('ads stats', 'ads expense', 'ads attribution') and not source['records']:
            reasons.add('no_matching_report_rows; not_zero_orders')
        if command.startswith('analytics ') and source['source'] != 'report_access' and not source['records']:
            reasons.add('snapshot_unavailable; requests=0')
    if archive is not None:
        # A source/query/target/store mismatch is not evidence of a successful
        # empty platform query. Keep domain filtering and report the gap.
        for source in result.get('sources', []):
            if not source.get('records'):
                reason = 'archive_no_matching_records'
                source['complete'] = False
                source['missing_reasons'] = sorted(set(source.get('missing_reasons', []) + [reason]))
                reasons.add(reason)
    result['missing_reasons'] = sorted(reasons)
    if result['status'] == 'ok' and reasons:
        result['status'] = 'partial'
    if result['status'] == 'preview':
        # The display after-state can retain untouched values. The business
        # request carries ONLY fields changed by this action, never an accidental
        # full-record replacement containing observation metadata.
        fields = {'ads budget': ('budget', 'period', 'currency'),
                  'ads activate': ('state',), 'ads deactivate': ('state',),
                  'ads bid': ('bid', 'unit'), 'ads add': ('sku', 'bid', 'unit')}.get(command)
        if fields is not None:
            result['request']['target'] = {k: result['after'][k] for k in fields}
    result['requests_sent'] = 0
    return result
