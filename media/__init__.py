"""Offline media inventory and deterministic business previews; never sends requests."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

_COMMON = ['store', 'sku', 'offer-id', 'product-id']
_SPECS = {
    'list': ('D01', 'R', ['kind', 'asset-dir', 'mapping', 'limit', 'max-pages', 'cursor']),
    'manifest': ('D01', 'R', ['kind', 'asset-dir', 'mapping']),
    'upload': ('D02', 'W', ['provider', 'files', 'mapping']),
    'main': ('D03', 'W', ['url', 'mapping']),
    'reorder': ('D03', 'W', ['mapping']),
    'replace': ('D03', 'W', ['mapping']),
    'restore': ('D03', 'W', ['snapshot']),
    'video': ('D04', 'W', ['manifest', 'operation']),
    'rich': ('D04', 'W', ['manifest', 'operation']),
    'audit': ('D05', 'R', ['expected', 'compare', 'threshold', 'fix-list', 'asset-dir']),
}
COMMANDS = {
    'media ' + verb: {'id': ident, 'mode': mode,
        'help': '本地素材' + verb + '；参数见 media/README.md。示例 --store demo --sku 001 ' + {
            'list': '--kind image', 'manifest': '--kind image --mapping mapping.json',
            'upload': '--provider purehub --files image.png --mapping mapping.json',
            'main': '--url https://example.invalid/new.png', 'reorder': '--mapping mapping.json',
            'replace': '--mapping mapping.json', 'restore': '--snapshot snapshot.json',
            'video': '--manifest video.json --operation set', 'rich': '--manifest rich.json --operation set',
            'audit': '--expected expected.json --compare url'}[verb],
        'options': _COMMON + opts} for verb, (ident, mode, opts) in _SPECS.items()
}
for _verb in ('brief', 'check'):
    COMMANDS['asset ' + _verb] = {'id': 'K03', 'mode': 'R',
        'help': '本地素材简报/事实检查；--source synthetic --batch demo --mapping mapping.json [--refs refs.json --facts facts.json]，不生成或发布素材',
        'options': _COMMON + ['source', 'batch', 'mapping', 'refs', 'facts']}


def _scalar(row, key, required=False):
    value = row.get(key)
    if isinstance(value, (list, dict, bool)):
        raise ValueError(key + ' 必须是单值字符串')
    if required and (value is None or str(value).strip() == ''):
        raise ValueError('缺少 ' + key)
    return value


def _file(value):
    if not isinstance(value, str) or not value:
        raise ValueError('需要本地文件路径')
    path = Path(value)
    if path.is_symlink() or not path.is_file():
        raise ValueError('文件不存在或为软链: ' + value)
    return path


def _json(row, key, required=True):
    value = _scalar(row, key, required)
    if value is None:
        return None
    try:
        return json.loads(_file(value).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('无效 JSON 文件: ' + key) from exc


def _url(value):
    if not isinstance(value, str):
        raise ValueError('素材 URL 必须是字符串')
    parts = urlsplit(value)
    if parts.scheme not in ('https', 'http') or not parts.netloc or parts.username or parts.password or any(c.isspace() for c in value):
        raise ValueError('素材必须是无凭据的 http(s) URL')
    return value


def _urls(value):
    if not isinstance(value, list):
        raise ValueError('images/videos 必须为有序 URL 数组')
    return [_url(v) for v in value]


def _dt(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError()
        return result
    except (TypeError, ValueError) as exc:
        raise ValueError('需要带时区 RFC3339 时间') from exc


def _target(row, data):
    store = _scalar(row, 'store', True)
    ids = {k: _scalar(row, k) for k in ('sku', 'offer_id', 'product_id') if row.get(k) is not None}
    if not ids:
        raise ValueError('至少需要 sku/offer_id/product_id')
    if any(not isinstance(v, str) or not v for v in ids.values()) or not isinstance(store, str):
        raise ValueError('标识必须保留为非空字符串')
    products = data.get('products', [])
    if not isinstance(products, list) or any(not isinstance(p, dict) for p in products):
        raise ValueError('products 必须为对象数组')
    hits = [p for p in products if p.get('store') == store and all(p.get(k) == v for k, v in ids.items())]
    if len(hits) > 1:
        raise ValueError('对象映射不唯一')
    if not hits:
        return None
    product = copy.deepcopy(hits[0])
    if row.get('as_of'):
        cutoff = _dt(row['as_of'])
        history = [h for h in data.get('history', []) if isinstance(h, dict)
                   and h.get('store') == store and all(h.get(k) == v for k, v in ids.items())
                   and h.get('observed_at') and _dt(h['observed_at']) <= cutoff
                   and (not h.get('window_end') or _dt(h['window_end']) <= cutoff)]
        if not history:
            return None
        product = copy.deepcopy(max(history, key=lambda h: _dt(h['observed_at'])))
    return product


def _binding(document, product, require_version=False):
    if not isinstance(document, dict):
        raise ValueError('文档必须是对象')
    if document.get('store') != product.get('store'):
        raise ValueError('文档店铺不匹配')
    keys = [k for k in ('sku', 'offer_id', 'product_id') if k in document]
    if not keys or any(document[k] != product.get(k) for k in keys):
        raise ValueError('文档对象错位或缺少标识')
    if require_version and (not product.get('version') or document.get('current_version') != product['version']):
        raise ValueError('当前版本缺失或已漂移，恢复需重做预览')
    return document


def _mapping(row, product):
    doc = _binding(_json(row, 'mapping'), product)
    items = doc.get('items')
    if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
        raise ValueError('mapping.items 必须为对象数组')
    positions = [x.get('position') for x in items]
    if any(type(n) is not int for n in positions) or sorted(positions) != list(range(1, len(items) + 1)):
        raise ValueError('position 必须唯一连续，从 1 开始')
    return sorted(items, key=lambda x: x['position'])


def _base(product):
    return {'source': {'type': 'local_fixture', 'platform_verified': False},
            'store': product.get('store'), 'sku': product.get('sku'),
            'offer_id': product.get('offer_id'), 'product_id': product.get('product_id'),
            'observed_at': product.get('observed_at'), 'version': product.get('version'),
            'missing_reasons': []}


def _preview(base, product, field, before, after, action, extra=None):
    if before == after:
        return dict(base, status='skipped', reason='no_change', before=before, after=after)
    if not product.get('version') or not product.get('observed_at'):
        return dict(base, status='blocked', missing_reasons=['version_or_observed_at_missing'])
    request = {'operation': action, 'store': product['store'],
               'identity': {k: product[k] for k in ('sku', 'offer_id', 'product_id') if k in product},
               'expected_version': product['version'], 'field': field, 'value': after}
    if extra:
        request.update(extra)
    return dict(base, status='preview', before=before, after=after,
                impact={'objects': 1, 'fields': [field], 'preserves_other_fields': True,
                        'side_effects': ['变更目标媒体；异步审核及实际展示需另行回读'],
                        'reversible_if': '保存旧值且恢复前当前版本匹配；恢复是新写入',
                        'readback': '重新提供实际商品媒体快照；本模块不联网',
                        'transport': 'not_implemented; simulation_only'}, request=request)


def handle(command, options, row, data):
    if command not in COMMANDS:
        raise ValueError('未知 media 命令')
    args = dict(options)
    args.update(row)
    if command.startswith('asset '):
        return _brief(command, args, data)
    product = _target(args, data)
    if product is None:
        return {'status': 'partial', 'source': {'type': 'local_fixture', 'platform_verified': False},
                'missing_reasons': ['history_unavailable' if args.get('as_of') else 'product_not_found_or_identifiers_conflict']}
    base = _base(product)
    verb = command.split()[1]
    media = product.get('media')
    if not isinstance(media, dict):
        return dict(base, status='partial', missing_reasons=['media_snapshot_missing'])
    if verb in ('list', 'manifest'):
        return _inventory(verb, args, product, base, media)
    if verb == 'upload':
        return _upload(args, product, base, data)
    if verb == 'audit':
        return _audit(args, product, base, media)
    field = 'images' if verb in ('main', 'reorder', 'replace', 'restore') else ('videos' if verb == 'video' else 'rich')
    if field not in media:
        return dict(base, status='blocked', missing_reasons=['current_' + field + '_missing'])
    before = copy.deepcopy(media[field])
    if field in ('images', 'videos'):
        _urls(before)
    if verb == 'main':
        if bool(args.get('url')) == bool(args.get('mapping')):
            raise ValueError('main 只可选 url 或 mapping 之一')
        if args.get('mapping'):
            mapped = _mapping(args, product)
            if len(mapped) != 1:
                raise ValueError('main mapping 必须恰有一项')
            url = _url(mapped[0].get('url'))
        else:
            url = _url(_scalar(args, 'url', True))
        after = [url] + [u for u in before[1:] if u != url]
    elif verb in ('reorder', 'replace'):
        after = _urls([x.get('url') for x in _mapping(args, product)])
        if not after or len(set(after)) != len(after):
            raise ValueError('完整图片清单不可为空或重复')
        if verb == 'reorder' and (len(before) != len(after) or set(before) != set(after)):
            raise ValueError('排序必须保持同一集合与数量')
    elif verb == 'restore':
        doc = _binding(_json(args, 'snapshot'), product, True)
        after = _urls(doc.get('images'))
        if not after or len(set(after)) != len(after):
            raise ValueError('恢复图片清单不可为空或重复')
    else:
        operation = _scalar(args, 'operation', True)
        if operation not in ('set', 'restore'):
            raise ValueError('operation 仅支持 set/restore')
        doc = _binding(_json(args, 'manifest'), product, operation == 'restore')
        if field not in doc:
            raise ValueError('manifest 缺少 ' + field)
        after = doc[field]
        if field == 'videos':
            after = _urls(after)
            if len(set(after)) != len(after):
                raise ValueError('视频引用重复')
        else:
            _rich(after)
        if not after and doc.get('allow_clear') is not True:
            raise ValueError('清空媒体需 allow_clear=true')
    return _preview(base, product, field, before, after, command)


def _rich(value):
    if not isinstance(value, dict) or not isinstance(value.get('references'), list) or 'content' not in value:
        raise ValueError('rich 必须含 content 和 references URL 数组')
    _urls(value['references'])
    def walk(node):
        if isinstance(node, str):
            if urlsplit(node).scheme in ('https', 'http') and _url(node) not in value['references']:
                raise ValueError('富内容含未声明引用')
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(value['content'])


def _inventory(verb, args, product, base, media):
    kind = _scalar(args, 'kind', True)
    field = {'image': 'images', 'video': 'videos', 'rich': 'rich'}.get(kind)
    if field is None:
        raise ValueError('kind 仅 image/video/rich')
    missing = []
    values = media.get(field)
    if values is None:
        missing.append(field + '_missing')
        values = []
    if field != 'rich':
        _urls(values)
        items = [{'position': n, 'role': 'main' if field == 'images' and n == 1 else kind,
                  'url': v, 'duplicate': values.count(v) > 1} for n, v in enumerate(values, 1)]
    else:
        if values:
            _rich(values)
        items = [{'rich': values}]
    mapped = _mapping(args, product) if args.get('mapping') else []
    for item in mapped:
        entry = dict(item)
        if entry.get('file'):
            path = Path(entry['file'])
            if args.get('asset_dir'):
                root = Path(_scalar(args, 'asset_dir', True)).resolve()
                path = root / path
                if not path.resolve().is_relative_to(root):
                    raise ValueError('映射文件超出 asset-dir')
            entry['exists'] = path.is_file() and not path.is_symlink()
            if not entry['exists']:
                missing.append('mapped_file_missing:' + str(entry['file']))
        else:
            entry['exists'] = None
        item.update(entry)
    files = []
    if args.get('asset_dir'):
        directory = Path(_scalar(args, 'asset_dir', True))
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError('asset-dir 必须是本地目录')
        files = sorted(p.name for p in directory.iterdir() if p.is_file() and not p.is_symlink())
    total = len(items)
    start = 0
    if verb == 'list':
        try:
            start = int(args.get('cursor') or 0)
            limit = int(args.get('limit', 100))
            pages = int(args.get('max_pages', 1))
        except (ValueError, TypeError) as exc:
            raise ValueError('分页参数必须为整数') from exc
        if start < 0 or limit < 1 or pages < 1 or limit > 10000 or pages > 1000:
            raise ValueError('分页范围错误')
        items = items[start:start + limit * pages]
    end = start + len(items)
    truncated = end < total
    return dict(base, status='partial' if missing or truncated else 'ok', kind=kind, items=items,
                mapping=mapped, local_files=files, missing_reasons=missing,
                total=total, total_basis='local_snapshot', pages_fetched=(math.ceil(len(items) / limit) if verb == 'list' else 1),
                next_cursor=str(end) if truncated else None, truncation_reason='local_page_limit' if truncated else None)


def _upload(args, product, base, data):
    if _scalar(args, 'provider', True) != 'purehub':
        raise ValueError('只接受显式 purehub，不切换提供方')
    files = args.get('files')
    if isinstance(files, str):
        files = [files]
    if not isinstance(files, list) or not files or any(not isinstance(v, str) for v in files):
        raise ValueError('files 为单个或重复指定的本地文件路径')
    mapping = _mapping(args, product)
    if any(not isinstance(x.get('file'), str) for x in mapping):
        raise ValueError('upload mapping 每项必须含 file')
    if {str(Path(x['file']).resolve()) for x in mapping} != {str(Path(x).resolve()) for x in files}:
        raise ValueError('files 与 mapping 不完全匹配')
    records, uploads, seen = [], [], {}
    existing = data.get('uploads', [])
    for name in files:
        path = _file(name)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        known = [u for u in existing if u.get('provider') == 'purehub' and u.get('sha256') == digest and u.get('store') == product['store']]
        if len({u.get('url') for u in known}) > 1:
            raise ValueError('已有上传映射冲突')
        record = {'file': name, 'sha256': digest, 'size_bytes': path.stat().st_size}
        if known:
            record.update(status='skipped', url=_url(known[0].get('url')), reason='existing_mapping')
        elif digest in seen:
            record.update(status='skipped', duplicate_of=seen[digest], reason='duplicate_content')
        else:
            record.update(status='pending', reason='external_adapter_unavailable')
            uploads.append({'file': name, 'sha256': digest, 'size_bytes': record['size_bytes']})
        seen[digest] = name
        records.append(record)
    if not uploads:
        return dict(base, status='skipped', files=records, mapping=mapping, reason='all_files_already_mapped_or_duplicate')
    result = _preview(base, product, 'external_assets', [], uploads, 'purehub.upload',
                      {'provider': 'purehub', 'mapping': mapping})
    result.update(files=records, mapping=mapping, missing_reasons=['purehub_adapter_unavailable_no_upload_performed'])
    if result['status'] == 'preview':
        result['impact'].update(side_effects=['外发文件、可能产生费用；当前未授权且没有传输实现'],
                                reversible_if='外部上传不可保证撤销；不自动删除', objects=len(uploads))
    return result


def _audit(args, product, base, media):
    expected = _binding(_json(args, 'expected'), product)
    wanted = _urls(expected.get('images'))
    if 'images' not in media:
        return dict(base, status='partial', missing_reasons=['current_images_missing'])
    actual = _urls(media['images'])
    compare = _scalar(args, 'compare') or 'url'
    if compare not in ('url', 'visual'):
        raise ValueError('compare 只可为 url/visual')
    try:
        threshold_value = _scalar(args, 'threshold')
        threshold = float('0.9' if threshold_value is None else threshold_value)
    except (ValueError, TypeError) as exc:
        raise ValueError('threshold 必须为 0..1 数值') from exc
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError('threshold 必须在 0..1')
    missing, checks = [], []
    image_module = None
    if compare == 'visual':
        try:
            from PIL import Image
            image_module = Image
        except ImportError:
            missing.append('optional_dependency_Pillow_missing')
    local = expected.get('local_files', {})
    if not isinstance(local, dict):
        raise ValueError('local_files 必须为 URL 到本地路径的对象')
    def pixels(url):
        if url not in local:
            raise ValueError('local_image_unavailable')
        path = _file(local[url])
        if args.get('asset_dir') and not path.resolve().is_relative_to(Path(args['asset_dir']).resolve()):
            raise ValueError('local_image_outside_asset_dir')
        with image_module.open(path) as im:
            width, height = im.size
            if width <= 0 or height <= 0:
                raise ValueError('invalid_dimensions')
            ratio = width / height
            small = im.convert('RGB').resize((32, 32))
            return list(small.getdata()), ratio
    for index in range(max(len(actual), len(wanted))):
        got = actual[index] if index < len(actual) else None
        want = wanted[index] if index < len(wanted) else None
        entry = {'position': index + 1, 'actual': got, 'expected': want}
        if got is None or want is None:
            entry.update(status='different', reason='count_mismatch')
        elif compare == 'url':
            entry.update(status='match' if got == want else 'pending', reason='exact_url' if got == want else 'url_changed_visual_verification_required')
            if got != want:
                missing.append('url_change_not_proof_of_visual_difference')
        elif image_module is None:
            entry.update(status='pending', reason='optional_dependency_Pillow_missing')
        else:
            try:
                a, ratio = pixels(got)
                b, expected_ratio = pixels(want)
                similarity = 1 - sum(abs(x - y) for p, q in zip(a, b) for x, y in zip(p, q)) / (32 * 32 * 3 * 255)
                ratio_match = abs(ratio - expected_ratio) <= 0.01
                entry.update(status='match' if similarity >= threshold and ratio_match else 'different',
                             similarity=similarity, actual_ratio=ratio, expected_ratio=expected_ratio,
                             ratio_tolerance=0.01)
            except (ValueError, OSError) as exc:
                entry.update(status='pending', reason=str(exc))
                missing.append('local_image_unavailable_or_invalid')
        checks.append(entry)
    pending = any(x['status'] == 'pending' for x in checks) or bool(missing)
    result = dict(base, status='partial' if pending else 'ok', checks=checks,
                  differences=sum(x['status'] == 'different' for x in checks),
                  count_match=len(actual) == len(wanted), algorithm='exact_url' if compare == 'url' else 'RGB_32x32_mean_absolute_similarity',
                  threshold=threshold, missing_reasons=sorted(set(missing)))
    if args.get('fix_list'):
        destination = Path(_scalar(args, 'fix_list', True))
        if destination.exists():
            raise ValueError('fix-list 已存在，拒绝覆盖')
        payload = {'store': product['store'], 'sku': product.get('sku'), 'current_version': product.get('version'),
                   'proposed_images': wanted, 'requires_human_review': True, 'checks': checks}
        try:
            with destination.open('x', encoding='utf-8') as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
        except OSError as exc:
            raise ValueError('无法创建本地 fix-list') from exc
        result['fix_list'] = str(destination)
    return result


def _brief(command, args, data):
    source = _scalar(args, 'source', True)
    batch = _scalar(args, 'batch', True)
    doc = _json(args, 'mapping')
    if not isinstance(doc, dict) or doc.get('source') != source or doc.get('batch') != batch:
        raise ValueError('素材清单 source/batch 不匹配')
    items = doc.get('items')
    if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
        raise ValueError('items 必须为对象数组')
    refs = _json(args, 'refs', False) or []
    facts = _json(args, 'facts', False) or []
    if not isinstance(refs, list) or not isinstance(facts, list):
        raise ValueError('refs/facts 必须为数组')
    if any(not isinstance(x, dict) for x in refs + facts):
        raise ValueError('引用与事实必须为对象')
    missing = []
    for index, item in enumerate(items):
        if not item.get('sku') or not item.get('originals'):
            missing.append('item_%d_missing_sku_or_originals' % index)
        if not item.get('source'):
            missing.append('item_%d_source_missing' % index)
        if item.get('authorized') is not True:
            missing.append('item_%d_authorization_missing' % index)
        if not item.get('keywords'):
            missing.append('item_%d_keywords_missing' % index)
        associated = [f for f in facts if f.get('sku') == item.get('sku')]
        if not associated:
            missing.append('item_%d_product_facts_missing' % index)
    for index, ref in enumerate(refs):
        if not ref.get('source') or ref.get('authorized') is not True:
            missing.append('ref_%d_source_or_authorization_missing' % index)
    for index, fact in enumerate(facts):
        if not fact.get('source') or 'value' not in fact or not fact.get('field') or not fact.get('sku'):
            missing.append('fact_%d_unsubstantiated' % index)
    return {'status': 'partial' if missing else 'ok', 'source': {'type': 'local_documents', 'name': source, 'platform_verified': False},
            'batch': batch, 'items': items, 'references_not_product_facts': refs, 'product_facts': facts,
            'missing_reasons': missing, 'next_step': '外部工具人工制作；本命令不调用生成、翻译或发布服务',
            'check_only': command == 'asset check'}
