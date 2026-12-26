"""catalog 全注册命令的离线 CLI 业务探针。

运行：python3.12 -B -m probe_catalog。仅使用自建临时合成文件；不读取
用户业务文件，不执行 apply/live，不证明生产或旧仓文件级完整替代。
新增注册命令仍调用 CLI，但未定义业务断言时明确报告缺口。
"""
from __future__ import annotations

import copy
import io
import json
from pathlib import Path
import tempfile
from unittest.mock import patch


def samples():
    products = []
    for sku, offer, pid, color, visibility in (
        ('001', 'demo-a', '00011', 'red', 'visible'),
        ('002', 'demo-b', '00012', 'blue', 'archived'),
    ):
        products.append(dict(store='demo', sku=sku, offer_id=offer, product_id=pid,
            title='Toy', brand='Demo', category_id='toys', type_id='toy',
            visibility=visibility, version='v1', observed_at='2026-12-27T09:00:00Z',
            attrs={'4191': 'Synthetic description', '23171': ['toy'], 'color': color},
            model_info={'model_id': 'm' + sku}, variant_values={'color': color},
            stocks=None, source_errors={'stocks': 'synthetic_source_failure'},
            rating={'score': '85', 'scale': '100'}, errors=[{'code': 'synthetic_review'}],
            documents='pending_review', moderation='approved', price_quarantine=False,
            sellability={'sellable': False, 'reason': 'stock_unavailable'}))
    data = dict(fixture_notice='Synthetic only; not platform evidence', products=products,
        products_complete=True,
        categories=[{'category_id': 'root', 'parent_id': None, 'name': 'Catalog', 'language': 'ru'},
                    {'category_id': 'toys', 'parent_id': 'root', 'name': 'Toys', 'language': 'ru'}],
        category_schemas=[dict(category_id='toys', type_id='toy', language='ru',
            certificate_required=True,
            attributes=[{'id': 'color', 'required': True, 'dictionary': True,
                         'values': [{'id': 'red', 'value': 'Red'}, {'id': 'blue', 'value': 'Blue'}]},
                        {'id': '4191', 'required': True}],
            variant_rule={'attribute_id': '9048', 'attribute_9048_applicable': True, 'aspects': ['color']})],
        listing_tasks=[{'store': 'demo', 'task_id': 'task-a', 'items': [
            {'sku': '001', 'offer_id': 'demo-a', 'product_id': '00011', 'state': 'accepted'}]}],
        listing_observations=[{'store': 'demo', 'sku': '001', 'offer_id': 'demo-a',
            'product_id': '00011', 'task_id': 'task-a', 'elapsed_seconds': 30,
            'observed_at': '2026-12-27T09:00:30Z', 'actual': {'title': 'New Toy'}}])
    draft = dict(offer_id='demo-new', title='New synthetic toy', brand='Demo',
        category_id='toys', type_id='toy', attrs={'color': 'red', '4191': 'New description'},
        dimensions={'length': '100', 'width': '80', 'height': '50', 'unit': 'mm'},
        weight={'value': '200', 'unit': 'g'}, source={'facts': [{'source': 'synthetic_owner_record'}]},
        evidence={'certificate_id': 'synthetic-cert'})
    return data, draft


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def case(command, files):
    """参数与核验标签；不从帮助文本推测业务成功。"""
    extras = {
        'product resolve': ['--sku', '001'],
        'product list': ['--visibility', 'archived'],
        'product show': ['--sku', '001', '--fields', 'base,attrs,description,stocks'],
        'product rating': ['--sku', '001'],
        'product errors': ['--sku', '001'],
        'product sellability': ['--sku', '001'],
        'product rename-offer': ['--offer-id', 'demo-a', '--new-offer-id', 'demo-new'],
        'category tree': ['--category-id', 'root'],
        'category search': ['--text', 'TOY', '--language', 'ru'],
        'category attributes': ['--category-id', 'toys', '--type-id', 'toy'],
        'category values': ['--category-id', 'toys', '--type-id', 'toy', '--attribute-id', 'color', '--text', 'blue'],
        'listing prepare': ['--draft', files['draft']],
        'listing validate': ['--draft', files['draft']],
        'listing create': ['--draft', files['draft'], '--stage', 'single'],
        'listing borrow': ['--draft', files['draft'], '--stage', 'single', '--source-sku', '001'],
        'listing update': ['--sku', '001', '--patch', files['patch'], '--mode', 'attributes'],
        'listing archive': ['--sku', '001', '--reason', 'synthetic_manual'],
        'listing restore': ['--sku', '002', '--reason', 'synthetic_manual'],
        'listing relist': ['--sku', '001', '--reason', 'synthetic_manual', '--new-offer-id', 'demo-new', '--draft', files['draft']],
        'variant inspect': ['--members', '001,002'],
        'variant merge': ['--members', '001,002', '--aspect', 'color', '--target-model', 'm-new'],
        'variant split': ['--members', '001,002', '--aspect', 'color'],
    }
    for verb in ('status', 'verify', 'diff'):
        extras['listing ' + verb] = ['--sku', '001', '--task-id', 'task-a', '--expected', files['expected'], '--timeout', '30']
    return extras.get(command, [])


def verify(command, item, data):
    """断言的输入必须来自真实 core CLI 的 JSON 输出。"""
    domain, verb = command.split()
    if domain == 'product':
        if verb == 'resolve':
            require((item['sku'], item['offer_id'], item['product_id']) == ('001', 'demo-a', '00011'), '三标识映射或前导零不符')
            return '合成三标识关联及前导零'
        if verb == 'list':
            require([p['sku'] for p in item['items']] == ['002'], '归档筛选不符')
            require(item['pagination']['total_basis'] == 'local_snapshot_only', '分页依据不符')
            return '合成归档筛选及快照分页依据'
        if verb == 'show':
            fields = item['fields']
            require(item['status'] == 'partial' and fields['description']['effective'] == 'Synthetic description', '描述4191回退不符')
            require(fields['description']['tags_23171'] == ['toy'] and fields['stocks'] is None, '标签或缺库存不符')
            require(fields['base']['title'] == 'Toy' and 'stocks:synthetic_source_failure' in item['missing_reasons'], '单源失败未保留已知值')
            return '合成4191描述、23171标签；库存失败保留标题'
        if verb in ('rating', 'errors', 'sellability'):
            require(item[verb] == data['products'][0][verb], '业务原值不符')
            require(item['reasons']['documents'] == 'pending_review' and 'request' not in item, '文档原因丢失或只读夹带请求')
            return '合成' + verb + '原值及文档待核原因，无写请求'
        if verb == 'rename-offer':
            require(item['executable'] is False and item['request']['executable'] is False, 'P被提升为可执行')
            require(item['before']['offer_id'] == 'demo-a' and item['after']['offer_id'] == 'demo-new', '旧新货号不符')
            require(item['impact']['old_new_mapping'] == {'demo-a': 'demo-new'}, '台账映射不符')
            return '合成改号旧新映射且仅预览'
    if domain == 'category':
        rows = item['items']
        if verb == 'tree':
            require([p['category_id'] for p in rows] == ['root', 'toys'], '树层级范围不符')
        elif verb == 'search':
            require([p['category_id'] for p in rows] == ['toys'], '大小写搜索不符')
        elif verb == 'attributes':
            require(rows[0]['id'] == 'color' and rows[0]['required'] is True and rows[0]['dictionary'] is True, '必填字典结构不符')
        elif verb == 'values':
            require(rows == [{'id': 'blue', 'value': 'Blue'}] and item['category_id'] == 'toys', '本类目字典筛选不符')
        else:
            raise AssertionError('新增类目命令缺业务断言')
        return '合成类目' + verb + '的层级/必填/字典具体记录'
    if domain == 'listing' and verb in ('prepare', 'validate'):
        require(item['valid'] is True and item['external_fetch'] is False, '草稿未通过或发生外部抓取')
        require(item['draft']['weight']['unit'] == 'g' and item['schema'] == {'category_id': 'toys', 'type_id': 'toy'}, '单位或模式不符')
        return '合成事实、资质、尺寸重量草稿有效且不外抓'
    if domain == 'listing' and verb in ('status', 'verify', 'diff'):
        require(item['acceptance_state'] == 'accepted' and item['effect_state'] == 'normalized', '回执与生效未分离')
        require(item['normalizations'][0]['expected'] == 'New  Toy' and item['normalizations'][0]['actual'] == 'New Toy', '规范化证据不符')
        require(item['differences'] == [] and item['polling']['network_requests'] == 0, '差异或轮询边界不符')
        return '合成受理后回读、空白规范化及零网络轮询'
    if domain == 'variant' and verb == 'inspect':
        require([(p['sku'], p['model_info']['model_id']) for p in item['members']] == [('001', 'm001'), ('002', 'm002')], '成员model_info不符')
        return '合成逐成员model_info原值'
    require(item['status'] == 'preview', '写动作未得到预览')
    require(all(k in item for k in ('before', 'after', 'impact', 'request')), '预览四字段缺失')
    request = item['request']
    require(request['action'] == command and request['store'] == 'demo', '请求动作或店铺不符')
    payload = request['payload']
    if domain == 'listing' and verb in ('create', 'borrow'):
        require(payload['offer_id'] == 'demo-new' and request['stage'] == 'single' and 'stocks' not in payload and 'source' not in payload, '上架夹带副作用或目标不符')
        require(item['task_id'] is None, '预览伪造任务号')
        if verb == 'borrow':
            require(request['source']['sku'] == '001' and item['source_target_diff']['title']['target'] == 'New synthetic toy', '借卡来源差异不符')
        return '合成上架目标、阶段、无库存副作用；借卡核来源差异'
    if command == 'listing update':
        require(item['after']['title'] == 'New  Toy' and item['after']['attrs'] == item['before']['attrs'], '更新未保留属性')
        require(payload['title'] == 'New  Toy' and 'stocks' not in payload, '内容请求夹带库存')
        return '合成标题更新保留属性且不夹带库存'
    if domain == 'listing' and verb in ('archive', 'restore'):
        target = 'archived' if verb == 'archive' else 'visible'
        require(payload == {'visibility': target, 'reason': 'synthetic_manual'} and item['after']['visibility'] == target, '可见状态请求不符')
        return '合成' + verb + '单独可见状态请求'
    if command == 'listing relist':
        require(payload['operation'] == 'create_new_listing' and payload['listing']['offer_id'] == 'demo-new', '重上架目标不符')
        require(item['impact']['old_product_unchanged']['sku'] == '001' and item['impact']['side_effects'] == ['create_new_listing'], '重上架隐式改旧卡')
        return '合成重上架仅建新卡，旧卡不动'
    if domain == 'variant' and verb in ('merge', 'split'):
        members = payload['members']
        require([p['sku'] for p in members] == ['001', '002'], '合拆成员范围不符')
        require([p['model_id'] for p in members] == (['m-new', 'm-new'] if verb == 'merge' else [None, None]), '合拆目标model不符')
        require([p['value'] for p in members] == ['red', 'blue'] and len(item['impact']['objects']) == 2, '区分属性或影响范围不符')
        return '合成合拆逐成员目标model、区分属性及完整影响范围'
    raise AssertionError('新增注册命令缺具体业务断言')


def run(stdout=None):
    import sys
    from catalog import COMMANDS
    from core.cli import main
    stdout = sys.stdout if stdout is None else stdout
    failures = 0
    for command, spec in sorted(COMMANDS.items()):
        status, verified, check, reason = 'failed', False, '离线合成业务核验', ''
        try:
            with tempfile.TemporaryDirectory(prefix='probe-catalog-') as directory:
                root = Path(directory)
                data, draft = samples()
                files = {}
                for name, value in {'fixture': data, 'draft': draft, 'patch': {'title': 'New  Toy'}, 'expected': {'title': 'New  Toy'}}.items():
                    path = root / (name + '.json')
                    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
                    files[name] = str(path)
                args = command.split() + ['--store', 'demo', '--fixture', files['fixture'], '--state-dir', str(root / 'state')] + case(command, files)
                out, err = io.StringIO(), io.StringIO()
                # 只禁止外部传输；仍走实际 CLI 注册、校验及 safety 预览链。
                with patch('socket.socket', side_effect=RuntimeError('probe_network_forbidden')), patch('socket.create_connection', side_effect=RuntimeError('probe_network_forbidden')), patch('subprocess.Popen', side_effect=RuntimeError('probe_external_process_forbidden')):
                    code = main(args, stdout=out, stderr=err)
                envelope = json.loads(out.getvalue())
                status = envelope.get('status', 'failed')
                require(code != 2 and not envelope.get('parameter_errors') and envelope.get('error_type') != 'parameter_error', '参数错误，不能视为通过')
                require(envelope.get('command') == command, 'CLI动作关联不符')
                require(code in (0, 4), '未取得可验证业务结果，退出码=' + str(code))
                rows = envelope.get('items', [])
                require(len(rows) == 1 and rows[0].get('error_type') is None, '缺少唯一业务结果或执行异常')
                item = rows[0]
                if spec.get('mode') == 'W':
                    require(status == 'preview', '安全层未维持预览状态')
                    item = envelope.get('previews', rows)[0]
                elif spec.get('mode') == 'P':
                    require(status == 'preview', 'P未维持预览状态')
                check = verify(command, item, data)
                require(status in ('ok', 'preview') or (command == 'product show' and status == 'partial'), '非预期业务状态')
                verified = True
        except Exception as exc:
            reason = type(exc).__name__ + ': ' + str(exc)
        failures += not verified
        stdout.write(json.dumps(dict(command=command, status=status, verified=verified, check=check, reason=reason), ensure_ascii=False, separators=(',', ':')) + '\n')
    return 1 if failures else 0
