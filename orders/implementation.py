"""Python 3.12, standard library only; never opens a network transport."""
from __future__ import annotations
import copy
import hashlib
import json
from datetime import datetime, timedelta, date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

COMMANDS = {}

def register(domain, verbs, ident, mode, opts, example):
    for verb in verbs.split():
        COMMANDS[f'{domain} {verb}'] = dict(id=ident, mode=mode,
            help=f'{ident} {mode} 本地快照；不联网。{example}；参数见 orders/README.md',
            options=opts.split())

COMMON = 'store sku offer-id product-id limit max-pages cursor from to tz as-of'
register('order', 'list show unfulfilled export', 'G01', 'R', COMMON+' scheme posting status date-field', '--store demo --scheme fbs --posting P1')
for _command in ('order list', 'order export'):
    COMMANDS[_command]['options'] += ['archive-kind', 'snapshot']
    COMMANDS[_command]['help'] += '；旧 Agent 离线回放 --store demo --archive-kind posting-detail --snapshot raw.json（见 orders/POSTING_ARCHIVE.md）'
COMMANDS['order export']['options'] += ['archive-store', 'basis', 'pad-days', 'statement']
COMMANDS['order export']['help'] += '；离线双源窗口 --archive-kind posting-window --archive-store demo --snapshot FBO.json --basis FBS.json --from 2026-01-01 --to 2026-01-02 --tz UTC --pad-days 2；见 orders/POSTING_WINDOW.md'
register('return', 'list reconcile', 'G02', 'R', COMMON+' posting return-id reason', '--store demo --posting P1')
register('return', 'rates', 'G03', 'R', COMMON+' cohort settle-days settle-source scheme', '--store demo --cohort C1 --settle-days 14 --as-of 2026-12-27T00:00:00Z')
register('case', 'list show deadlines', 'G04', 'R', COMMON+' kind case-id posting', '--store demo --kind review --case-id C1')
register('case', 'draft preview', 'G05', 'P', COMMON+' case-id action evidence kind text', '--store demo --case-id C1 --action reply --evidence evidence.json')
register('order', 'preview', 'G05', 'P', COMMON+' posting action scheme', '--store demo --posting P1 --action cancel')
register('certificate', 'coverage status', 'K01', 'R', COMMON+' hs-code material certificate-id evidence', '--store demo --hs-code 9503 --material plastic')
register('certificate', 'preview', 'K01', 'P', COMMON+' hs-code material certificate-id evidence action', '--store demo --hs-code 9503 --material plastic --action bind')
register('purchase', 'snapshot compare reconcile', 'K02', 'R', COMMON+' source batch actual', '--store demo --source ledger --batch B1')
register('erp', 'lookup reconcile', 'K04', 'R', COMMON+' owner-sku-code batch items merchant-id', '--store demo --owner-sku-code 001')
register('erp', 'upload', 'K05', 'W', COMMON+' file merchant-id', '--store demo --file sample.txt')
register('erp', 'create', 'K05', 'W', COMMON+' draft merchant-id', '--store demo --draft draft.json')
register('erp', 'submit', 'K05', 'W', COMMON+' erp-id merchant-id', '--store demo --erp-id E1')
register('erp', 'reject edit resubmit', 'K06', 'W', COMMON+' erp-id reason specification merchant-id', '--store demo --erp-id E1 --reason correction')
register('erp', 'inbound-draft', 'K07', 'W', COMMON+' inbound-plan plan batch remark merchant-id', '--store demo --inbound-plan inbound.json --batch B1 --remark batch-B1；apply 时 --plan 仅为安全计划')

SENSITIVE = {'buyer', 'buyer_name', 'buyer_id', 'buyer_address', 'address', 'phone', 'email', 'customer', 'customer_name', 'message', 'text', 'token', 'password', 'credentials', 'secret', 'authorization', 'reply', 'buyer_text'}

def clean(value):
    if isinstance(value, dict):
        return {k: ('[REDACTED]' if k.lower() in SENSITIVE else clean(v)) for k,v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def scalar(o, key, required=False):
    v = o.get(key)
    if isinstance(v, (list, dict, bool)) or (v is not None and not isinstance(v, str)):
        raise ValueError(f'{key}: 必须为单个字符串（保留前导零）')
    if required and (v is None or not v.strip()):
        raise ValueError(f'缺少 {key}')
    return v


def integer(v, name, minimum=0):
    if isinstance(v, bool) or not isinstance(v, (str, int)) or not str(v).isdigit():
        raise ValueError(f'{name}: 必须为整数')
    n = int(v)
    if n < minimum:
        raise ValueError(f'{name}: 必须 >= {minimum}')
    return n


def stamp(v):
    if not isinstance(v, str):
        raise ValueError('时间必须为带时区 RFC3339 字符串')
    try:
        t = datetime.fromisoformat(v.replace('Z', '+00:00'))
    except ValueError as e:
        raise ValueError('无效 RFC3339 时间') from e
    if t.tzinfo is None:
        raise ValueError('时间必须包含时区')
    return t


def file_json(o, key, required=True):
    name = scalar(o, key, required)
    if name is None:
        return None
    p = Path(name)
    if p.is_symlink() or not p.is_file():
        raise ValueError(f'{key}: 必须为本地普通 JSON 文件')
    try:
        return json.loads(p.read_text(encoding='utf-8'), parse_float=str)
    except (OSError, UnicodeError, ValueError) as e:
        raise ValueError(f'{key}: 无法读取 JSON') from e


def envelope(data, key, o):
    """Missing completeness and observation are deliberately not inferred."""
    src = data.get(key)
    gaps = []
    if src is None:
        return [], {'source': f'fixture:{key}', 'complete': False, 'observed_at': None}, ['source_unavailable']
    if not isinstance(src, dict) or not isinstance(src.get('records'), list):
        raise ValueError(f'data.{key} 必须含 records 列表的快照对象')
    if any(not isinstance(r, dict) for r in src['records']):
        raise ValueError(f'data.{key}.records 必须为对象列表')
    meta = {'source': f'fixture:{key}', 'source_label': src.get('source'),
            'complete': src.get('complete') is True, 'observed_at': src.get('observed_at'),
            'platform_verified': False, 'origin': 'local_snapshot'}
    if not meta['complete']:
        gaps.append('pages_incomplete')
    if not meta['observed_at']:
        gaps.append('observation_unknown')
    cutoff = stamp(o['as_of']) if o.get('as_of') else None
    rows = []
    for r in src['records']:
        observed = r.get('observed_at', meta['observed_at'])
        if cutoff and (not observed or stamp(observed) > cutoff):
            gaps.append('history_unavailable')
            continue
        rows.append(copy.deepcopy(r))
    if cutoff and meta['observed_at'] and stamp(meta['observed_at']) > cutoff:
        meta['complete'] = False
        gaps.append('history_unavailable')
    return rows, meta, sorted(set(gaps))


def result(meta, gaps, **kw):
    return dict(status='partial' if gaps else 'ok', source=meta,
                missing_reasons=sorted(set(gaps)), **clean(kw))


def blocked(reason, **kw):
    return dict(status='blocked', missing_reasons=[reason], **clean(kw))


def selected(records, o, keys=()):
    fields = ('store', 'sku', 'offer_id', 'product_id') + tuple(keys)
    return [r for r in records if all(o.get(k) is None or r.get(k) == o[k] for k in fields)]


def unique(records, keys):
    seen, out, gaps = {}, [], []
    for r in records:
        key = tuple(r.get(k) for k in keys)
        if any(v is None for v in key):
            gaps.append('identity_incomplete')
            out.append(r)
        elif key not in seen:
            seen[key] = r
            out.append(r)
        elif seen[key] != r:
            gaps.append('conflicting_duplicate')
    return out, gaps


def window(records, o, *, allow_in_process=False):
    field = o.get('date_field', 'created_at')
    allowed = {'created_at', 'shipped_at', 'delivered_at', 'cancelled_at'}
    if allow_in_process:
        allowed.add('in_process_at')
    if field not in allowed:
        raise ValueError('date_field 不支持')
    if bool(o.get('from')) != bool(o.get('to')):
        raise ValueError('from/to 必须同时提供')
    w = {'date_field': field}
    if not o.get('from'):
        return records, w, []
    if not o.get('tz'):
        raise ValueError('日期窗口必须提供 tz')
    try:
        zone = ZoneInfo(o['tz'])
        start = datetime.combine(date.fromisoformat(o['from']), datetime.min.time(), zone)
        end = datetime.combine(date.fromisoformat(o['to']) + timedelta(days=1), datetime.min.time(), zone)
    except (ValueError, KeyError) as e:
        raise ValueError('日期或时区无效') from e
    if end <= start:
        raise ValueError('日期倒置')
    w.update(start_inclusive=start.isoformat(), end_exclusive=end.isoformat(), tz=o['tz'])
    out, gaps = [], []
    for r in records:
        if not r.get(field):
            gaps.append('date_field_missing')
        elif start <= stamp(r[field]) < end:
            out.append(r)
    return out, w, gaps


def page(records, o):
    limit = integer(o.get('limit', '100'), 'limit', 1)
    pages = integer(o.get('max_pages', '1'), 'max_pages', 1)
    offset = integer(o.get('cursor', '0'), 'cursor')
    count = limit * pages
    items = records[offset:offset+count]
    end = offset+len(items)
    more = end < len(records)
    return items, dict(pages_fetched=(len(items)+limit-1)//limit, total_basis='local_snapshot',
                      local_total=len(records), next_cursor=str(end) if more else None,
                      truncation_reason='max_pages' if more else None), ['local_truncated'] if more else []


def orders(verb, o, data):
    scheme = scalar(o, 'scheme', True)
    if scheme not in {'fbo', 'fbs'}:
        raise ValueError('scheme 仅 fbo/fbs')
    if verb == 'show':
        scalar(o, 'posting', True)
    rows, meta, gaps = envelope(data, 'orders', o)
    rows = selected(rows, o, ('scheme', 'posting', 'status'))
    rows, w, g = window(rows, o, allow_in_process=verb in {'list', 'export'}); gaps += g
    if verb == 'unfulfilled':
        rows = [r for r in rows if r.get('status') in {'awaiting_packaging', 'awaiting_deliver', 'unfulfilled'}]
    rows, g = unique(rows, ('store', 'scheme', 'posting')); gaps += g
    if verb == 'show' and not rows:
        gaps.append('posting_not_found')
    for r in rows:
        if not isinstance(r.get('items'), list) or any('quantity' not in i for i in r.get('items', [])):
            gaps.append('item_quantities_unknown')
        if not r.get('promised_at'):
            gaps.append('deadline_unknown')
    rows, paging, g = page(rows, o); gaps += g
    return result(meta, gaps, records=rows, window=w, pagination=paging, buyer_data='redacted')


def returns(verb, o, data):
    rows, meta, gaps = envelope(data, 'returns', o)
    rows = selected(rows, o, ('posting', 'return_id', 'reason'))
    rows, g = unique(rows, ('store', 'return_id', 'posting', 'line_id', 'sku')); gaps += g
    allowed = {'pre_shipping_cancel', 'delivery_failed', 'refused', 'uncollected', 'post_delivery_return'}
    for r in rows:
        if r.get('category') not in allowed:
            gaps.append('return_category_unknown')
    if verb == 'reconcile':
        for r in rows:
            r['reconciliation'] = {k: {'value': r.get(k), 'known': k in r} for k in
                ('refund', 'logistics', 'received_quantity', 'resalable_quantity', 'reversal')}
            if any(k not in r for k in ('refund', 'logistics', 'received_quantity', 'resalable_quantity', 'reversal')):
                gaps.append('reconciliation_incomplete')
    rows, paging, g = page(rows, o); gaps += g
    return result(meta, gaps, records=rows, pagination=paging)


def rates(o, data):
    """Denominators are posting and line based, never fee-event based."""
    cohort = scalar(o, 'cohort', True)
    cutoff = stamp(scalar(o, 'as_of', True))
    if bool(o.get('settle_days') is not None) == bool(o.get('settle_source')):
        raise ValueError('settle_days 和 settle_source 必须且只能提供一个')
    days = integer(o['settle_days'], 'settle_days') if 'settle_days' in o else None
    settle_source = scalar(o, 'settle_source')
    posts, pm, pg = envelope(data, 'orders', o)
    ret, rm, rg = envelope(data, 'returns', o)
    posts = selected(posts, {k:v for k,v in o.items() if k not in ('sku','offer_id','product_id')}, ('scheme',))
    posts = [p for p in posts if p.get('cohort') == cohort]
    posts, g = unique(posts, ('store','scheme','posting')); pg += g
    ret = selected(ret, {k:v for k,v in o.items() if k not in ('sku','offer_id','product_id')})
    ret, g = unique(ret, ('store','return_id','posting','line_id','sku')); rg += g
    groups = {}
    global_gaps = pg + rg
    unknown_lines = []
    for p in posts:
        if not isinstance(p.get('items'), list) or not p['items']:
            global_gaps.append('posting_items_unknown'); continue
        # Event dates as well as observation dates must be at/before cutoff.
        if not p.get('created_at') or stamp(p['created_at']) > cutoff:
            global_gaps.append('cohort_date_unknown_or_future'); continue
        items, ig = unique(p['items'], ('line_id','sku')); global_gaps += ig
        for line in items:
            if any(o.get(k) is not None and line.get(k) != o[k] for k in ('sku','offer_id','product_id')):
                continue
            sku = line.get('sku')
            if not sku or not line.get('line_id'):
                unknown_lines.append({'posting':p.get('posting'), 'line_id':line.get('line_id')}); continue
            key = (p.get('store'), sku)
            z = groups.setdefault(key, dict(eligible=set(), cancelled=set(), delivered=set(), returned=set(),
                delivered_quantity=0, returned_quantity=0, missing=[], known_lines=[]))
            pk = (p.get('scheme'), p.get('posting'))
            eligible = p.get('eligible')
            if eligible is True:
                z['eligible'].add(pk)
                if p.get('cancelled_at') and stamp(p['cancelled_at']) <= cutoff:
                    z['cancelled'].add(pk)
            elif eligible is not False:
                z['missing'].append('eligibility_unknown')
            delivered = p.get('delivered_at') and stamp(p['delivered_at']) <= cutoff
            if not delivered:
                if not p.get('cancelled_at'):
                    z['missing'].append('not_delivered_at_cutoff')
                continue
            z['delivered'].add(pk)
            mature = (stamp(p['delivered_at']) + timedelta(days=days) <= cutoff) if days is not None else (
                p.get('settlement_source') == settle_source and p.get('settled_at') is not None and stamp(p['settled_at']) <= cutoff)
            if not mature:
                z['missing'].append('cohort_immature')
            q = line.get('quantity')
            try:
                q = integer(q, 'quantity', 1)
            except ValueError:
                q = None; z['missing'].append('delivered_quantity_unknown')
            if q is not None:
                z['delivered_quantity'] += q
            rr = [r for r in ret if r.get('store') == p.get('store') and r.get('posting') == p.get('posting') and
                  r.get('line_id') == line['line_id'] and r.get('sku') == sku and r.get('category') == 'post_delivery_return']
            received = 0
            for r in rr:
                if not r.get('received_at'):
                    z['missing'].append('return_receipt_unknown'); continue
                if stamp(r['received_at']) > cutoff:
                    continue
                try:
                    n = integer(r.get('received_quantity'), 'received_quantity')
                except ValueError:
                    z['missing'].append('returned_quantity_unknown'); continue
                received += n
                if n:
                    z['returned'].add(pk)
            if q is not None and received > q:
                z['missing'].append('returned_quantity_exceeds_delivered')
            z['returned_quantity'] += received
            z['known_lines'].append({'posting':p.get('posting'), 'line_id':line['line_id'],
                                     'delivered_quantity':q, 'received_quantity':received, 'mature':bool(mature)})
    out = []
    for (store, sku), z in sorted(groups.items()):
        gaps = sorted(set(global_gaps+z['missing']+(['line_identity_unknown'] if unknown_lines else [])))
        counts = dict(eligible_postings=len(z['eligible']), cancelled_postings=len(z['cancelled']),
                      delivered_postings=len(z['delivered']), returned_delivered_postings=len(z['returned']),
                      delivered_quantity=z['delivered_quantity'], actually_returned_quantity=z['returned_quantity'])
        def ratio(n,d):
            return str(Decimal(n)/Decimal(d)) if d and not gaps else None
        computed = {'cancellation_rate':ratio(counts['cancelled_postings'],counts['eligible_postings']),
                    'posting_return_rate':ratio(counts['returned_delivered_postings'],counts['delivered_postings']),
                    'unit_return_rate':ratio(counts['actually_returned_quantity'],counts['delivered_quantity'])}
        if not counts['eligible_postings'] or not counts['delivered_postings'] or not counts['delivered_quantity']:
            gaps.append('zero_denominator')
        out.append(dict(store=store, sku=sku, counts=counts, rates=computed, rate_unit='fraction',
                        missing_reasons=sorted(set(gaps)), coverage=z['known_lines']))
    gaps = global_gaps + [g for x in out for g in x['missing_reasons']]
    if not out:
        gaps.append('cohort_unavailable')
    if unknown_lines:
        gaps.append('line_identity_unknown')
    return result({'orders':pm,'returns':rm}, gaps, cohort=cohort, as_of=o['as_of'],
                  settlement={'days':days,'source':settle_source}, groups=out, unknown_lines=unknown_lines,
                  formula='cancelled/eligible postings; returned delivered/delivered postings; received/delivered units')


def cases(verb, o, data):
    if verb in {'draft','preview','show'}:
        scalar(o, 'case_id', True)
    if verb not in {'draft','preview'}:
        kind = scalar(o, 'kind', True)
        if kind not in {'review','question','chat','return','notification'}:
            raise ValueError('kind 无效')
    rows, meta, gaps = envelope(data, 'cases', o)
    rows = selected(rows, o, ('kind','case_id','posting'))
    for r in rows:
        if not r.get('deadline') or not r.get('tz'):
            gaps.append('deadline_manual_verification')
        if not r.get('owner'):
            gaps.append('owner_unknown')
        if r.get('shared') and not r.get('sku'):
            gaps.append('shared_case_not_attributed')
    if verb in {'draft','preview'}:
        action = scalar(o, 'action', True)
        from .case_intents import response_evidence
        evidence, reply_draft = response_evidence(file_json(o, 'evidence'))
        if len(rows) != 1:
            return blocked('case_not_unique', source=meta)
        if reply_draft is None:
            gaps.append('response_points_missing')
        return dict(status='preview', before=clean(rows[0]),
                    after={'local_task':action,'reply_draft':reply_draft,'review_required':True},
                    impact={'external_effects':[], 'execution_allowed':False},
                    request={'type':'local_case_task','store':o['store'],'case_id':o['case_id'],'action':action},
                    evidence=clean(evidence), source=meta, missing_reasons=gaps,
                    next_step='仅本地草稿；禁止发送、退款、补发、申诉及回补库存')
    if verb == 'show' and not rows:
        gaps.append('case_not_found')
    rows, paging, g = page(rows, o); gaps += g
    return result(meta, gaps, records=rows, pagination=paging)


def certificate(verb, o, data):
    hs = scalar(o, 'hs_code', True); material = scalar(o, 'material', True)
    rows, meta, gaps = envelope(data, 'certificates', o)
    rows = selected(rows, o, ('certificate_id',))
    checks = []
    cutoff = stamp(o['as_of']) if o.get('as_of') else (stamp(meta['observed_at']) if meta['observed_at'] else None)
    for r in rows:
        covered = hs in r.get('hs_codes', []) and material in r.get('materials', [])
        valid = None
        if cutoff and r.get('valid_from') and r.get('valid_to'):
            valid = date.fromisoformat(r['valid_from']) <= cutoff.date() <= date.fromisoformat(r['valid_to'])
        else:
            gaps.append('validity_unknown')
        checks.append(dict(certificate=clean(r), scope_matches=covered, valid=valid,
                           bound=r.get('bound'), platform_status=r.get('platform_status')))
        if r.get('platform_status') is None or r.get('bound') is None:
            gaps.append('binding_or_review_unknown')
    if not rows:
        gaps.append('certificate_not_found')
    if verb == 'preview':
        action = scalar(o, 'action', True)
        if action not in {'create','bind'}:
            raise ValueError('certificate action 仅 create/bind')
        evidence = file_json(o, 'evidence', False)
        if not evidence:
            gaps.append('product_facts_evidence_missing')
        if any(c['bound'] for c in checks):
            return dict(status='skipped', source=meta, missing_reasons=gaps,
                        reason='already_bound_do_not_recreate', checks=checks)
        return dict(status='preview', source=meta, before=checks,
                    after={'action':action,'hs_code':hs,'material':material},
                    impact={'execution_allowed':False,'external_effects':[]},
                    request={'type':'local_certificate_task','store':o['store'],'action':action,'hs_code':hs,'material':material},
                    evidence=clean(evidence), missing_reasons=gaps)
    return result(meta, gaps, checks=checks, assessed_at=cutoff.isoformat() if cutoff else None)


def money(v):
    if isinstance(v, (float, bool)) or v is None:
        raise ValueError('金额须为十进制字符串，不能为浮点')
    try:
        x = Decimal(v)
    except (InvalidOperation, TypeError) as e:
        raise ValueError('无效金额') from e
    if not x.is_finite():
        raise ValueError('金额必须有限')
    return x


def purchase(verb, o, data):
    scalar(o,'source',True); scalar(o,'batch',True)
    rows, meta, gaps = envelope(data, 'purchases', o)
    rows = selected(rows, o, ('source','batch'))
    rows, g = unique(rows, ('store','source','batch','owner_sku_code','specification')); gaps += g
    actual = file_json(o, 'actual', False)
    if actual is not None and (not isinstance(actual, list) or any(not isinstance(x,dict) for x in actual)):
        raise ValueError('actual 必须为采购行对象列表')
    actual_map = {}
    if actual is not None:
        for a in actual:
            k = tuple(a.get(x) for x in ('store','source','batch','owner_sku_code','specification'))
            if None in k or k in actual_map:
                raise ValueError('actual 标识不完整或重复')
            actual_map[k] = a
    out = []
    for r in rows:
        k = tuple(r.get(x) for x in ('store','source','batch','owner_sku_code','specification'))
        a = actual_map.pop(k, None) if actual is not None else r.get('actual')
        item = {'plan':r, 'actual':a, 'differences':{}}
        if verb != 'snapshot':
            if not isinstance(a,dict):
                gaps.append('actual_row_unknown')
            else:
                if a.get('currency') != r.get('currency') or not r.get('currency'):
                    gaps.append('currency_mismatch_or_unknown')
                else:
                    for key in ('quantity','unit_price','freight'):
                        if r.get(key) is None or a.get(key) is None:
                            gaps.append(key+'_unknown')
                        else:
                            item['differences'][key] = str(money(a[key])-money(r[key]))
        out.append(item)
    for a in actual_map.values():
        out.append({'plan':None,'actual':a,'differences':{}}); gaps.append('plan_row_unknown')
    if not rows:
        gaps.append('purchase_batch_unknown')
    out, paging, g = page(out, o); gaps += g
    return result(meta,gaps,records=out,pagination=paging, writes_performed=0)


def erp_context(o, data):
    ctx = data.get('erp_adapter')
    if not isinstance(ctx,dict):
        return None, 'external_adapter_unavailable'
    if ctx.get('enabled') is not True:
        return ctx, 'external_adapter_disabled'
    if ctx.get('read_allowed') is not True:
        return ctx, 'external_adapter_read_permission_missing'
    if ctx.get('store') != o['store'] or not ctx.get('merchant_id'):
        return ctx, 'merchant_ownership_unknown'
    if o.get('merchant_id') and o['merchant_id'] != ctx['merchant_id']:
        return ctx, 'cross_merchant'
    return ctx, None


def inbound_plan_option(o):
    """Never read the safety --plan as business input during apply."""
    inbound = scalar(o, 'inbound_plan')
    legacy = scalar(o, 'plan')
    if o.get('apply'):
        if not inbound or not inbound.strip():
            raise ValueError('apply 必须提供 inbound_plan；plan 仅为安全计划')
        return 'inbound_plan'
    if inbound is not None and legacy is not None:
        raise ValueError('预览 inbound_plan 与兼容 plan 不可同时提供')
    key = 'inbound_plan' if inbound is not None else 'plan'
    scalar(o, key, True)
    return key


def inbound_details_complete(record):
    """Unknown detail rows cannot establish absence of a duplicate inbound."""
    items = record.get('items')
    if (not isinstance(items, list) or not items or
            record.get('items_complete') is False or record.get('details_complete') is False):
        return False
    for item in items:
        if not isinstance(item, dict):
            return False
        try:
            for key in ('erp_id', 'owner_sku_code', 'specification'):
                scalar(item, key, True)
            integer(item.get('quantity'), 'quantity', 1)
        except ValueError:
            return False
    return True


def erp_preview(verb, o, data):
    ctx, error = erp_context(o,data)
    if error:
        return blocked(error)
    records, meta, gaps = envelope(data, 'erp_products', o)
    merchant = ctx['merchant_id']
    # A complete merchant/store-scoped read snapshot is mandatory even for upload.
    if gaps or any(r.get('merchant_id') != merchant or r.get('store') != o['store'] for r in records):
        return blocked('erp_precheck_incomplete_or_cross_merchant', source=meta, details=gaps)
    _, dup = unique(records, ('store','merchant_id','owner_sku_code'))
    ids = [r.get('erp_id') for r in records]
    codes = [r.get('owner_sku_code') for r in records]
    if dup or len(ids)!=len(set(ids)) or None in ids or len(codes)!=len(set(codes)):
        return blocked('erp_duplicate_identity', source=meta)
    before, after, payload = None, None, None
    target = None
    if verb in {'submit','reject','edit','resubmit'}:
        erp_id = scalar(o,'erp_id',True)
        matches = [r for r in records if r.get('erp_id') == erp_id]
        if len(matches) != 1:
            return blocked('erp_target_not_unique', source=meta)
        target = matches[0]; before = copy.deepcopy(target); after = copy.deepcopy(target)
        status = target.get('approval_status')
        if verb in {'submit','resubmit'}:
            allowed = {'draft'} if verb == 'submit' else {'rejected'}
            if status not in allowed:
                return blocked('invalid_approval_transition', current_status=status)
            if not target.get('specification'):
                return blocked('specification_unknown')
            after['approval_status'] = 'pending'
            payload = {'erp_id':erp_id,'approval_status':'pending'}
        elif verb == 'reject':
            reason = scalar(o,'reason',True)
            if status != 'pending':
                return blocked('reject_requires_pending')
            after['approval_status'] = 'rejected'
            payload = {'erp_id':erp_id,'reason':reason,'approval_status':'rejected'}
        elif verb == 'edit':
            spec = scalar(o,'specification',True)
            if status not in {'draft','rejected'}:
                return blocked('pending_or_approved_cannot_edit_no_automatic_reject')
            if spec == target.get('specification'):
                return dict(status='skipped',reason='no_change',source=meta)
            after['specification'] = spec
            payload = {'erp_id':erp_id,'specification':spec}
    elif verb == 'upload':
        name = scalar(o,'file',True); path = Path(name)
        if path.is_symlink() or not path.is_file():
            raise ValueError('file 必须为本地普通文件')
        try:
            blob = path.read_bytes()
        except OSError as e:
            raise ValueError('无法读取 file') from e
        digest = hashlib.sha256(blob).hexdigest()
        uploads, um, ug = envelope(data,'erp_uploads',o)
        if ug or any(u.get('store') != o['store'] or u.get('merchant_id') != merchant for u in uploads):
            return blocked('upload_dedup_incomplete',source=um)
        existing = [u for u in uploads if u.get('sha256') == digest]
        if existing:
            if len(existing) == 1 and existing[0].get('reference'):
                return dict(status='skipped',reason='reuse_uploaded_reference',reference=existing[0]['reference'],source=um)
            return blocked('upload_reference_ambiguous')
        before = None; after = {'sha256':digest,'size_bytes':len(blob)}
        payload = {'sha256':digest,'size_bytes':len(blob),'file_name':path.name}
    elif verb == 'create':
        draft = file_json(o,'draft')
        allowed = {'owner_sku_code','specification','title','uploaded_references','store','merchant_id'}
        if not isinstance(draft,dict) or set(draft)-allowed:
            raise ValueError('draft 字段不合法；禁止嵌套动作、上传文件或审批字段')
        if draft.get('store',o['store']) != o['store'] or draft.get('merchant_id',merchant) != merchant:
            return blocked('cross_merchant')
        for k in ('owner_sku_code','specification','title'):
            scalar(draft,k,True)
        matches = [r for r in records if r.get('owner_sku_code') == draft['owner_sku_code']]
        if matches:
            return dict(status='skipped',reason='erp_product_exists',existing=clean(matches),source=meta)
        refs = draft.get('uploaded_references',[])
        if not isinstance(refs,list) or any(not isinstance(x,str) for x in refs):
            raise ValueError('uploaded_references 必须为字符串列表')
        if refs:
            uploads, um, ug = envelope(data,'erp_uploads',o)
            known = {u.get('reference') for u in uploads if u.get('store') == o['store'] and u.get('merchant_id') == merchant}
            if ug or not set(refs) <= known:
                return blocked('uploaded_reference_unverified',source=um)
        before = None; after = {k:v for k,v in draft.items() if k not in {'store','merchant_id'}}
        after['approval_status'] = 'draft'; after['enabled'] = False
        payload = copy.deepcopy(after)
    elif verb == 'inbound-draft':
        plan = file_json(o, inbound_plan_option(o))
        if not isinstance(plan,dict) or set(plan)-{'inbound_key','store','merchant_id','batch','remark','items'}:
            raise ValueError('plan 必须为单张入库草稿；分批逐行独立计划，不接受多动作')
        key = scalar(plan,'inbound_key',True)
        if plan.get('store',o['store']) != o['store'] or plan.get('merchant_id',merchant) != merchant:
            return blocked('cross_merchant')
        batch = o.get('batch',plan.get('batch')); remark = o.get('remark',plan.get('remark'))
        if o.get('batch') and plan.get('batch') and o['batch'] != plan['batch']:
            raise ValueError('batch 与计划不一致')
        if o.get('remark') and plan.get('remark') and o['remark'] != plan['remark']:
            raise ValueError('remark 与计划不一致')
        if batch and (not isinstance(remark,str) or not remark.strip()):
            raise ValueError('分批入库必须填写 remark')
        items = plan.get('items')
        if not isinstance(items,list) or not items:
            raise ValueError('items 不能为空')
        normalized, seen = [], set()
        for item in items:
            if not isinstance(item,dict) or set(item)-{'erp_id','owner_sku_code','specification','quantity'}:
                raise ValueError('items 字段非法')
            erp_id = scalar(item,'erp_id',True); code = scalar(item,'owner_sku_code',True)
            spec = scalar(item,'specification',True); q = integer(item.get('quantity'),'quantity',1)
            if erp_id in seen:
                raise ValueError('入库明细重复商品')
            seen.add(erp_id)
            match = [r for r in records if r.get('erp_id') == erp_id and r.get('owner_sku_code') == code]
            if len(match)!=1 or match[0].get('enabled') is not True or match[0].get('approval_status') != 'approved' or match[0].get('specification') != spec:
                return blocked('inbound_product_not_enabled_approved_or_spec_mismatch')
            normalized.append({'erp_id':erp_id,'owner_sku_code':code,'specification':spec,'quantity':q})
        inbounds, im, ig = envelope(data,'erp_inbounds',o)
        if (ig or any(r.get('store') != o['store'] or r.get('merchant_id') != merchant for r in inbounds)
                or any(not inbound_details_complete(r) for r in inbounds)):
            return blocked('inbound_dedup_incomplete',source=im)
        payload = {'inbound_key':key,'batch':batch,'remark':remark,'items':normalized,'status':'draft'}
        existing = [r for r in inbounds if r.get('inbound_key') == key]
        if existing:
            comparable = lambda r: {k:r.get(k) for k in payload}
            if len(existing)==1 and comparable(existing[0]) == comparable(payload):
                return dict(status='skipped',reason='inbound_draft_exists',source=im,existing=clean(existing[0]))
            return blocked('inbound_key_conflict',source=im)
        before = None; after = copy.deepcopy(payload)
    else:
        raise ValueError('未知 ERP 动作')
    request = {'adapter':'existing_erp_adapter','action':verb,'store':o['store'],'merchant_id':merchant,'payload':payload}
    return dict(status='preview',source=meta,before=clean(before),after=clean(after),request=request,
                impact={'objects':[payload.get('erp_id') or payload.get('owner_sku_code') or payload.get('inbound_key') or payload.get('sha256')],
                        'side_effects':[verb], 'implicit_actions':[], 'irreversible':verb=='upload',
                        'scope':'single_business_action','execution':'safety_layer_only_simulation',
                        'recovery':'新动作需重新预览授权；不自动恢复',
                        'readback':{'source':'existing_erp_adapter','object':payload.get('erp_id') or payload.get('owner_sku_code') or payload.get('inbound_key') or payload.get('sha256')},
                        'dependency_snapshot':meta,'precondition':clean(before)}, missing_reasons=[])


def erp_read(verb,o,data):
    scalar(o,'owner_sku_code',True)
    ctx,error = erp_context(o,data)
    if error:
        return blocked(error)
    rows,meta,gaps = envelope(data,'erp_products',o)
    if any(r.get('merchant_id') != ctx['merchant_id'] or r.get('store') != o['store'] for r in rows):
        return blocked('cross_merchant_snapshot',source=meta)
    rows = [r for r in rows if r.get('owner_sku_code') == o['owner_sku_code']]
    if len(rows)>1:
        return blocked('duplicate_owner_sku_code',source=meta)
    if not rows:
        gaps.append('erp_product_not_found')
    for r in rows:
        if any(k not in r for k in ('specification','approval_status','enabled')):
            gaps.append('erp_details_incomplete')
    inbounds,im,ig = envelope(data,'erp_inbounds',o)
    gaps += ig
    if any(r.get('merchant_id') != ctx['merchant_id'] or r.get('store') != o['store'] for r in inbounds):
        return blocked('cross_merchant_inbound',source=im)
    inbounds = [r for r in inbounds if not o.get('batch') or r.get('batch') == o['batch']]
    # Check completeness before matching item codes: unknown items may contain
    # the requested code, so filtering them out would falsely authorize writes.
    scoped = []
    for r in inbounds:
        if not inbound_details_complete(r):
            gaps.append('inbound_details_missing')
            scoped.append(r)
        elif any(i.get('owner_sku_code') == o['owner_sku_code'] for i in r['items']):
            scoped.append(r)
    inbounds = scoped
    expected = file_json(o,'items',False) if verb=='reconcile' else None
    differences=[]
    if expected is not None:
        if not isinstance(expected,list) or any(not isinstance(x,dict) for x in expected):
            raise ValueError('items 文件必须为明细对象列表')
        actual = [i for r in inbounds for i in (r.get('items') if isinstance(r.get('items'), list) else [])
                  if isinstance(i, dict) and i.get('owner_sku_code') == o['owner_sku_code']]
        for e in expected:
            found = [a for a in actual if a.get('erp_id')==e.get('erp_id') and a.get('specification')==e.get('specification')]
            differences.append({'expected':e,'matched':found,'equal':len(found)==1 and all(found[0].get(k)==v for k,v in e.items())})
        if any(not d['equal'] for d in differences):
            gaps.append('erp_reconciliation_difference')
    return result({'products':meta,'inbounds':im},gaps,records=rows,inbound_drafts=inbounds,differences=differences,
                  write_eligible=not gaps and len(rows)==1)


def handle(command, options, row, data):
    if command not in COMMANDS:
        raise ValueError('orders 未注册命令')
    if not isinstance(data,dict) or not isinstance(row,dict) or not isinstance(options,dict):
        raise ValueError('options/row/data 必须为对象')
    o = dict(options); o.update(row)
    scalar(o,'store',True)
    # Core handles multi-store by row; W never accepts a list store.
    for k in ('sku','offer_id','product_id','posting','case_id','return_id','erp_id','owner_sku_code'):
        scalar(o,k)
    if COMMANDS[command]['mode'] in {'R','P'} and o.get('apply'):
        return blocked('read_or_preview_only_no_apply')
    if o.get('as_of'):
        stamp(o['as_of'])
    domain,verb = command.split()
    if domain=='order' and verb=='preview':
        action = scalar(o,'action',True); posting = scalar(o,'posting',True)
        if action not in {'ship','cancel'}:
            raise ValueError('order preview action 仅 ship/cancel')
        rows,meta,gaps = envelope(data,'orders',o)
        matches = selected(rows,o,('posting','scheme'))
        if len(matches)!=1:
            return blocked('posting_not_unique',source=meta)
        return dict(status='preview',source=meta,before=clean(matches[0]),after={'local_task':action},
                    impact={'execution_allowed':False,'external_effects':[],'inventory_adjustment':False},
                    request={'type':'local_order_task','store':o['store'],'posting':posting,'action':action},missing_reasons=gaps)
    if domain=='order':
        return orders(verb,o,data)
    if domain=='return':
        return rates(o,data) if verb=='rates' else returns(verb,o,data)
    if domain=='case':
        return cases(verb,o,data)
    if domain=='certificate':
        return certificate(verb,o,data)
    if domain=='purchase':
        return purchase(verb,o,data)
    if domain=='erp':
        return erp_read(verb,o,data) if verb in {'lookup','reconcile'} else erp_preview(verb,o,data)
    raise ValueError('未知命令')
