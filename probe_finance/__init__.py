"""Offline business-equivalence probes for every command registered by finance.

Run from the project root: python3.12 -B -m probe_finance
Synthetic files are read, including bundled examples for explicitly enabled,
audited local engines. No live, apply, credential or production options are used.
JSONL is emitted per command.
A verified dependency guard is not reported as proof of profit/pricing equivalence.
"""
from __future__ import annotations

import copy
import io
import json
import os
import tempfile
from decimal import Decimal, InvalidOperation
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

STAMP = '2026-12-03T01:00:00Z'
START = '2026-12-01T00:00:00Z'
END = '2026-12-03T00:00:00Z'


def _samples():
    row = dict(row_id='r1', transaction_id='t1', store='demo', sku='001',
               posting='p1', component='commission', currency='RUB', amount='-10.25',
               occurred_at='2026-12-01T12:00:00Z', observed_at=STAMP)
    def env(rows):
        return dict(rows=rows, complete=True, observed_at=STAMP, pages_fetched=1,
                    total=len(rows), total_basis='synthetic_probe',
                    period_start=START, period_end=END)
    flow = env([row, dict(row, row_id='r2', transaction_id='t2', amount='0.10')])
    product = dict(store='demo', sku='001', offer_id='demo-a', product_id='0007',
                   title='合成商品', occurred_at=START, observed_at=STAMP)
    ads = [dict(store='demo', campaign_id='c1', level='campaign', orders='5', modelOrders='7', occurred_at=START),
           dict(store='demo', campaign_id='c1', sku='001', level='sku', orders='2', occurred_at=START)]
    data = dict(products=[product], finance={k: copy.deepcopy(flow) for k in
                ('transactions', 'accruals', 'settlement', 'cashflow', 'balance')},
                snapshots={})
    # Keep the shared products-list fixture as an incomplete-source counterexample.
    # finance.interface and inspection also accept an explicit snapshot envelope.
    data['finance']['types'] = {'commission': 'synthetic'}
    data['snapshots'] = {
        'ads': env(ads),
        'promotions': env([dict(product, action_id='a1', status='member')]),
        'prices': env([dict(product, price='100.00', promotion_price='90.00', currency='RUB')]),
        'profit': env([dict(product, existing_profit='7.00', source='synthetic_existing_output')]),
        'changes': env([dict(product, row_id='change-1', before={'title': '旧标题'},
                             after={'title': '新标题'}, expected={'title': '新标题'})]),
        'batches': env([dict(product, batch='b1', group='new', metric_level='sku', orders='2'),
                        dict(product, sku='002', batch='b1', group='old', metric_level='card', orders='4')])}
    cost = dict(store='demo', sku='001', procurement='1.20', logistics='2.30', tax='0',
                currency='CNY', source='synthetic_cost', period_start=START,
                period_end=END, observed_at=STAMP)
    files = {'fixture': data, 'basis': env([row, copy.deepcopy(row)]),
             'statement': env([dict(row, row_id='s1', amount='-9.00')]),
             'costs': {'allocation_policy': 'actual_supersedes_estimate', 'items': [cost]},
             'fx-source': dict(rub_to_cny='0.08', source='synthetic_fx', method='batch', observed_at=STAMP),
             'scenarios': [dict(id='base', price='100.00', currency='RUB', at='2026-12-02')],
             'rates': dict(category_id='1', dimensions={'length': '10', 'unit': 'mm'},
                           scheme='fbs', currency='RUB', source='synthetic_rates',
                           effective_from='2026-12-01', effective_to='2026-12-31')}
    complete_fixture = copy.deepcopy(data)
    complete_fixture['products'] = env([copy.deepcopy(product)])
    files['fixture-products'] = complete_fixture
    return files


def _engine_options(command):
    """Opt in only through the supervisor's process environment, never fixtures."""
    examples = Path(__file__).resolve().parent.parent / 'finance' / 'examples'
    if command == 'finance profit' and os.environ.get('OZON_FINANCE_PROFIT_FILE'):
        return ['--engine', 'ozon-finance-profit', '--level', 'sku', '--sku', '001',
                '--batch', 'b1', '--scheme', 'fbs', '--from', '2026-12-01',
                '--to', '2026-12-02', '--tz', 'UTC', '--as-of', '2026-12-04T00:00:00Z',
                '--fixture', str(examples / 'profit-native-fixture.json'),
                '--costs', str(examples / 'profit-native-costs.json'),
                '--fx-source', str(examples / 'profit-native-fx.json')]
    if command == 'price simulate' and os.environ.get('OZON_PROBE_PRICE_ENGINE') == 'ozon-agent':
        return ['--engine', 'ozon-agent', '--sku', '001', '--form', str(examples / 'quote.json')]
    return None


def _options(command, paths):
    if command.startswith('finance ') and command.split()[1] in {
            'transactions', 'accruals', 'settlement', 'cashflow', 'balance', 'export'}:
        return []
    if command == 'finance reconcile':
        return ['--basis', paths['basis'], '--statement', paths['statement']]
    if command == 'finance profit':
        return ['--level', 'sku', '--sku', '001', '--costs', paths['costs'], '--fx-source', paths['fx-source']]
    if command == 'price simulate':
        return ['--currency', 'RUB', '--scheme', 'fbs', '--costs', paths['costs'],
                '--rates', paths['rates'], '--scenarios', paths['scenarios']]
    return {
        'inspect sku': ['--sku', '001', '--offer-id', 'demo-a', '--product-id', '0007',
                        '--include', 'products'],
        'inspect ads': ['--campaign-id', 'c1', '--sku', '001', '--include', 'ads'],
        'inspect promotion': ['--action-id', 'a1', '--sku', '001', '--include', 'promotions,prices,profit'],
        'inspect change': ['--as-of', STAMP, '--include', 'changes'],
        'inspect batch': ['--batch', 'b1', '--include', 'batches'],
    }.get(command, [])


def _walk(value):
    """Find business values in flat or nested adapter outputs without rewriting them."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield str(key).lower(), child
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _numeric(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return False
    try:
        return Decimal(str(value)).is_finite()
    except InvalidOperation:
        return False


def _check_engine(command, item):
    if item.get('status') != 'ok' or item.get('result') is None:
        return False, '显式受审本地引擎尚未产出完整业务结果', '；'.join(
            str(v) for v in item.get('missing_reasons', [])) or 'engine_result_unavailable'
    values = list(_walk(item['result']))
    if command == 'finance profit':
        if not item.get('analyzed') or not any('profit' in k and _numeric(v) for k, v in values):
            raise AssertionError('既有利润引擎未返回可核数值利润或analyzed')
        if item.get('net_profit_confirmed') is not False:
            raise AssertionError('合成测算被误称已确认净利')
        return True, '受审引擎返回analyzed及有限数值利润；非独立公式对照或平台实测', ''
    # estimate is the adapter's maturity value, not a native result key.
    if item.get('maturity') != 'estimate':
        raise AssertionError('定价结果未标maturity=estimate')
    candidates = [item['result']] + [v for _, v in values if isinstance(v, dict)]
    quotes = [v for v in candidates if isinstance(v, dict) and
              'profit' in v and isinstance(v.get('scenarios'), list) and
              len(v['scenarios']) == 5]
    if len(quotes) != 1:
        raise AssertionError('既有定价引擎结果缺唯一数值估算或5个scenarios')
    quote = quotes[0]
    if not _numeric(quote['profit']) or Decimal(str(quote['profit'])) != Decimal('381.0'):
        raise AssertionError('固定合成定价样例profit不等于381.0')
    scenarios = quote['scenarios']
    if not all(isinstance(s, dict) and all(_numeric(s.get(k)) for k in
               ('price', 'profit', 'margin')) for s in scenarios):
        raise AssertionError('定价场景缺数值price、profit或margin')
    if any(Decimal(str(scenarios[0][k])) != Decimal(expected) for k, expected in
           (('price', '800.0'), ('profit', '226.8'), ('margin', '28.35'))):
        raise AssertionError('固定合成样例首情景price/profit/margin不符')
    return True, '受审定价引擎返回数值估算及5个场景；非实账或广告增量', ''


def _check(command, item, engine=False, sku_complete=True):
    def need(condition, message):
        if not condition:
            raise AssertionError(message)
    if command.startswith('finance ') and command.split()[1] in {
            'transactions', 'accruals', 'settlement', 'cashflow', 'balance', 'export'}:
        verb = command.split()[1]
        need(item['status'] == 'ok', '完整合成账本未成功')
        need([r['amount'] for r in item['rows']] == ['-10.25', '0.10'], '原行正负号或精度变化')
        need([r['transaction_id'] for r in item['rows']] == ['t1', 't2'], '原行引用丢失')
        measure = {'transactions': 'transaction_flow', 'export': 'transaction_flow',
                   'accruals': 'accrual_flow', 'settlement': 'settlement_net',
                   'cashflow': 'cash_flow', 'balance': 'closing_balance'}[verb]
        need(item['measure'] == measure, '流量/净额/余额口径混淆')
        need(item['pagination']['returned'] == 2 and item['pagination']['pages_fetched'] == 1, '分页计数不符')
        if verb == 'balance':
            need(item['known_row_totals'] is None and item['balance_rows_not_summed'] is True, '余额被加总')
        else:
            need(item['known_row_totals'] == {'RUB': '-10.15'}, '十进制合计错误')
        if verb == 'export':
            need(item['export_rows'] == item['rows'] and bool(item['traceability']), '导出不可追溯')
        return True, '核原行符号、精度、分页及' + measure, ''
    if command == 'finance reconcile':
        matches = item['matches']
        need(item['status'] == 'partial' and len(matches) == 1, '差额未标部分或重复未合并')
        m = matches[0]
        need(m['difference'] == '1.25' and m['basis_amount'] == '-10.25' and m['statement_amount'] == '-9.00', '对账差额错误')
        need(m['basis_rows'] == ['r1'] and m['status'] == 'difference', '重复扣费或差额分类错误')
        need(item['return_quantity_inferred'] is False, '扣费推算退件数量')
        return True, '核重复原行只计一次、账单减基准差额1.25且不推算退件数', ''
    if command in {'finance profit', 'price simulate'}:
        if engine:
            return _check_engine(command, item)
        need(item.get('result') is None and item['status'] == 'partial', '无既有引擎仍产生测算结果')
        reason = 'external_profit_engine_unavailable' if command == 'finance profit' else 'external_pricing_engine_unavailable'
        need(reason in item['missing_reasons'], '缺失引擎未明确说明')
        if command == 'finance profit':
            need(item['net_profit_confirmed'] is False and len(item['accruals']['rows']) == 2, '利润缺口未保留可核账本')
        else:
            need(item['kind'] == 'forecast_not_actual_or_ad_increment' and item['scenarios'][0]['price'] == '100.00', '预测与实账混淆')
        return False, '已核缺引擎不编造结果并保留业务输入', '既有本地引擎未接入，不能证明旧脚本测算等价'
    if command.startswith('inspect '):
        expected_status = 'partial' if command == 'inspect sku' and not sku_complete else 'ok'
        need(item['status'] == expected_status, '组合来源状态不符合已知覆盖')
        need(item['writes_performed'] == 0 and item['collection_performed'] is False, '组合查询有采集或写入')
        selected = {'sku': ['products'], 'ads': ['ads'], 'promotion': ['promotions', 'prices', 'profit'],
                    'change': ['changes'], 'batch': ['batches']}[command.split()[1]]
        need(item['selected_sources'] == selected and set(item['sources']) == set(selected), '请求未选来源或遗漏来源')
        need(all('freshness' in s for s in item['sources'].values()), '未列来源新鲜度')
        kind = command.split()[1]
        if kind == 'sku':
            v = item['product_view']
            need(v['identifiers']['sku'] == '001' and v['facts_by_source']['products'][0]['title'] == '合成商品' and v['missing_values_imputed'] is False, 'SKU事实或前导零丢失')
            if sku_complete:
                identity = {'sku': '001', 'offer_id': 'demo-a', 'product_id': '0007'}
                need(v['identifiers'] == identity, 'SKU多标识身份或前导零丢失')
                facts = v['facts_by_source']
                need(set(facts) == {'products'} and len(facts['products']) == 1,
                     'SKU视图混入未选来源或多余商品')
                fact = facts['products'][0]
                need(fact.get('store') == 'demo' and all(fact.get(k) == value for k, value in identity.items()),
                     'SKU来源商品身份不符')
                need(not any(k in fact for k in ('price', 'stock', 'orders', 'profit')),
                     '缺失指标被填入商品事实')
        elif kind == 'ads':
            v = item['advertising_view']
            need(v['campaign_metrics'][0]['orders'] == '5' and v['sku_metrics'][0]['orders'] == '2' and v['campaign_metrics'][0]['modelOrders'] == '7' and v['attribution_is_increment'] is False, '广告计划、SKU或modelOrders混加')
        elif kind == 'promotion':
            v = item['promotion_view']
            need(v['membership'][0]['status'] == 'member' and v['price_observations'][0]['promotion_price'] == '90.00' and v['existing_profit_output'][0]['existing_profit'] == '7.00' and v['profit_recalculated'] is False, '活动价格利润未分列')
        elif kind == 'change':
            v = item['change_view']['comparisons'][0]
            need(v['readback'] == 'matches_expected' and v['business_effect'] == 'not_inferred_from_readback' and v['changed_fields'][0]['before'] == '旧标题' and v['changed_fields'][0]['after'] == '新标题', '回读差异或效果解释错误')
        else:
            v = item['batch_view']
            need(v['groups']['new'][0]['row']['orders'] == '2' and v['groups']['old'][0]['row']['orders'] == '4' and v['card_and_product_metrics_summed'] is False and v['missing_days_extrapolated'] is False, '批次分组混加或外推')
        if kind == 'sku':
            src = item['sources']['products']
            if not sku_complete:
                need(src['status'] == 'partial' and
                     'source_completeness_unknown' in src['missing_reasons'],
                     'products列表缺完整性声明却未保留缺口')
                return False, 'SKU事实、前导零及零写入已核；products列表未声明完整性', 'source_completeness_unknown；不能宣称组合来源完整成功'
            need(src['status'] == 'ok' and src['completeness'] == 'complete' and
                 src['missing_reasons'] == [] and src['source']['key'] == 'products',
                 '完整products快照未保留来源或完整性')
            need(src['rows'] == item['product_view']['facts_by_source']['products'] and
                 src['pagination']['returned'] == 1 and src['observed_at'] == STAMP,
                 'SKU来源行、分页或观测时刻不符')
        return True, '核' + kind + '专属业务视图、选源隔离及零采集写入', ''
    return False, '已调用但尚无具体业务断言', '新增注册命令缺少业务等价探针'


def main():
    # Capture incidental output as well as CLI streams; stdout stays strict JSONL.
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        from finance import COMMANDS
        from core.cli import main as cli_main
    failed = False
    with tempfile.TemporaryDirectory(prefix='probe-finance-') as temp:
        root = Path(temp)
        paths = {}
        for name, value in _samples().items():
            p = root / (name + '.json')
            p.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            paths[name] = str(p)
        for index, command in enumerate(sorted(COMMANDS)):
            record = dict(command=command, status='failed', check='', reason='', verified=False)
            try:
                out, err = io.StringIO(), io.StringIO()
                engine_options = _engine_options(command)
                args = command.split() + ['--store', 'demo',
                        '--state-dir', str(root / ('state-' + str(index)))]
                if engine_options is None:
                    fixture_key = 'fixture-products' if command == 'inspect sku' else 'fixture'
                    args += ['--fixture', paths[fixture_key]] + _options(command, paths)
                else:
                    args += engine_options
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = cli_main(args, stdout=out, stderr=err)
                result = json.loads(out.getvalue())
                record['status'] = result['status']
                items = result.get('items', [])
                if code == 2 or result.get('error_type') == 'parameter_error' or any(x.get('error_type') == 'parameter_error' for x in items):
                    record.update(check='真实CLI参数校验未通过', reason='parameter_error；未证明业务等价')
                elif len(items) != 1:
                    record.update(check='核CLI逐行结果数量', reason='预期一个合成输入结果')
                else:
                    verified, check, reason = _check(command, items[0], engine=engine_options is not None)
                    expected_code = {'ok': 0, 'preview': 0, 'partial': 4}.get(result['status'])
                    if code != expected_code:
                        raise AssertionError('业务状态与退出码不一致')
                    record.update(verified=verified, check=check, reason=reason)
            except Exception as exc:
                record.update(verified=False, check='真实CLI调用或业务字段断言未通过',
                              reason=type(exc).__name__ + ': ' + str(exc)[:240])
            failed = failed or not record['verified']
            print(json.dumps(record, ensure_ascii=False, separators=(',', ':')))
    return 1 if failed else 0
