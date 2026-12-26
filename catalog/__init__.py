"""Local, deterministic catalog implementation. No network or persistent state."""
from __future__ import annotations
import copy
import json
import math
import unicodedata
from datetime import datetime
from pathlib import Path

IDS = ('sku', 'offer_id', 'product_id')
CONTENT = ('title', 'description', 'tags', 'rich', 'dimensions', 'weight', 'attrs')
FIELDS = ('base', 'attrs', 'description', 'media', 'prices', 'stocks', 'model', 'status')
COMMANDS = {}


def register(domain, verbs, ident, mode, opts, example):
    for verb in verbs.split():
        COMMANDS[f'{domain} {verb}'] = dict(id=ident, mode=mode,
            help=f'{ident} {mode} 本地快照/预览；例 {example}；参数类型和缺口见 catalog/README.md',
            options=list(dict.fromkeys('store sku offer-id product-id'.split() + opts.split())))


register('product', 'resolve list', 'B01', 'R', 'visibility category-id limit max-pages cursor', '--store demo --sku 001')
register('product', 'show', 'B02', 'R', 'fields', '--store demo --sku 001 --fields base,attrs,description')
register('category', 'tree attributes values search', 'B03', 'R', 'category-id type-id attribute-id text language limit max-pages cursor', '--category-id toys --type-id toy --language ru')
register('product', 'rating errors sellability', 'B04', 'R', 'warehouse-id', '--store demo --sku 001')
register('product', 'rename-offer', 'B05', 'P', 'new-offer-id', '--store demo --offer-id demo-a --new-offer-id demo-b')
register('listing', 'prepare validate', 'C01', 'R', 'draft category-id type-id source-sku assets evidence', '--store demo --draft draft.json --category-id toys --type-id toy')
register('listing', 'create borrow', 'C02', 'W', 'draft source-sku stage assets evidence', '--store demo --draft draft.json --stage single')
register('listing', 'update', 'C03', 'W', 'patch mode base-snapshot clear-fields', '--store demo --sku 001 --patch patch.json --mode attributes')
register('listing', 'archive restore relist', 'C04', 'W', 'reason draft new-offer-id', '--store demo --sku 001 --reason manual')
register('variant', 'inspect', 'C05', 'R', 'members target-model aspect group-value', '--store demo --members 001,002')
register('variant', 'merge split', 'C05', 'W', 'members target-model aspect group-value', '--store demo --members 001,002 --target-model m --aspect color')
register('listing', 'status verify diff', 'C06', 'R', 'task-id plan baseline expected timeout interval', '--store demo --task-id task-a --sku 001 --timeout 180 --interval 10')


def one(v, name, required=False):
    if v is None or v == '':
        if required:
            raise ValueError('缺少 ' + name)
        return None
    if not isinstance(v, str) or v.strip() != v or any(ord(c) < 32 for c in v):
        raise ValueError(name + ' 必须为单值字符串，无边界空白/控制符，保留前导零')
    return v


def csv(v, name):
    if v is None:
        return []
    out = []
    for part in v if isinstance(v, list) else [v]:
        if not isinstance(part, str):
            raise ValueError(name + ' 必须为字符串或重复字符串')
        for item in part.split(','):
            item = item.strip()
            if not item:
                raise ValueError(name + ' 含空项')
            if item not in out:
                out.append(item)
    return out


def integer(v, name, default, minimum=1, maximum=10000):
    if v is None:
        return default
    if isinstance(v, bool) or not str(v).isascii() or not str(v).isdigit() or not minimum <= int(v) <= maximum:
        raise ValueError(f'{name} 必须为 {minimum}..{maximum} 整数')
    return int(v)


def file(v, name, required=False):
    path = one(v, name, required)
    if path is None:
        return None
    try:
        with Path(path).open(encoding='utf-8') as stream:
            obj = json.load(stream)
    except (OSError, ValueError) as exc:
        raise ValueError(f'{name} 不是可读 JSON: {exc}') from None
    if not isinstance(obj, dict):
        raise ValueError(name + ' 顶层必须为对象')
    return obj


def result(status='ok', **fields):
    return dict(status=status, source={'kind': 'local_fixture', 'platform_verified': False},
                **{'missing_reasons': [], **fields})


def gap(reason, **fields):
    return result('blocked', missing_reasons=[reason], **fields)


def products(data):
    items = data.get('products', [])
    if not isinstance(items, list) or any(not isinstance(p, dict) for p in items):
        raise ValueError('products 必须为对象列表')
    for p in items:
        one(p.get('store'), 'products.store', True)
        for k in IDS:
            if k in p:
                one(p[k], 'products.' + k, True)
    return items


def identity(p):
    return {k: p[k] for k in ('store',) + IDS if k in p}


def resolve(row, data):
    ids = {k: one(row[k], k, True) for k in IDS if row.get(k) is not None}
    if not ids:
        raise ValueError('至少指定 sku / offer_id / product_id 之一')
    candidates = [p for p in products(data) if p['store'] == row['store']]
    matches = [p for p in candidates if all(p.get(k) == v for k, v in ids.items())]
    if len(matches) == 1:
        return copy.deepcopy(matches[0]), None
    reason = 'ambiguous_identity' if len(matches) > 1 else 'identity_conflict' if any(
        any(p.get(k) == v for k, v in ids.items()) for p in candidates) else 'product_not_found'
    return None, gap(reason, store=row['store'], identifiers=ids)


def page(items, row):
    limit = integer(row.get('limit'), 'limit', 100)
    pages = integer(row.get('max_pages'), 'max_pages', 1, maximum=1000)
    offset = integer(row.get('cursor'), 'cursor', 0, 0, 10**12)
    if offset > len(items):
        raise ValueError('cursor 超出本地快照')
    end = min(offset + limit * pages, len(items))
    return dict(items=copy.deepcopy(items[offset:end]), pagination=dict(
        pages_fetched=math.ceil((end-offset)/limit), total=len(items), total_basis='local_snapshot_only',
        next_cursor=str(end) if end < len(items) else None, truncated=end < len(items),
        truncation_reason='max_pages' if end < len(items) else None))


def schema(data, category, type_id, language=None):
    found = [s for s in data.get('category_schemas', []) if s.get('category_id') == category
             and s.get('type_id') == type_id and (not language or s.get('language') == language)]
    return found[0] if len(found) == 1 else None


def attrs(p):
    return p.get('attrs', p.get('attributes', {}))


def attribute(values, aid):
    if isinstance(values, dict):
        return values.get(str(aid))
    if isinstance(values, list):
        found = [a.get('values', a.get('value')) for a in values if str(a.get('id')) == str(aid)]
        return found[0] if len(found) == 1 else None
    return None


def category_command(action, row, data):
    cat = one(row.get('category_id'), 'category_id', action in ('attributes', 'values'))
    typ = one(row.get('type_id'), 'type_id', action in ('attributes', 'values'))
    lang = one(row.get('language'), 'language')
    if action in ('tree', 'search'):
        nodes = data.get('categories')
        if nodes is None:
            return gap('category_snapshot_unavailable')
        if not isinstance(nodes, list):
            raise ValueError('categories 必须为节点列表')
        if action == 'tree' and cat:
            selected = {cat}
            for _ in range(len(nodes)):
                selected.update(n['category_id'] for n in nodes if n.get('parent_id') in selected)
            nodes = [n for n in nodes if n.get('category_id') in selected]
        if action == 'search':
            text = one(row.get('text'), 'text', True).casefold()
            nodes = [n for n in nodes if text in str(n.get('name', '')).casefold()
                     and (not cat or n.get('category_id') == cat)]
        if lang:
            nodes = [n for n in nodes if n.get('language') == lang]
        return result(**page(nodes, row))
    s = schema(data, cat, typ, lang)
    if s is None:
        return gap('category_schema_unavailable')
    if action == 'attributes':
        return result(category_id=cat, type_id=typ, observed_at=s.get('observed_at'), **page(s.get('attributes', []), row))
    aid = one(row.get('attribute_id'), 'attribute_id', True)
    found = [a for a in s.get('attributes', []) if str(a.get('id')) == aid]
    if len(found) != 1:
        return gap('attribute_not_in_category')
    values = found[0].get('values')
    if values is None:
        return gap('dictionary_unavailable_or_not_dictionary')
    text = one(row.get('text'), 'text')
    if text:
        values = [v for v in values if text.casefold() in str(v.get('value', '')).casefold()]
    return result(category_id=cat, type_id=typ, attribute_id=aid, **page(values, row))


def preview(command, before, after, row, payload=None, impact=None, **fields):
    if before == after:
        return result('skipped', before=before, after=after, missing_reasons=['no_change'])
    return result('preview', before=copy.deepcopy(before), after=copy.deepcopy(after),
        impact=impact or {'objects': [identity(after)], 'side_effects': [command], 'irreversible': False},
        request={'action': command, 'store': row['store'],
                 'target': identity(before) if isinstance(before, dict) else {},
                 'payload': copy.deepcopy(after if payload is None else payload)},
        recovery='恢复是新写入，需新预览确认', readback='另供本地观测，listing verify / product show', **fields)


def product_command(action, row, data):
    if action == 'list':
        visibility = one(row.get('visibility'), 'visibility')
        cat = one(row.get('category_id'), 'category_id')
        if 'products' not in data:
            return gap('product_snapshot_unavailable')
        return result(store=row['store'], **page([p for p in products(data) if p['store'] == row['store']
            and (not visibility or p.get('visibility') == visibility) and (not cat or p.get('category_id') == cat)], row))
    p, err = resolve(row, data)
    if err:
        return err
    ident = identity(p)
    if action == 'resolve':
        missing = ['missing_identifier:' + k for k in IDS if k not in p]
        return result('partial' if missing else 'ok', **ident, observed_at=p.get('observed_at'), missing_reasons=missing)
    if action == 'rename-offer':
        old = one(row.get('offer_id'), 'offer_id', True)
        new = one(row.get('new_offer_id'), 'new_offer_id', True)
        conflicts = [x for x in products(data) if x['store'] == row['store'] and x.get('offer_id') == new and x != p]
        return result('blocked' if conflicts else 'skipped' if old == new else 'preview',
            before=p, after={**p, 'offer_id': new}, executable=False,
            impact={'old_new_mapping': {old: new}, 'ledger_references': 'manual_review_required'},
            request={'action': 'product rename-offer', 'store': row['store'], 'executable': False,
                     'old_offer_id': old, 'new_offer_id': new},
            missing_reasons=['offer_id_conflict'] if conflicts else ['permission_preview_only'])
    if action == 'show':
        requested = csv(row.get('fields'), 'fields') or list(FIELDS)
        if set(requested) - set(FIELDS):
            raise ValueError('fields 仅支持 ' + ','.join(FIELDS))
        out, missing = {}, []
        for key in requested:
            if key == 'base':
                out[key] = {k: v for k, v in p.items() if k not in ('attrs', 'attributes', 'media', 'prices', 'stocks', 'model_info')}
            elif key == 'attrs':
                out[key] = attrs(p) if 'attrs' in p or 'attributes' in p else None
            elif key == 'description':
                top, fallback = p.get('description'), attribute(attrs(p), '4191')
                out[key] = {'top_level': top, 'attribute_4191': fallback,
                            'effective': top if top not in (None, '') else fallback,
                            'tags_23171': attribute(attrs(p), '23171')}
                if out[key]['effective'] is None:
                    missing.append('description_unavailable')
            else:
                out[key] = p.get('model_info' if key == 'model' else key)
            if out[key] is None or key in p.get('source_errors', {}):
                missing.append(key + ':' + str(p.get('source_errors', {}).get(key, 'unavailable')))
        return result('partial' if missing else 'ok', **ident, fields=out, observed_at=p.get('observed_at'),
                      category_id=p.get('category_id'), missing_reasons=missing,
                      material_rule='保留类目原属性，不跨类目猜测材质')
    value = p.get(action)
    if action == 'sellability' and row.get('warehouse_id'):
        value = p.get('sellability_by_warehouse', {}).get(one(row['warehouse_id'], 'warehouse_id', True))
    return result('ok' if value is not None else 'partial', **ident, **{action: value}, observed_at=p.get('observed_at'),
        reasons={k: p.get(k) for k in ('moderation', 'documents', 'price_quarantine', 'stocks', 'visibility')},
        missing_reasons=[] if value is not None else [action + '_unavailable'])


def measurements(obj, name):
    unit, keys = ('mm', ('length', 'width', 'height')) if name == 'dimensions' else ('g', ('value',))
    if not isinstance(obj, dict) or obj.get('unit') != unit:
        return ['missing_or_invalid_unit:' + name]
    errors = []
    for key in keys:
        v = obj.get(key)
        try:
            valid = not isinstance(v, bool) and isinstance(v, (str, int, float)) and math.isfinite(float(v)) and float(v) > 0
        except ValueError:
            valid = False
        if not valid:
            errors.append('invalid_positive_measure:' + name + '.' + key)
    return errors


def attribute_errors(values, s):
    errors = []
    if not isinstance(values, (dict, list)):
        raise ValueError('attrs 必须为 id->值 对象或平台属性列表')
    for a in s.get('attributes', []):
        value = attribute(values, a['id'])
        if a.get('required') and value in (None, '', []):
            errors.append('required_attribute:' + str(a['id']))
        if value is not None and a.get('values') is not None:
            allowed = {str(v['id']) for v in a['values']}
            for v in value if isinstance(value, list) else [value]:
                vid = v.get('dictionary_value_id') if isinstance(v, dict) else v
                if str(vid) not in allowed:
                    errors.append('foreign_dictionary_value:' + str(a['id']))
    return errors


def check_draft(draft, row, data):
    errors = []
    ids = {k: one(row.get(k, draft.get(k)), k, True) for k in ('category_id', 'type_id')}
    for k, v in ids.items():
        if k in draft and draft[k] != v:
            raise ValueError('draft.' + k + ' 与参数冲突')
    for k in ('offer_id', 'title', 'brand'):
        if not isinstance(draft.get(k), str) or not draft[k].strip():
            errors.append('missing_fact:' + k)
    if draft.get('offer_id'):
        one(draft['offer_id'], 'draft.offer_id', True)
        if any(p['store'] == row['store'] and p.get('offer_id') == draft['offer_id'] for p in products(data)):
            errors.append('duplicate_offer_id')
    for k in ('dimensions', 'weight'):
        errors += measurements(draft.get(k), k)
    if not isinstance(draft.get('source'), dict) or not draft['source'].get('facts'):
        errors.append('source_facts_unavailable')
    allowed = set(CONTENT) | {'offer_id', 'attributes', 'brand', 'category_id', 'type_id', 'source', 'evidence', 'assets', 'batch'}
    if set(draft) - allowed:
        errors.append('unsupported_or_side_effect_fields:' + ','.join(sorted(set(draft) - allowed)))
    s = schema(data, ids['category_id'], ids['type_id'])
    if s is None:
        errors.append('category_schema_unavailable')
    else:
        errors += attribute_errors(attrs(draft), s)
        if s.get('certificate_required') and not draft.get('evidence'):
            errors.append('qualification_evidence_unavailable')
    return errors, ids


def create_payload(draft, ids):
    return {k: copy.deepcopy(v) for k, v in {**draft, **ids}.items()
            if k in set(CONTENT) | {'attributes', 'offer_id', 'brand', 'category_id', 'type_id'}}


def listing_command(action, row, data):
    command = 'listing ' + action
    if action in ('prepare', 'validate', 'create', 'borrow'):
        draft = file(row.get('draft'), 'draft', True)
        for opt in ('assets', 'evidence'):
            if row.get(opt):
                draft[opt] = file(row[opt], opt, True)
        errors, ids = check_draft(draft, row, data)
        source = None
        if row.get('source_sku') or action == 'borrow':
            source_sku = one(row.get('source_sku'), 'source_sku', True)
            source, err = resolve({'store': row['store'], 'sku': source_sku}, data)
            if err:
                errors.append('source_product_unavailable')
        if action in ('prepare', 'validate'):
            return result('partial' if errors else 'ok', valid=not errors, draft=draft, schema=ids,
                          source_product=source, missing_reasons=errors, external_fetch=False)
        stage = one(row.get('stage'), 'stage', True)
        if stage not in ('single', 'canary', 'rest'):
            raise ValueError('stage 必须为 single / canary / rest')
        if stage == 'rest' and not any(g.get('store') == row['store'] and draft.get('batch')
            and g.get('batch') == draft['batch'] and g.get('verified') is True and g.get('evidence')
            for g in data.get('canary_verifications', [])):
            errors.append('canary_not_verified_for_batch')
        if errors:
            return gap('listing_preflight_failed', issues=errors, draft=draft)
        r = preview(command, {}, {**draft, **ids, 'store': row['store']}, row,
                    payload=create_payload(draft, ids), dependencies={'stage': stage, 'source_product': source},
                    task_id=None, task_note='预览不创建任务；受理任务号只能来自实际回执')
        r['request']['stage'] = stage
        if source:
            r['request']['source'] = identity(source)
            r['source_target_diff'] = {k: {'source': source.get(k), 'target': v} for k, v in draft.items() if source.get(k) != v}
        return r
    p, err = resolve(row, data)
    if err:
        return err
    if action == 'update':
        mode = one(row.get('mode'), 'mode', True)
        if mode not in ('attributes', 'full'):
            raise ValueError('mode 必须为 attributes / full')
        patch = file(row.get('patch'), 'patch', True)
        if not patch or set(patch) - (set(CONTENT) | {'attributes'}):
            raise ValueError('patch 为空或含非内容字段')
        if 'attrs' in patch and 'attributes' in patch:
            raise ValueError('attrs 与 attributes 不可并用')
        clears = csv(row.get('clear_fields'), 'clear_fields')
        if set(clears) - set(patch):
            raise ValueError('clear-fields 必须对应 patch 字段')
        for k, v in patch.items():
            if v in (None, '', [], {}) and k not in clears:
                raise ValueError('清空 ' + k + ' 必须显式 clear-fields')
        for k in ('title', 'description'):
            if k in patch and patch[k] is not None and not isinstance(patch[k], str):
                raise ValueError(k + ' 必须为字符串')
        base = file(row.get('base_snapshot'), 'base_snapshot')
        if base is not None and base != p:
            return gap('base_snapshot_drift', before=p, baseline=base)
        if mode == 'full' and base is None:
            raise ValueError('full 必须有完整 base-snapshot')
        after = copy.deepcopy(p)
        for k, v in patch.items():
            if k in ('attrs', 'attributes'):
                if not isinstance(v, dict) or not isinstance(attrs(p), dict):
                    raise ValueError('属性补丁与原属性必须为 id->值 对象')
                if any(x in (None, '', [], {}) for x in v.values()) and k not in clears:
                    raise ValueError('清空属性必须显式 clear-fields attrs/attributes')
                after['attrs'] = {**attrs(p), **v}
                after.pop('attributes', None)
            else:
                after[k] = v
        errors = []
        for k in ('dimensions', 'weight'):
            if k in patch and k not in clears:
                errors += measurements(after[k], k)
        if 'attrs' in patch or 'attributes' in patch:
            s = schema(data, p.get('category_id'), p.get('type_id'))
            errors += attribute_errors(after['attrs'], s) if s else ['category_schema_unavailable']
        if errors:
            return gap('content_preflight_failed', issues=errors)
        payload = {k: copy.deepcopy(after[k]) for k in CONTENT if k in after}
        return preview(command, p, after, row, payload=payload,
                       dependencies={'mode': mode, 'version': p.get('version'), 'observed_at': p.get('observed_at')})
    reason = one(row.get('reason'), 'reason', True)
    if action in ('archive', 'restore'):
        if p.get('visibility') is None:
            return gap('visibility_unavailable')
        visibility = 'archived' if action == 'archive' else 'visible'
        return preview(command, p, {**p, 'visibility': visibility}, row, payload={'visibility': visibility, 'reason': reason})
    new = one(row.get('new_offer_id'), 'new_offer_id', True)
    draft = file(row.get('draft'), 'draft', True)
    if draft.get('offer_id') != new:
        raise ValueError('draft.offer_id 必须与 new-offer-id 相同')
    errors, ids = check_draft(draft, row, data)
    if errors:
        return gap('relist_preflight_failed', issues=errors)
    return preview(command, {}, {**draft, **ids, 'store': row['store']}, row,
        payload={'operation': 'create_new_listing', 'reason': reason, 'listing': create_payload(draft, ids)},
        impact={'objects': [{'store': row['store'], 'offer_id': new}], 'old_product_unchanged': identity(p),
                'side_effects': ['create_new_listing'], 'irreversible': False},
        steps_not_executed=['archive old card requires separate approval', 'stock adjustment excluded'])


def variant_command(action, row, data):
    members = csv(row.get('members'), 'members')
    if not members:
        raise ValueError('members 必填，逗号分隔本店 SKU')
    items, errors = [], []
    for sku in members:
        p, err = resolve({'store': row['store'], 'sku': sku}, data)
        if err:
            errors.append({'sku': sku, 'error': err})
        else:
            items.append(p)
    if errors:
        return gap('member_resolution_failed', errors=errors)
    if action == 'inspect':
        missing = ['model_info_unavailable:' + p['sku'] for p in items if 'model_info' not in p]
        return result('partial' if missing else 'ok', members=[{**identity(p), 'model_info': p.get('model_info'),
            'category_id': p.get('category_id'), 'type_id': p.get('type_id'), 'brand': p.get('brand')} for p in items], missing_reasons=missing)
    if action == 'merge' and len(items) < 2:
        raise ValueError('merge 至少两个不同成员')
    if any(any(p.get(k) is None for k in ('category_id', 'type_id', 'brand', 'model_info')) for p in items):
        return gap('member_facts_incomplete')
    if any(len({p[k] for p in items}) != 1 for k in ('category_id', 'type_id', 'brand')):
        return gap('incompatible_category_type_or_brand')
    s = schema(data, items[0]['category_id'], items[0]['type_id'])
    rule = s.get('variant_rule') if s else None
    if not isinstance(rule, dict):
        return gap('category_variant_rule_unavailable')
    aspect = one(row.get('aspect'), 'aspect', True)
    if aspect not in rule.get('aspects', []):
        return gap('aspect_not_applicable_to_category')
    if str(rule.get('attribute_id')) == '9048' and not rule.get('attribute_9048_applicable'):
        return gap('attribute_9048_not_applicable')
    vals = [p.get('variant_values', {}).get(aspect) for p in items]
    if any(v is None for v in vals) or (action == 'merge' and len({json.dumps(v, sort_keys=True) for v in vals}) != len(vals)):
        return gap('missing_or_duplicate_distinguishing_values')
    target = one(row.get('target_model'), 'target_model', action == 'merge')
    model_ids = {p['model_info'].get('model_id') for p in items} | ({target} if target else set())
    extras = [p for p in products(data) if p['store'] == row['store'] and p.get('sku') not in members
              and p.get('model_info', {}).get('model_id') in model_ids - {None}]
    if extras:
        return gap('model_scope_not_fully_enumerated', additional_members=[identity(p) for p in extras])
    if data.get('products_complete') is not True:
        return gap('complete_store_product_snapshot_required')
    after = [{**identity(p), 'model_id': target if action == 'merge' else None, 'aspect': aspect, 'value': v} for p, v in zip(items, vals)]
    return preview('variant ' + action, items, after, row,
        payload={'members': after, 'group_value': one(row.get('group_value'), 'group_value')},
        impact={'objects': [identity(p) for p in items], 'side_effects': ['variant ' + action], 'irreversible': False},
        dependencies={'variant_rule': rule}, member_readback='逐成员 model_info，受理不等于生效')


def extract_plans(obj):
    if 'after' in obj and 'request' in obj:
        return [obj]
    return [p for key in ('items', 'plans') for item in obj.get(key, []) if isinstance(item, dict) for p in extract_plans(item)]


def diff(expected, actual, path=''):
    changes, normalized = [], []
    if isinstance(expected, dict):
        for k, v in expected.items():
            c, n = diff(v, actual.get(k) if isinstance(actual, dict) else None, f'{path}.{k}' if path else k)
            changes += c
            normalized += n
    elif expected != actual:
        entry = {'field': path, 'expected': expected, 'actual': actual}
        normalize = lambda s: ' '.join(unicodedata.normalize('NFC', s).split())
        if path == 'title' and isinstance(expected, str) and isinstance(actual, str) and normalize(expected) == normalize(actual):
            normalized.append({**entry, 'proof': 'Unicode NFC + whitespace collapse only'})
        else:
            changes.append(entry)
    return changes, normalized


def time(value):
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            raise ValueError()
        return dt
    except (AttributeError, ValueError):
        raise ValueError('observed_at 必须为带时区 RFC3339') from None


def verification(action, row, data):
    timeout = integer(row.get('timeout'), 'timeout', 180, 0, 86400)
    interval = integer(row.get('interval'), 'interval', 10, 1, 3600)
    task_id = one(row.get('task_id'), 'task_id')
    plan = file(row.get('plan'), 'plan')
    if task_id is None and plan is None:
        raise ValueError('必须指定 task-id 或 plan')
    expected = file(row.get('expected'), 'expected')
    baseline = file(row.get('baseline'), 'baseline')
    ids = {k: one(row[k], k, True) for k in IDS if row.get(k) is not None}
    chosen = []
    for p in extract_plans(plan) if plan else []:
        req, after = p['request'], p['after']
        target = {**req.get('target', {}), **(after if isinstance(after, dict) else {})}
        if req.get('store') == row['store'] and all(target.get(k) == v for k, v in ids.items()):
            chosen.append(p)
    if plan and not chosen:
        return gap('plan_target_not_found_or_store_mismatch')
    if expected is not None:
        return verify_one(task_id, expected, baseline, row, data, timeout, interval)
    if chosen:
        outputs = []
        for p in chosen:
            req = p['request']
            payload = req.get('payload', {})
            if not isinstance(p['after'], dict) or not isinstance(payload, dict):
                return gap('variant_plan_requires_member_expected_snapshots')
            # Verify only fields requested, not stale version/observation metadata.
            target = identity(p['after'])
            if req.get('action') == 'listing relist':
                payload = payload.get('listing', {})
            relevant = {k: v for k, v in payload.items() if k in set(CONTENT) | {'attributes', 'offer_id', 'brand', 'category_id', 'type_id', 'visibility'}}
            outputs.append(verify_one(task_id, {**target, **relevant}, baseline if baseline is not None else p.get('before'), row, data, timeout, interval))
        if len(outputs) == 1:
            return outputs[0]
        states = [o['status'] for o in outputs]
        return result(next((s for s in ('blocked', 'pending', 'failed', 'partial') if s in states), 'ok'), items=outputs)
    return verify_one(task_id, None, baseline, row, data, timeout, interval)


def verify_one(task_id, expected, baseline, row, data, timeout, interval):
    ids = {k: row[k] for k in IDS if row.get(k) is not None}
    if expected:
        for k in IDS:
            if k in expected:
                if k in ids and ids[k] != expected[k]:
                    raise ValueError('expected 与行标识冲突')
                ids[k] = one(expected[k], 'expected.' + k, True)
        if expected.get('store', row['store']) != row['store']:
            return gap('expected_store_mismatch')
    entries = [{**item, 'task_id': task['task_id']} for task in data.get('listing_tasks', [])
        if task.get('store') == row['store'] and (not task_id or task.get('task_id') == task_id)
        for item in task.get('items', []) if all(item.get(k) == v for k, v in ids.items())]
    if len(entries) > 1:
        return gap('ambiguous_task_item', identifiers=ids)
    receipt = entries[0] if entries else None
    if not ids and receipt:
        ids = {k: receipt[k] for k in IDS if k in receipt}
    if not ids:
        return gap('task_item_identity_required')
    observations = []
    for r in data.get('listing_observations', []):
        if r.get('store') != row['store'] or any(r.get(k) != v for k, v in ids.items()) or (task_id and r.get('task_id') != task_id):
            continue
        elapsed = r.get('elapsed_seconds', 0)
        if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)) or not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError('elapsed_seconds 必须是非负有限秒数')
        if elapsed <= timeout:
            time(r.get('observed_at'))
            observations.append(r)
    observations.sort(key=lambda r: (time(r['observed_at']), r.get('elapsed_seconds', 0)))
    last = observations[-1] if observations else {}
    actual = last.get('actual')
    state = receipt.get('state', 'unknown') if receipt else 'unknown'
    common = dict(store=row['store'], identifiers=ids, task_id=task_id or (receipt or {}).get('task_id'),
        receipt=receipt, acceptance_state=state, observed_at=last.get('observed_at'), baseline=baseline,
        expected=expected, actual=actual, polling={'kind': 'bounded_local_replay', 'timeout_seconds': timeout,
        'interval_seconds': interval, 'observations_examined': len(observations), 'network_requests': 0})
    if state in ('failed', 'rejected'):
        return result('failed', **common, effect_state='rejected', missing_reasons=['platform_rejection_in_fixture'])
    if expected is None or actual is None:
        return result('pending', **common, effect_state=state if expected is None else 'unknown',
                      missing_reasons=['expected_snapshot_unavailable' if expected is None else 'readback_unavailable'])
    changes, normalized = diff(expected, actual)
    if not changes:
        return result('ok', **common, effect_state='normalized' if normalized else 'effective', differences=[], normalizations=normalized)
    # Delay is evidenced only by pending receipt or old business values, not by timeout alone.
    base_fields = {k: baseline[k] for k in expected if k in baseline} if isinstance(baseline, dict) else None
    unchanged = base_fields is not None and bool(base_fields) and not diff(base_fields, actual)[0]
    pending = state in ('accepted', 'reviewing', 'pending') or unchanged
    return result('pending' if pending else 'partial', **common,
        effect_state='pending_effect' if pending else 'actual_difference', differences=changes, normalizations=normalized,
        missing_reasons=['timeout_is_not_failure' if pending else 'actual_difference'])


def handle(command, options, row, data):
    if command not in COMMANDS:
        raise ValueError('未注册 catalog 命令')
    if not all(isinstance(v, dict) for v in (options, row, data)):
        raise ValueError('options / row / data 必须为对象')
    row = {**options, **row}
    if row.get('apply') and COMMANDS[command]['mode'] != 'W':
        raise ValueError('R/P 命令禁止 apply')
    domain, action = command.split()
    if domain != 'category':
        one(row.get('store'), 'store', True)
    if domain == 'product':
        return product_command(action, row, data)
    if domain == 'category':
        return category_command(action, row, data)
    if domain == 'variant':
        return variant_command(action, row, data)
    if action in ('status', 'verify', 'diff'):
        return verification(action, row, data)
    return listing_command(action, row, data)
