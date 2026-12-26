"""离线 growth 旧脚本业务探针；不代表平台或生产写入验收。

从项目根运行 python3.12 -B -m probe_growth。仅创建临时合成文件，逐条
通过 core.cli.main 调用 growth.COMMANDS；新增未知命令仍调用但明确报缺口。
不读取用户文件，不使用 live、apply、凭据或网络。输出每行一个 JSON。
"""
from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile


STAMP = '2026-12-21T09:00:00Z'
DAY = ['--from', '2026-12-20', '--to', '2026-12-20', '--tz', 'UTC']
BASELINE = ['--baseline-from', '2026-12-19', '--baseline-to', '2026-12-19']


def _env(records, **extra):
    return dict(complete=True, observed_at=STAMP, pages=1, records=records, **extra)


def _fixture():
    identity = {'store': 'demo', 'campaign_id': 'c01'}
    def rec(**kw):
        return {**identity, **kw}
    interval = {'window_start': '2026-12-20T00:00:00Z', 'window_end': '2026-12-21T00:00:00Z'}
    word = dict(store='demo', shop_id='shop-demo', sku='001', word='игрушка',
                display_value='< 10', market_buyers='20', sku_buyers='0', denominator='searchers', **interval)
    g = {
        'capabilities': {'demo': {'create_inactive_only': True, 'revision': 'synthetic-cap-v1'}},
        'campaigns': _env([rec(title='合成计划', strategy='manual', state='inactive', budget='100.00', period='daily', currency='RUB', member_count=1, control_granularity='sku', revision='campaign-v1')]),
        'campaign_members': _env([rec(sku='001', sellable_stock='8', bid='3.00', unit='RUB/click')]),
        'ads_limits': _env([rec(sku=s, unit='RUB/click', min_bid='2.00') for s in ('001', '002')]),
        'ads_stats': _env([rec(date=d, level='campaign', orders='2', modelOrders='1', sales='80.00', currency='RUB', denominator='campaign attributed events') for d in ('2026-12-19', '2026-12-20')]),
        'ads_expense': _env([rec(date='2026-12-20', level='campaign', expense='12.50', currency='RUB')]),
        'ads_attribution': _env([rec(date='2026-12-20', level='campaign', orders='2', modelOrders='1', sales='80.00', currency='RUB')]),
        'stock': _env([rec(date='2026-12-20', sellable_stock='8')]),
        'prices': _env([rec(date='2026-12-20', price='20.00', currency='RUB')]),
        'report_access': _env([dict(store='demo', shop_id='shop-demo', allowed=True, account_verified=True, **interval)]),
        'funnel': _env([dict(store='demo', shop_id='shop-demo', scope='shop', visitors='10', denominator='distinct_shop_visitors', **interval)]),
        'keywords': _env([word], total_words=1),
        'search': _env([deepcopy(word)]),
        'history': _env([
            {'store': 'demo', 'date': '2026-12-12', 'observed_at': '2026-12-13T09:00:00Z', 'fact': 'visible-one'},
            {'store': 'demo', 'date': '2026-12-20', 'observed_at': STAMP, 'fact': 'visible-two'},
            {'store': 'demo', 'date': '2026-12-18', 'observed_at': '2026-12-22T09:00:00Z', 'fact': 'late'},
            {'store': 'demo', 'window_start': '2026-12-23T00:00:00Z', 'window_end': '2026-12-24T00:00:00Z', 'observed_at': STAMP, 'fact': 'future-window'}
        ]),
        'ops_metrics': _env([
            dict(store='demo', date=d, batch='b1', cohort=c, scope=s, orders='1', visitors='7')
            for d in ('2026-12-19', '2026-12-20') for c, s in (('new', 'sku'), ('existing', 'card'))
        ])
    }
    for verb in ('ledger', 'actions', 'playbook'):
        g[verb] = _env([dict(store='demo', entity='001', fact='synthetic-' + verb, occurred_at='2026-12-20T10:00:00Z')])
    for verb in ('product', 'search', 'rank', 'reviews', 'questions'):
        g['market_' + verb] = _env([dict(store='demo', source='synthetic-front', target_sku='001', query='toy', region='test-region', rank='3', rank_type='statistical', fact='synthetic-' + verb)])
    return {'products': [dict(store='demo', shop_id='shop-demo', sku='001', offer_id='demo-a', product_id='00010'), dict(store='demo', sku='002', offer_id='demo-b', product_id='00020')], 'growth': g}


def _case(command, data):
    """Return explicit business arguments; never infer approval from help/status."""
    domain, verb = command.split()
    if domain == 'ads':
        if verb == 'create':
            return ['--title', 'probe-new', '--strategy', 'manual', '--budget', '42.001', '--period', 'daily', '--currency', 'RUB']
        args = ['--campaign-id', 'c01']
        if verb in ('stats', 'expense', 'attribution'):
            return args + DAY + ['--level', 'campaign']
        if verb in ('compare', 'increment', 'health'):
            return args + DAY + BASELINE
        if verb in ('add', 'remove', 'bid'):
            args += ['--sku', '002' if verb == 'add' else '001']
            if verb != 'remove':
                args += ['--bid', '4.00', '--unit', 'RUB/click']
        if verb == 'budget':
            args += ['--budget', '150.00', '--period', 'daily', '--currency', 'RUB']
        if verb == 'deactivate':
            data['growth']['campaigns']['records'][0]['state'] = 'active'
        return args
    if domain == 'analytics':
        return DAY + ['--shop-id', 'shop-demo'] + (['--confirm-report-access'] if verb == 'funnel' else ['--sku', '001'])
    if domain == 'market':
        return ['--source', 'synthetic-front', '--target-sku', '001', '--query', 'toy']
    if domain == 'ops':
        if verb == 'history':
            return ['--from', '2026-12-12', '--to', '2026-12-21', '--tz', 'UTC', '--as-of', '2026-12-21T10:00:00Z']
        if verb in ('daily', 'weekly', 'batch', 'compare'):
            return DAY + ['--batch', 'b1', '--include', 'ops_metrics'] + (BASELINE if verb == 'compare' else [])
    return []


def _check(command, item, mode):
    domain, verb = command.split()
    records = item.get('records', [])
    if item.get('requests_sent') != 0:
        return False, '核验零请求', '缺少明确 requests_sent=0 证据'
    if mode in ('W', 'P'):
        if item.get('status') != 'preview' or not all(k in item for k in ('before', 'after', 'impact', 'request')):
            return False, '仅核预览与确定请求', '未获得完整业务预览'
        req, after, impact = item['request'], item['after'], item['impact']
        common = isinstance(req, dict) and req.get('action') == command and req.get('store') == 'demo' and bool(req.get('expected_revision'))
        if domain != 'ads':
            return False, '新增跨域预览', '尚无该命令专用业务断言'
        if verb == 'create':
            ok = after.get('state') == 'inactive' and after.get('members') == [] and after.get('budget') == '42.001' and impact.get('members') == []
            text = '新建仅未激活空成员计划，预算精度42.001'
        elif verb in ('add', 'remove', 'bid'):
            sku = '002' if verb == 'add' else '001'
            ok = impact.get('members') == [sku] and req.get('sku') == sku and impact.get('scope') == 'single_sku'
            ok = ok and (after is None if verb == 'remove' else after.get('bid') == '4.00' and after.get('unit') == 'RUB/click')
            text = '单款成员范围及移除/出价4.00 RUB/click请求'
        elif verb == 'budget':
            ok = after.get('budget') == '150.00' and req.get('target') == {'budget': '150.00', 'period': 'daily', 'currency': 'RUB'} and impact.get('members') == ['001']
            text = '整计划预算150.00，保留币种周期并列全成员'
        elif verb in ('activate', 'deactivate'):
            target = 'active' if verb == 'activate' else 'inactive'
            ok = after.get('state') == target and req.get('target') == {'state': target} and impact.get('members') == ['001']
            text = '整计划状态目标及完整成员范围；不执行'
        else:
            return False, '新增写动作', '缺少专用断言'
        return bool(common and ok), text, '' if common and ok else '业务预览字段与合成目标不符'
    ok, text = False, '尚无专用业务断言'
    if domain == 'ads':
        if verb in ('list', 'inspect'):
            ok = len(records) == 1 and records[0].get('campaign_id') == 'c01' and records[0].get('state') == 'inactive'
            text = '匹配计划c01及未激活状态'
        elif verb == 'products':
            ok = len(records) == 1 and records[0].get('sku') == '001' and records[0].get('sellable_stock') == '8'
            text = '成员001与可售8件'
        elif verb == 'limits':
            ok = len(records) == 2 and all(r.get('min_bid') == '2.00' and r.get('unit') == 'RUB/click' for r in records)
            text = '两款最低出价2.00及RUB/click单位'
        elif verb in ('stats', 'attribution'):
            ok = len(records) == 1 and records[0].get('orders') == '2' and records[0].get('modelOrders') == '1' and records[0].get('sales') == '80.00' and 'total_orders' not in item
            text = 'orders=2与modelOrders=1、销售80分列不相加'
        elif verb == 'expense':
            ok = len(records) == 1 and records[0].get('expense') == '12.50' and records[0].get('currency') == 'RUB'
            text = '当天费用12.50 RUB原值'
        elif verb in ('compare', 'increment', 'health'):
            c = item.get('comparison', {})
            ok = c.get('causal_claim') is False and c.get('incremental_orders', 'missing') is None and len(c.get('current', [])) == 1 and len(c.get('baseline', [])) == 1 and len(item.get('sources', [])) == 4
            if verb == 'increment':
                ok = ok and 'control_unavailable' in item.get('missing_reasons', [])
            text = '当前/基线各一日，库存价格四源，缺对照不宣称增量'
    elif domain == 'analytics':
        if verb == 'funnel':
            totals = item.get('shop_totals', [])
            ok = len(totals) == 1 and totals[0].get('visitors') == '10' and totals[0].get('denominator') == 'distinct_shop_visitors'
            text = '权限确认后独立店铺访客10及原分母'
        elif verb in ('search', 'keywords'):
            ok = len(records) == 1 and records[0].get('word') == 'игрушка' and records[0].get('display_value') == '< 10' and records[0].get('sku_buyers') == '0' and item.get('collection', {}).get('requested') is False and item.get('product', {}).get('sku') == '001'
            text = '同店同款原词、<10显示值与零买家，未采集'
    elif domain == 'market' and verb in ('product', 'search', 'rank', 'reviews', 'questions'):
        ok = len(records) == 1 and records[0].get('fact') == 'synthetic-' + verb and records[0].get('source') == 'synthetic-front' and records[0].get('rank_type') == 'unknown' and records[0].get('placement') == 'unknown'
        text = '前台来源分离，统计排名不冒充自然位'
    elif domain == 'ops':
        if verb in ('ledger', 'actions', 'playbook'):
            ok = len(records) == 1 and records[0].get('fact') == 'synthetic-' + verb
            text = '对应索引/动作/手册事实保留'
        elif verb == 'history':
            sources = item.get('sources', [])
            coverage = sources[0].get('coverage', {}) if sources else {}
            ok = {r.get('fact') for r in records} == {'visible-one', 'visible-two'} and coverage.get('visible_days') == 2 and coverage.get('expected_days') == 10 and item.get('status') == 'partial'
            text = '截止回放仅2/10日，剔除后补值与23日未来窗口'
        elif verb in ('daily', 'weekly', 'batch', 'compare'):
            groups = item.get('groups', {}).get('ops_metrics', {})
            new, cards = groups.get('new', []), groups.get('card_totals', [])
            ok = len(new) == 1 and new[0].get('orders') == '1' and len(cards) == 1 and cards[0].get('visitors') == '7'
            ok = ok and [s.get('source') for s in item.get('sources', [])] == (['ops_metrics', 'ops_metrics'] if verb == 'compare' else ['ops_metrics'])
            if verb == 'compare':
                comparisons = item.get('comparison', [])
                ok = ok and len(comparisons) == 1 and len(comparisons[0].get('baseline', [])) == 2
            text = '选定经营源，新品与整卡7访客分组；比较保留基线'
    return bool(ok), text, '' if ok else '具体业务字段未匹配或新增命令尚无断言'


def run():
    """Execute every registered growth command once via the real CLI entry."""
    from core.cli import main
    from growth import COMMANDS
    failures = 0
    for command, spec in sorted(COMMANDS.items()):
        status, verified, check, reason = 'failed', False, '真实CLI离线业务核验', ''
        try:
            with tempfile.TemporaryDirectory(prefix='probe-growth-') as tmp:
                root = Path(tmp)
                data = _fixture()
                extra = _case(command, data)
                fixture = root / 'synthetic.json'
                fixture.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
                args = command.split() + ['--store', 'demo', '--fixture', str(fixture), '--state-dir', str(root / 'state')] + extra
                out, err = StringIO(), StringIO()
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    code = main(args, stdout=out, stderr=err)
                result = json.loads(out.getvalue())
                status = result.get('status', 'failed')
                items = result.get('items', [])
                if code == 2 or result.get('error_type') == 'parameter_error' or any(i.get('error_type') == 'parameter_error' for i in items):
                    reason = '参数错误；不能作为通过证据'
                elif result.get('command') != command or len(items) != 1:
                    reason = '命令关联或逐行结果数量异常'
                elif status not in ('ok', 'partial', 'preview', 'blocked', 'pending', 'failed', 'skipped'):
                    reason = 'CLI返回未知状态'
                else:
                    # Safety may wrap the original preview; only use emitted previews,
                    # never call the handler directly or synthesize observed output.
                    candidate = items[0]
                    if spec.get('mode') in ('W', 'P') and result.get('previews'):
                        candidate = result['previews'][0]
                    verified, check, reason = _check(command, candidate, spec.get('mode'))
                    if spec.get('mode') in ('W', 'P') and status != 'preview':
                        verified, reason = False, '顶层不是有效预览；安全层结果尚待核实'
                    elif spec.get('mode') == 'R' and status not in ('ok', 'partial'):
                        verified, reason = False, '未得到可核验只读结果'
                    if code not in (0, 4):
                        verified, reason = False, '退出码与有效离线结果不符'
        except Exception as exc:
            reason = '探针或CLI异常：' + type(exc).__name__
        if not verified:
            failures += 1
        print(json.dumps(dict(command=command, status=status, verified=verified, check=check, reason=reason), ensure_ascii=False), flush=True)
    return 1 if failures else 0


__all__ = ['run']
