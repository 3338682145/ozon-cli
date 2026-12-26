"""Offline CLI business probes for every command owned by media.

Run from the project root: python3.12 -B -m probe_media
Only generated temporary documents are passed to core.cli.main. No live,
apply, credentials, external adapters, or existing user files are used.
A verified record proves only the concrete synthetic check stated in it.
"""
from __future__ import annotations

import hashlib
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory


A = 'https://example.invalid/a.png'
B = 'https://example.invalid/b.png'
C = 'https://example.invalid/c.png'
V = 'https://example.invalid/video.mp4'


def _documents(root):
    def document(name, value):
        path = root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return str(path)

    identity = {'store': 'demo', 'sku': '001'}
    product = dict(identity, offer_id='demo-a', product_id='010',
                   version='synthetic-v1', observed_at='2026-12-20T10:00:00Z',
                   media={'images': [A, B], 'videos': [],
                          'rich': {'content': {}, 'references': []}},
                   attrs={'unrelated': 'preserved'})
    fixture = document('fixture.json', {'products': [product], 'history': [], 'uploads': []})
    mapping = document('mapping.json', dict(identity, items=[
        {'position': 1, 'url': B}, {'position': 2, 'url': A}]))
    replacement = document('replacement.json', dict(identity, items=[{'position': 1, 'url': C}]))
    snapshot = document('snapshot.json', dict(identity, current_version='synthetic-v1', images=[C]))
    rich = {'content': {'image': C}, 'references': [C]}
    manifest = document('manifest.json', dict(identity, videos=[V], rich=rich))
    expected = document('expected.json', dict(identity, images=[A, B]))
    files = [root / 'one.bin', root / 'two.bin']
    payload = b'synthetic duplicate media payload; not an actual image'
    for path in files:
        path.write_bytes(payload)
    upload = document('upload.json', dict(identity, items=[
        {'position': index, 'file': str(path)} for index, path in enumerate(files, 1)]))
    asset_items = [{'sku': '001', 'source': 'synthetic', 'originals': [A],
                    'authorized': True, 'keywords': ['synthetic toy']}]
    asset = document('assets.json', {'source': 'synthetic', 'batch': 'probe', 'items': asset_items})
    facts = [{'sku': '001', 'source': 'synthetic_spec', 'field': 'size', 'value': '10', 'unit': 'cm'}]
    refs = [{'source': 'synthetic_reference', 'authorized': True, 'url': B}]
    facts_path = document('facts.json', facts)
    refs_path = document('refs.json', refs)
    cases = {
        'media list': ['--kind', 'image'],
        'media manifest': ['--kind', 'image', '--mapping', mapping],
        'media upload': ['--provider', 'purehub', '--files', str(files[0]), '--files', str(files[1]), '--mapping', upload],
        'media main': ['--url', C],
        'media reorder': ['--mapping', mapping],
        'media replace': ['--mapping', replacement],
        'media restore': ['--snapshot', snapshot],
        'media video': ['--manifest', manifest, '--operation', 'set'],
        'media rich': ['--manifest', manifest, '--operation', 'set'],
        'media audit': ['--expected', expected, '--compare', 'url'],
    }
    for verb in ('brief', 'check'):
        cases['asset ' + verb] = ['--source', 'synthetic', '--batch', 'probe',
                                  '--mapping', asset, '--facts', facts_path, '--refs', refs_path]
    return fixture, cases, {'rich': rich, 'facts': facts, 'refs': refs,
                            'asset_items': asset_items,
                            'digest': hashlib.sha256(payload).hexdigest(), 'size': len(payload)}


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _check(command, spec, result, code, context):
    _require(code != 2 and not result.get('parameter_errors'), '参数错误，未完成业务验证')
    _require(result.get('command') == command, 'CLI 返回命令不一致')
    _require(isinstance(result.get('items'), list) and len(result['items']) == 1, '应返回单个目标结果')
    item = result['items'][0]
    _require(not item.get('error_type'), 'CLI 返回业务执行错误')
    _require(item.get('store') == 'demo' and item.get('sku') == '001', '目标店铺或前导零标识不一致')
    if spec.get('mode') == 'W':
        _require(code == 0 and result.get('status') == 'preview', '写动作未成功产生离线预览')
        previews = result.get('previews', result['items'])
        _require(len(previews) == 1, '预览目标数量不一致')
        plan = previews[0]
        _require(plan.get('status') == 'preview', '业务预览缺失')
        _require(all(key in plan for key in ('before', 'after', 'impact', 'request')), '预览四要素缺失')
        request = plan['request']
        _require(request.get('store') == 'demo' and request.get('identity', {}).get('sku') == '001', '请求目标错位')
        _require(request.get('expected_version') == 'synthetic-v1', '请求未绑定版本')
        expected = {
            'media main': ('images', [A, B], [C, B]),
            'media reorder': ('images', [A, B], [B, A]),
            'media replace': ('images', [A, B], [C]),
            'media restore': ('images', [A, B], [C]),
            'media video': ('videos', [], [V]),
            'media rich': ('rich', {'content': {}, 'references': []}, context['rich']),
        }
        if command == 'media upload':
            records = plan.get('files', [])
            _require(len(records) == 2, '未返回逐文件查重结果')
            _require(records[0].get('sha256') == context['digest'] and records[0].get('size_bytes') == context['size'], '上传文件摘要或大小不符')
            _require(records[1].get('reason') == 'duplicate_content', '相同内容未去重')
            _require(plan['before'] == [] and len(plan['after']) == 1, '去重后上传影响应为一个文件')
            _require(request.get('operation') == 'purehub.upload' and request.get('provider') == 'purehub', '提供方或动作不符')
            _require(request.get('field') == 'external_assets' and request.get('value') == plan['after'], '上传请求与预览不符')
            _require('purehub_adapter_unavailable_no_upload_performed' in plan.get('missing_reasons', []), '未披露上传适配缺口')
            return '合成双文件摘要查重为一项；仅 purehub 上传预览，适配器未执行'
        _require(command in expected, '新增写命令尚无具体断言')
        field, before, after = expected[command]
        _require(plan['before'] == before and plan['after'] == after, '媒体旧值或目标清单不符')
        _require(request.get('field') == field and request.get('value') == after and request.get('operation') == command, '确定性请求字段不符')
        _require(plan['impact'].get('fields') == [field] and plan['impact'].get('preserves_other_fields') is True, '预览影响范围不符')
        return {'media main': '主图替换为 C 并保留副图 B；核版本及单字段预览',
                'media reorder': '同集合 A/B 调为 B/A；核完整有序请求',
                'media replace': '整套 A/B 替换为 C；核完整清单预览',
                'media restore': '绑定当前版本恢复为 C；核恢复预览',
                'media video': '空视频设为合成视频引用；仅 videos 字段预览',
                'media rich': '富内容及声明引用一致；仅 rich 字段预览'}[command]
    _require(code == 0 and result.get('status') == 'ok' and item.get('status') == 'ok', '只读样本未完整成功')
    if command in ('media list', 'media manifest'):
        entries = item.get('items', [])
        _require([entry.get('url') for entry in entries] == [A, B], '图片顺序不符')
        _require(entries[0].get('role') == 'main' and [entry.get('position') for entry in entries] == [1, 2], '主图角色或位置不符')
        _require(item.get('total') == 2 and item.get('next_cursor') is None, '清单数量或分页不符')
        if command == 'media manifest':
            _require([entry.get('url') for entry in item.get('mapping', [])] == [B, A], '文件映射顺序丢失')
        return '核主副图 A/B 顺序、位置、总量及映射（如指定）；未上传'
    if command == 'media audit':
        checks = item.get('checks', [])
        _require(item.get('count_match') is True and item.get('differences') == 0, '数量或差异不符')
        _require(len(checks) == 2 and all(entry.get('status') == 'match' and entry.get('actual') == entry.get('expected') for entry in checks), '逐位置 URL 核验不符')
        _require(item.get('algorithm') == 'exact_url', '算法标注不符')
        return '两张图逐位置 URL 相等且数量匹配；不证明视觉相似度'
    if command in ('asset brief', 'asset check'):
        _require(item.get('batch') == 'probe' and item.get('items') == context['asset_items'], '素材批次或原图清单不符')
        _require(item.get('product_facts') == context['facts'] and item.get('references_not_product_facts') == context['refs'], '事实与参考未分别保留')
        _require(item.get('check_only') is (command == 'asset check'), 'brief/check 动作标记不符')
        _require(item.get('missing_reasons') == [], '合成授权或事实证据仍有缺失')
        return '核批次、原图、授权、关键词，并分列商品事实与参考；不调用制作服务'
    raise AssertionError('新增命令尚无具体业务断言')


def run(stdout=None):
    """Emit exactly one measured JSON record per media-owned registry command."""
    import sys
    from core.cli import main
    from media import COMMANDS

    output = sys.stdout if stdout is None else stdout
    failures = 0
    with TemporaryDirectory(prefix='ozon-probe-media-') as directory:
        root = Path(directory)
        fixture, cases, context = _documents(root)
        for command, spec in sorted(COMMANDS.items()):
            record = {'command': command, 'status': 'failed', 'verified': False,
                      'check': '离线 CLI 合成业务核验', 'reason': ''}
            captured, errors = io.StringIO(), io.StringIO()
            try:
                args = command.split() + ['--store', 'demo', '--sku', '001',
                        '--fixture', fixture, '--state-dir', str(root / 'state')] + cases.get(command, [])
                # Always use the real registry and entrypoint, never direct handle calls.
                with redirect_stdout(errors), redirect_stderr(errors):
                    code = main(args, stdout=captured, stderr=errors)
                result = json.loads(captured.getvalue())
                record['status'] = result.get('status', 'failed')
                _require(command in cases, '注册表新增命令已调用，但缺少正向样本和业务断言')
                record['check'] = _check(command, spec, result, code, context)
                record['verified'] = True
            except Exception as exc:
                record['reason'] = str(exc) if isinstance(exc, AssertionError) else type(exc).__name__ + ': 离线入口或结果解析失败'
                failures += 1
            output.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
    return 1 if failures else 0
