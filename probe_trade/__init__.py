"""Offline trade equivalence probes through the real CLI, never a transport.

Run ``python3.12 -B -m probe_trade`` from the project root. Each registered
trade command emits one JSON line. Success only means the specific synthetic
business assertions passed, not platform or whole-script equivalence. All input
files and safety state are temporary. No user files, live source, apply,
credentials, network, or external adapters are requested. Unknown new commands
are invoked but explicitly reported as uncovered. This is a probe, not a CLI
business package and intentionally exports no COMMANDS.
"""
from __future__ import annotations

from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile


def _fixture():
    p = {'store': 'demo', 'sku': '001', 'offer_id': 'probe-a', 'product_id': '01'}
    stamp = '2026-12-20T00:00:00Z'
    def r(**kw):
        return {**p, 'observed_at': stamp, **kw}
    data = {
        'products': [p],
        'prices': [r(source='seller', price='100.00', old_price='120.00', min_price='50.00', promo_price='85.00', front_price='88.00', green_price='83.00', currency='RUB', constraints_verified=True, quarantine=True, quarantine_reason='synthetic_price_guard')],
        'promotions': [{'store': 'demo', 'action_id': a, 'observed_at': stamp, 'registration_open': True, 'constraints_verified': True, 'currency': 'RUB', 'min_price': '50.00', 'max_price': '100.00', 'available_quantity': 10} for a in ('a1', 'a2')],
        'promo_candidates': [r(action_id='a1', eligible=True)],
        'promo_members': [r(action_id='a2', price='80.00', quantity=1)],
        'promo_pending': [r(action_id='a2', auto_add_date='2026-12-28')],
        'promo_auto': [r(enabled=True)],
        'discounts': [r(request_id='d1', state='pending', requested_price='90.00', min_price='60.00', currency='RUB', expires_at='9999-12-31T00:00:00Z')],
        'warehouses': [{'store': 'demo', 'warehouse_id': 'w1', 'scheme': 'fbs', 'active': True, 'observed_at': stamp}],
        'stocks': [r(warehouse_id='w1', scheme='fbs', quantity=5, sellable=4, reserved=1, in_transit=0, unsellable=0)],
        'history': [r(kind='price', price='80.00'), r(kind='stock', warehouse_id='w1', scheme='fbs', quantity=3), r(kind='price', price='999.00', observed_at='2026-12-23T00:00:00Z')],
        'supplies': [{'store': 'demo', 'supply_id': 's1', 'bundle_id': 'b1', 'status': 'accepting', 'observed_at': stamp, 'items': [{'sku': '001', 'quantity': 3}], 'acceptance': [{'sku': '001', 'expected': 3, 'received': 2, 'difference': -1}], 'label_refs': ['synthetic-label.pdf']}],
        'sales': [r(warehouse_id='w1', scheme='fbs', window_days=30, effective_days=20, units=10, source='synthetic_sales', complete=True)],
        'inbound': [r(warehouse_id='w1', scheme='fbs', batch_id='b1', quantity=5, eta_days=10)],
        'supply_capabilities': [{'store': 'demo', 'warehouse_id': 'w1', 'observed_at': stamp, 'actions': ['create', 'book'], 'slots': ['slot1']}],
    }
    data['completeness'] = {'demo': {k: True for k in data}}
    return data


def _arguments(command, files):
    specific = {
        'price set': ['--price', '90.00', '--currency', 'RUB'],
        'price history': ['--as-of', '2026-12-21T00:00:00Z'],
        'stock history': ['--as-of', '2026-12-21T00:00:00Z'],
        'promo join': ['--action-id', 'a1', '--price', '80.00', '--quantity', '2'],
        'promo update': ['--action-id', 'a2', '--price', '85.00'],
        'promo leave': ['--action-id', 'a2'],
        'promo disable-auto': ['--keep-action-ids', 'a1'],
        'promo remove-pending': ['--keep-action-ids', 'a1', '--action-id', 'a2', '--auto-add-date', '2026-12-28'],
        'promo leave-except': ['--keep-action-ids', 'a1'],
        'discount simulate': ['--request-ids', 'd1', '--rules', files['rules']],
        'discount approve': ['--request-ids', 'd1', '--price', '80.00', '--currency', 'RUB'],
        'stock set': ['--warehouse-id', 'w1', '--scheme', 'fbs', '--quantity', '0'],
        'stock coverage': ['--warehouse-id', 'w1', '--scheme', 'fbs', '--window', '30', '--inbound', 'include', '--lead-days', '10'],
        'supply show': ['--supply-id', 's1'],
        'supply items': ['--supply-id', 's1'],
        'supply acceptance': ['--supply-id', 's1'],
        'supply preview': ['--action', 'book', '--warehouse-id', 'w1', '--items', files['items'], '--slot', 'slot1'],
        'warehouse preview': ['--draft', files['draft']],
    }
    no_product = command.startswith('supply ') or command.startswith('warehouse ')
    return ([] if no_product else ['--sku', '001']) + specific.get(command, [])


def _verify(command, spec, result, data):
    """Assert actual returned business values; never manufacture observations."""
    def require(condition, message):
        if not condition:
            raise AssertionError(message)
    require(result.get('command') == command, '返回命令不符')
    items = result.get('items', [])
    require(len(items) == 1, '预期单行结果')
    require(not items[0].get('error_type'), '业务行发生错误')
    item = items[0]
    if spec['mode'] == 'W':
        require(result.get('status') == 'preview' and item.get('status') == 'preview', '写命令未得到有效预览')
        previews = result.get('previews', items)
        require(len(previews) == 1, '预览行数不符')
        item = previews[0]
        require(all(k in item for k in ('before', 'after', 'impact', 'request')), '写预览字段不全')
        require(item['request'].get('operation') == command and item['request'].get('store') == 'demo', '请求动作或店铺不符')
        require(item['before'] != item['after'] and bool(item['impact']), '影响或变更为空')
    else:
        require(result.get('status') in ('ok', 'preview'), '正向样本未完整返回')
    records = item.get('records', [])
    expected_key = {
        'price show': 'prices', 'price history': 'history', 'promo list': 'promotions',
        'promo candidates': 'promo_candidates', 'promo members': 'promo_members',
        'promo pending': 'promo_pending', 'discount list': 'discounts',
        'warehouse list': 'warehouses', 'stock show': 'stocks', 'stock history': 'history',
        'supply list': 'supplies', 'supply show': 'supplies', 'supply items': 'supplies',
        'supply acceptance': 'supplies',
    }.get(command)
    if expected_key:
        expected = deepcopy(data[expected_key])
        if command.endswith('history'):
            kind = command.split()[0]
            expected = [x for x in expected if x['kind'] == kind and x['observed_at'] <= '2026-12-21T00:00:00Z']
        require(records == expected, '记录的身份、金额、数量、范围或历史截止不符')
        if command == 'promo list':
            require(item.get('scope') == 'store' and item.get('eligibility_verified') is False, '活动目录误作商品资格')
        return '核对合成源完整记录、身份与业务值' + ('；排除截止后历史' if command.endswith('history') else '')
    if command == 'price quarantine':
        require(len(records) == 1 and records[0].get('quarantine') is True and records[0].get('reason') == 'synthetic_price_guard', '隔离状态或原因丢失')
        return '核对价格隔离状态及原始原因'
    if command == 'discount simulate':
        require(item.get('decisions') == [{'request_id': 'd1', 'would_approve': True, 'executed': False}] and item.get('missing_ids') == [], '规则模拟结果不符')
        return '核对规则通过但 executed=false，不批准请求'
    if command == 'stock coverage':
        require(item.get('coverage_days') == '8' and item.get('gap_units_at_lead') == '1', '覆盖天数或交期缺口不符')
        require(item.get('batch_gaps') == [{'batch_id': 'b1', 'eta_days': 10, 'gap_units': '1'}] and item.get('effective_days') == 20, '到货衔接或有效天数不符')
        require(item.get('sales_source') == data['sales'][0] and item.get('stock') == data['stocks'][0], '销量或库存来源不符')
        return '核对20有效天销量10、可售4得覆盖8天和缺口1件'
    if command in ('warehouse preview', 'supply preview'):
        require(item.get('execution_allowed') is False and item['request'].get('executable') is False and item.get('missing_fields') == [], 'P命令未明确禁止执行或有缺口')
        if command == 'warehouse preview':
            require(item['after'] == {'store': 'demo', 'name': 'synthetic', 'scheme': 'fbs', 'address': 'offline'}, '建仓草稿不符')
        else:
            require(item['after'] == {'action': 'book', 'warehouse_id': 'w1', 'items': [{'sku': '001', 'quantity': 2}], 'slot': 'slot1'}, '预约草稿范围不符')
        return '核对完整本地草稿、目标范围及不可执行标志'
    before, after = item.get('before'), item.get('after')
    payload = item.get('request', {}).get('payload', {})
    if command == 'price set':
        require(before == data['prices'][0] and after == {**before, 'price': '90.00'}, '价格预览非指定字段变更')
        require(payload.get('changes') == {'price': '90.00'} and payload.get('currency') == 'RUB' and payload.get('product') == data['products'][0], '价格请求范围不符')
    elif command == 'stock set':
        require(before == data['stocks'][0] and after == {**before, 'quantity': 0} and payload.get('quantity') == 0 and payload.get('warehouse_id') == 'w1' and payload.get('scheme') == 'fbs', '零库存目标或单仓范围不符')
    elif command in ('promo join', 'promo update'):
        join = command == 'promo join'
        patch = {'price': '80.00', 'quantity': 2} if join else {'price': '85.00'}
        require(before == ([] if join else data['promo_members']), '活动原成员范围不符')
        expected = {**({} if join else data['promo_members'][0]), **patch, 'store': 'demo', 'action_id': 'a1' if join else 'a2', 'sku': '001'}
        require(after == [expected] and payload.get('changes') == patch and payload.get('action_id') == expected['action_id'], '活动目标价格、数量或动作范围不符')
    elif command in ('promo leave', 'promo leave-except', 'promo remove-pending'):
        key = 'promo_pending' if command == 'promo remove-pending' else 'promo_members'
        require(before == data[key] and after == [], '退出/排队移除影响范围不符')
        require(item.get('source', {}).get('key') == key and 'enabled' not in payload, '活动保护动作混改其他来源')
        if command != 'promo leave':
            require(payload.get('targets') == data[key] and payload.get('keep_action_ids') == ['a1'], '保护名单或移除目标不符')
    elif command == 'promo disable-auto':
        require(before == data['promo_auto'][0] and after == {**before, 'enabled': False} and payload.get('enabled') is False and payload.get('keep_action_ids') == ['a1'], '禁自动加入预览不符')
        require(item.get('source', {}).get('key') == 'promo_auto', '禁自动加入误改成员')
    elif command == 'discount approve':
        require(before == data['discounts'][0] and after == {**before, 'state': 'approved', 'approved_price': '80.00'}, '折扣批准预览不符')
        require(payload.get('request_id') == 'd1' and payload.get('price') == '80.00' and payload.get('currency') == 'RUB', '批准目标或金额不符')
    else:
        raise AssertionError('新增命令尚无业务断言，不能证明替代性')
    return '核对原值、目标值、单动作请求及影响范围；仅预览'


def main():
    from core.cli import main as cli_main
    from trade import COMMANDS
    any_gap = False
    with tempfile.TemporaryDirectory(prefix='probe-trade-') as directory:
        root = Path(directory)
        files = {}
        for key, value in {
            'rules': {'min_price': '70.00', 'currency': 'RUB'},
            'items': [{'sku': '001', 'quantity': 2}],
            'draft': {'store': 'demo', 'name': 'synthetic', 'scheme': 'fbs', 'address': 'offline'},
        }.items():
            path = root / (key + '.json')
            path.write_text(json.dumps(value), encoding='utf-8')
            files[key] = str(path)
        for index, (command, spec) in enumerate(sorted(COMMANDS.items())):
            data = _fixture()
            fixture_path = root / ('fixture-' + str(index) + '.json')
            fixture_path.write_text(json.dumps(data), encoding='utf-8')
            args = command.split() + ['--store', 'demo', '--fixture', str(fixture_path), '--state-dir', str(root / ('state-' + str(index)))] + _arguments(command, files)
            stdout, stderr = StringIO(), StringIO()
            status, verified, check, reason = 'failed', False, '真实CLI合成离线业务核验', ''
            try:
                code = cli_main(args, stdout=stdout, stderr=stderr)
                result = json.loads(stdout.getvalue())
                status = result.get('status', 'failed')
                if code == 2 or result.get('parameter_errors') or result.get('error_type') == 'parameter_error' or any(x.get('error_type') == 'parameter_error' for x in result.get('items', [])):
                    raise AssertionError('参数错误，不能作为通过证据：' + stderr.getvalue().strip()[:200])
                if code != 0:
                    raise AssertionError('正向样本退出码非0；业务缺口：' + json.dumps(result.get('missing_reasons', [x.get('missing_reason', x.get('missing_reasons', x.get('error_type'))) for x in result.get('items', [])]), ensure_ascii=False)[:300])
                check = _verify(command, spec, result, data)
                verified = True
            except Exception as exc:
                reason = type(exc).__name__ + ': ' + str(exc)[:500]
            any_gap = any_gap or not verified
            print(json.dumps({'command': command, 'status': status, 'verified': verified, 'check': check, 'reason': reason}, ensure_ascii=False, separators=(',', ':')))
    return 1 if any_gap else 0
