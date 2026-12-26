"""Offline, synthetic CLI equivalence probes for every orders registration.

Run ``python3.12 -B -m probe_orders`` from the project root. Output is JSONL,
not platform evidence. No live/source adapter or execution flags are used.
Only temporary files created here are supplied to the CLI. Unknown future
registrations are invoked but explicitly reported as unverified gaps.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import tempfile
from pathlib import Path

OBS = '2026-12-26T00:00:00Z'
ASOF = '2026-12-27T00:00:00Z'
PRIVATE = 'PROBE_PRIVATE_BUYER_SENTINEL'


def _snapshot(records):
    return {'records': records, 'complete': True, 'observed_at': OBS,
            'source': 'synthetic-probe-not-platform'}


def _fixture():
    return {
        'orders': _snapshot([{
            'store': 'demo', 'scheme': 'fbs', 'posting': 'P1', 'cohort': 'C1',
            'eligible': True, 'created_at': '2026-12-01T00:00:00Z',
            'delivered_at': '2026-12-05T00:00:00Z',
            'promised_at': '2026-12-06T00:00:00Z', 'status': 'delivered',
            'buyer': {'name': PRIVATE}, 'items': [
                {'line_id': 'L1', 'sku': '001', 'offer_id': 'A', 'product_id': '01', 'quantity': 2},
                {'line_id': 'L2', 'sku': '002', 'offer_id': 'B', 'product_id': '02', 'quantity': 1}]}]),
        'returns': _snapshot([{
            'store': 'demo', 'posting': 'P1', 'return_id': 'R1', 'line_id': 'L1',
            'sku': '001', 'category': 'post_delivery_return',
            'received_at': '2026-12-10T00:00:00Z', 'received_quantity': 1,
            'resalable_quantity': 0, 'refund': {'amount': '10.00', 'currency': 'RUB'},
            'logistics': 'received', 'reversal': {'status': 'not_required'}}]),
        'cases': _snapshot([{
            'store': 'demo', 'case_id': 'C1', 'kind': 'review', 'posting': 'P1',
            'sku': '001', 'line_id': 'L1', 'event_id': 'EV1', 'cause': 'quality',
            'deadline': '2026-12-28T12:00:00Z', 'tz': 'Europe/Moscow',
            'owner': 'operator-a', 'receipt': None, 'buyer_text': PRIVATE}]),
        'certificates': _snapshot([{
            'store': 'demo', 'certificate_id': 'CERT1', 'hs_codes': ['9503'],
            'materials': ['plastic'], 'valid_from': '2026-01-01', 'valid_to': '2027-01-01',
            'bound': True, 'platform_status': 'pending'}]),
        'purchases': _snapshot([{
            'store': 'demo', 'source': 'ledger', 'batch': 'B1', 'owner_sku_code': '001',
            'specification': 'blue', 'quantity': '2', 'unit_price': '10.20',
            'freight': '1.00', 'currency': 'CNY',
            'actual': {'quantity': '1', 'unit_price': '10.30', 'freight': '1.20', 'currency': 'CNY'}}]),
        'erp_adapter': {'enabled': True, 'read_allowed': True, 'store': 'demo', 'merchant_id': 'M1'},
        'erp_products': _snapshot([{
            'store': 'demo', 'merchant_id': 'M1', 'owner_sku_code': '001', 'erp_id': 'E1',
            'specification': 'blue', 'approval_status': 'draft', 'enabled': False, 'title': 'synthetic'}]),
        'erp_uploads': _snapshot([]), 'erp_inbounds': _snapshot([])}


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _payload(result):
    _require(isinstance(result.get('items'), list) and len(result['items']) == 1,
             '入口未返回单行结果')
    item = result['items'][0]
    _require(item.get('error_type') != 'parameter_error' and not result.get('parameter_errors'),
             '参数错误不能作为验证通过')
    return item


def _preview(p):
    _require(p.get('status') == 'preview', '未得到业务预览')
    _require(all(k in p for k in ('before', 'after', 'impact', 'request')), '预览字段不完整')
    _require(isinstance(p['request'], dict) and bool(p['request']), '缺确定性请求')


def _prepare(command, data, files):
    domain, verb = command.split()
    if domain == 'order':
        if verb == 'preview':
            return {'posting': 'P1', 'action': 'cancel'}
        if verb == 'unfulfilled':
            data['orders']['records'][0]['status'] = 'awaiting_packaging'
        args = {'scheme': 'fbs'}
        if verb == 'show':
            args.update(posting='P1', sku='001', offer_id='A')
        if verb == 'export':
            args.update(date_field='created_at', **{'from': '2026-12-01', 'to': '2026-12-01', 'tz': 'UTC'})
        return args
    if domain == 'return':
        if verb == 'rates':
            return {'cohort': 'C1', 'settle_days': '14', 'as_of': ASOF}
        data['returns']['records'] *= 2
        return {'posting': 'P1'}
    if domain == 'case':
        if verb in {'draft', 'preview'}:
            return {'case_id': 'C1', 'action': 'reply', 'evidence': files['evidence']}
        return {'kind': 'review', 'case_id': 'C1'}
    if domain == 'certificate':
        args = {'hs_code': '9503', 'material': 'plastic'}
        if verb == 'preview':
            data['certificates']['records'][0]['bound'] = False
            args.update(action='bind', evidence=files['evidence'])
        return args
    if domain == 'purchase':
        return {'source': 'ledger', 'batch': 'B1'}
    if domain == 'erp':
        if verb in {'lookup', 'reconcile'}:
            return {'owner_sku_code': '001'}
        if verb == 'upload':
            return {'file': files['asset']}
        if verb == 'create':
            return {'draft': files['draft']}
        if verb == 'inbound-draft':
            data['erp_products']['records'][0].update(approval_status='approved', enabled=True)
            return {'inbound_plan': files['inbound']}
        if verb == 'reject':
            data['erp_products']['records'][0]['approval_status'] = 'pending'
            return {'erp_id': 'E1', 'reason': 'synthetic correction'}
        if verb == 'resubmit':
            data['erp_products']['records'][0]['approval_status'] = 'rejected'
        if verb == 'edit':
            return {'erp_id': 'E1', 'specification': 'red'}
        return {'erp_id': 'E1'}
    return {}


def _check(command, p, files):
    domain, verb = command.split()
    _require(PRIVATE not in json.dumps(p), '买家信息未脱敏')
    if domain == 'order' and verb != 'preview':
        _require(p['status'] == 'ok', '订单读取非完整成功')
        r, = p['records']
        _require(r['posting'] == 'P1' and r['scheme'] == 'fbs', '发运单/渠道不符')
        _require([(x['sku'], x['quantity']) for x in r['items']] == [('001', 2), ('002', 1)], '商品行或件数丢失')
        _require(r['promised_at'] == '2026-12-06T00:00:00Z', '承诺时限丢失')
        _require(p['pagination']['next_cursor'] is None, '完整快照游标异常')
        if verb == 'show':
            _require(r['matched_line_ids'] == ['L1'], '标识未关联商品行')
        if verb == 'unfulfilled':
            _require(r['status'] == 'awaiting_packaging', '未履约筛选错误')
        if verb == 'export':
            _require(p['window']['end_exclusive'] == '2026-12-02T00:00:00+00:00', '导出业务日边界错误')
        return '核发运单、商品行2/1件、承诺时限、脱敏及游标'
    if command in {'return list', 'return reconcile'}:
        r, = p['records']
        _require(p['status'] == 'ok' and r['return_id'] == 'R1' and r['received_quantity'] == 1,
                 '退件未按行去重或实收错误')
        _require(r['category'] == 'post_delivery_return', '退货分类错误')
        if verb == 'reconcile':
            z = r['reconciliation']
            _require(set(z) == {'refund', 'logistics', 'received_quantity', 'resalable_quantity', 'reversal'}, '核销组成缺失')
            _require(all(x['known'] for x in z.values()) and z['refund']['value']['amount'] == '10.00', '退款核销错误')
        return '核重复退件去重、妥投后退货分类及实际退回1件；核销分项'
    if command == 'return rates':
        g = {x['sku']: x for x in p['groups']}
        _require(p['status'] == 'ok' and set(g) == {'001', '002'}, '同批多款覆盖错误')
        _require(g['001']['rates']['posting_return_rate'] == '1' and g['001']['rates']['unit_return_rate'] == '0.5', '签收2退1口径错误')
        _require(g['002']['rates']['posting_return_rate'] == '0' and g['002']['rates']['unit_return_rate'] == '0', '跨款共单被连带')
        _require(g['001']['counts']['delivered_quantity'] == 2 and g['001']['counts']['actually_returned_quantity'] == 1, '原分母丢失')
        return '核签收2退1：单退100%、件退50%，共单另一款0%，保留分母'
    if domain == 'case' and verb in {'list', 'show', 'deadlines'}:
        r, = p['records']
        _require(p['status'] == 'ok' and r['case_id'] == 'C1' and r['event_id'] == 'EV1', '客服事件关联错误')
        _require(r['deadline'] == '2026-12-28T12:00:00Z' and r['tz'] == 'Europe/Moscow' and r['owner'] == 'operator-a', '期限/时区/负责人丢失')
        return '核客服事件、期限、时区、负责人及买家文本脱敏'
    if domain in {'case', 'order'}:
        _preview(p)
        _require(p['impact']['execution_allowed'] is False and p['impact']['external_effects'] == [], '本地任务存在外部副作用')
        if domain == 'case':
            _require('已登记' in p['after']['reply_draft'] and p['request']['case_id'] == 'C1', '证据未形成回复草稿')
        else:
            _require(p['after']['local_task'] == 'cancel' and p['impact']['inventory_adjustment'] is False, '取消预览隐含库存动作')
        return '核本地脱敏草稿/取消待办，执行禁用且无外部或库存副作用'
    if domain == 'certificate':
        if verb == 'preview':
            _preview(p)
            _require(p['after']['action'] == 'bind' and p['after']['hs_code'] == '9503' and p['impact']['execution_allowed'] is False, '证书绑定预览范围错误')
        else:
            c, = p['checks']
            _require(c['scope_matches'] is True and c['valid'] is True and c['bound'] is True and c['platform_status'] == 'pending', '证书范围/有效期/待审状态错误')
        return '核证书范围、有效期与绑定待审；绑定仅本地预览'
    if domain == 'purchase':
        r, = p['records']
        _require(p['status'] == 'ok' and r['plan']['owner_sku_code'] == '001' and r['actual']['quantity'] == '1' and p['writes_performed'] == 0, '采购原行或只读保证缺失')
        if verb != 'snapshot':
            _require(r['differences'] == {'quantity': '-1', 'unit_price': '0.10', 'freight': '0.20'}, '采购十进制差额错误')
        return '核采购原行、实购1件、数量/单价/运费差额及零写入'
    if domain == 'erp' and verb in {'lookup', 'reconcile'}:
        r, = p['records']
        _require(p['status'] == 'ok' and r['erp_id'] == 'E1' and r['specification'] == 'blue' and r['approval_status'] == 'draft' and r['enabled'] is False, 'ERP商户商品状态丢失')
        _require(p['inbound_drafts'] == [] and p['differences'] == [], '空入库快照不符')
        return '核ERP商品规格、草稿审批、未启用与入库明细覆盖'
    if domain == 'erp':
        _preview(p)
        q, a, impact = p['request'], p['after'], p['impact']
        _require(q['action'] == verb and q['store'] == 'demo' and q['merchant_id'] == 'M1', 'ERP请求动作/商户范围错误')
        _require(impact['side_effects'] == [verb] and impact['implicit_actions'] == [], 'ERP预览串联隐式动作')
        if verb == 'upload':
            _require(a['sha256'] == hashlib.sha256(b'synthetic-probe-only').hexdigest() and a['size_bytes'] == 20, '上传摘要/字节数错误')
        elif verb == 'create':
            _require(a['owner_sku_code'] == '002' and a['approval_status'] == 'draft' and a['enabled'] is False, '建档不止于未启用草稿')
        elif verb in {'submit', 'resubmit', 'reject'}:
            _require(a['approval_status'] == ('rejected' if verb == 'reject' else 'pending') and q['payload']['erp_id'] == 'E1', '审批迁移错误')
        elif verb == 'edit':
            _require(a['specification'] == 'red' and p['before']['specification'] == 'blue', '规格差异错误')
        elif verb == 'inbound-draft':
            _require(a['status'] == 'draft' and a['inbound_key'] == 'I1' and a['batch'] == 'B1' and a['remark'] == 'batch B1', '入库草稿批次/备注错误')
            _require(a['items'] == [{'erp_id': 'E1', 'owner_sku_code': '001', 'specification': 'blue', 'quantity': 2}], '入库明细不符')
        else:
            raise AssertionError('新增ERP动作缺少专用字段断言')
        return '核ERP单动作请求、商户、前后差异及无隐式动作；仅预览'
    raise AssertionError('新增命令尚无具体业务断言')


def main():
    import sys
    from core.cli import main as cli_main
    from orders import COMMANDS

    failures = 0
    with tempfile.TemporaryDirectory(prefix='probe-orders-') as name:
        root = Path(name)
        def put(filename, value):
            path = root / filename
            path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            return str(path)
        files = {
            'evidence': put('evidence.json', {'source': 'synthetic-manual-facts', 'response_points': ['已登记商品质量问题，待人工核查实物证据。']}),
            'draft': put('draft.json', {'owner_sku_code': '002', 'specification': 'red', 'title': 'synthetic', 'uploaded_references': []}),
            'inbound': put('inbound.json', {'inbound_key': 'I1', 'batch': 'B1', 'remark': 'batch B1', 'items': [{'erp_id': 'E1', 'owner_sku_code': '001', 'specification': 'blue', 'quantity': '2'}]}),
        }
        asset = root / 'asset.txt'
        asset.write_bytes(b'synthetic-probe-only')
        files['asset'] = str(asset)

        for index, command in enumerate(sorted(COMMANDS)):
            status, verified, check, reason = 'failed', False, '', ''
            try:
                data = _fixture()
                options = _prepare(command, data, files)
                fixture_path = put(f'fixture-{index}.json', data)
                args = command.split() + ['--store', 'demo', '--fixture', fixture_path,
                                         '--state-dir', str(root / f'state-{index}')]
                for key, value in options.items():
                    args.extend(['--' + key.replace('_', '-'), str(value)])
                _require(not any(x in args for x in ('--live', '--apply', '--confirm-stdin', '--simulate')), '探针禁止执行参数')
                stdout, stderr = io.StringIO(), io.StringIO()
                code = cli_main(args, stdout=stdout, stderr=stderr)
                result = json.loads(stdout.getvalue())
                status = result.get('status', 'failed')
                _require(code != 2 and result.get('error_type') != 'parameter_error', 'CLI参数错误：' + stderr.getvalue().strip())
                p = _payload(result)
                _require(code == 0 and status in {'ok', 'preview', 'skipped'}, '未获完整业务结果：' + json.dumps(result.get('missing_reasons', p.get('missing_reasons', [])), ensure_ascii=False))
                if COMMANDS[command]['mode'] == 'W' and 'request' not in p:
                    previews = result.get('previews', [])
                    _require(status == 'preview' and p.get('status') == 'preview'
                             and len(previews) == 1, '安全层未保留可核业务预览')
                    p = previews[0]
                check = _check(command, p, files)
                # Independently exercise merchant isolation using the same CLI,
                # without ever requesting execution or loading real adapters.
                if command.startswith('erp '):
                    bad = copy.deepcopy(data)
                    bad['erp_adapter']['store'] = 'other'
                    put(f'fixture-{index}.json', bad)
                    out2, err2 = io.StringIO(), io.StringIO()
                    code2 = cli_main(args, stdout=out2, stderr=err2)
                    negative = json.loads(out2.getvalue())
                    n = _payload(negative)
                    _require(code2 == 3 and n['status'] == 'blocked' and 'merchant_ownership_unknown' in n.get('missing_reasons', []), '跨商户反例未明确阻断')
                    check += '；另核跨商户明确阻断'
                verified = True
            except Exception as exc:
                reason = f'{type(exc).__name__}: {exc}'
                if not check:
                    check = '未能证明具体业务等价'
                failures += 1
            sys.stdout.write(json.dumps({'command': command, 'status': status,
                                         'verified': verified, 'check': check,
                                         'reason': reason}, ensure_ascii=False) + '\n')
    return 1 if failures else 0


__all__ = ['main']
