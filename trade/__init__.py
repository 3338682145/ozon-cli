"""Offline, snapshot-backed trade operations; no transport or credential access."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

COMMANDS = {}
def _register(domain, verbs, ident, mode, opts, example):
    for verb in verbs.split():
        COMMANDS[f'{domain} {verb}'] = {'id': ident, 'mode': mode, 'help': f'{ident} {mode} 本地快照；{example}；参数结构见 trade/README.md', 'options': opts.split()}

_ID = 'store sku offer-id product-id'
_register('price', 'show history quarantine', 'E01', 'R', _ID+' source currency', 'price show --store demo --sku 001')
_register('price', 'set', 'E02', 'W', _ID+' price old-price min-price currency', 'price set --store demo --sku 001 --price 100.00 --currency RUB')
_register('promo', 'list candidates members pending', 'E03', 'R', _ID+' action-id auto-add-date', 'promo members --store demo --action-id a1')
_register('promo', 'join update leave', 'E04', 'W', _ID+' action-id price quantity', 'promo join --store demo --sku 001 --action-id a1 --price 90.00 --quantity 2')
_register('promo', 'disable-auto', 'E05', 'W', _ID+' keep-action-ids', 'promo disable-auto --store demo --sku 001 --keep-action-ids a1')
_register('promo', 'remove-pending', 'E05', 'W', _ID+' action-id auto-add-date keep-action-ids', 'promo remove-pending --store demo --sku 001 --action-id a2 --auto-add-date 2026-12-28 --keep-action-ids a1')
_register('promo', 'leave-except', 'E05', 'W', _ID+' keep-action-ids', 'promo leave-except --store demo --sku 001 --keep-action-ids a1')
_register('discount', 'list simulate', 'E06', 'R', _ID+' request-ids rules price currency', 'discount simulate --store demo --request-ids d1 --rules rules.json')
_register('discount', 'approve', 'E06', 'W', _ID+' request-ids price currency', 'discount approve --store demo --request-ids d1 --price 80.00 --currency RUB')
_register('warehouse', 'list', 'F01', 'R', 'store', 'warehouse list --store demo')
_register('stock', 'show history', 'F01', 'R', _ID+' warehouse-id scheme', 'stock show --store demo --sku 001 --scheme fbs')
_register('stock', 'set', 'F02', 'W', _ID+' warehouse-id scheme quantity', 'stock set --store demo --sku 001 --warehouse-id w1 --scheme fbs --quantity 0')
_register('supply', 'list show items acceptance', 'F03', 'R', 'store supply-id bundle-id status all', 'supply items --store demo --supply-id s1')
COMMANDS['supply list']['options'] += ['filter', 'sort-by', 'sort-dir', 'with-items']
_register('stock', 'coverage', 'F04', 'R', _ID+' warehouse-id scheme window inbound lead-days scenario', 'stock coverage --store demo --sku 001 --window 30 --inbound exclude')
_register('supply', 'preview', 'F05', 'P', 'store action warehouse-id items slot', 'supply preview --store demo --action create --warehouse-id w1 --items items.json')
_register('warehouse', 'preview', 'F05', 'P', 'store draft', 'warehouse preview --store demo --draft warehouse.json')


def _text(v, name):
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f'{name} 必须是非空字符串，标识保留前导零')
    return v


def _need(row, key):
    if key not in row or row[key] is None:
        raise ValueError(f'缺少 --{key.replace("_", "-")}')
    return row[key]


def _integer(v, name, minimum=0):
    if isinstance(v, bool) or not str(v).isdigit():
        raise ValueError(f'{name} 必须为整数')
    value = int(v)
    if value < minimum:
        raise ValueError(f'{name} 必须 >= {minimum}')
    return value


def _money(v, currency):
    if not isinstance(v, str):
        raise ValueError('金额必须是十进制字符串，禁止 float')
    try:
        d = Decimal(v)
    except InvalidOperation:
        raise ValueError('金额无效') from None
    precision = {'RUB': 2, 'CNY': 2, 'USD': 2, 'EUR': 2, 'JPY': 0}.get(currency)
    if precision is None:
        raise ValueError('不支持的币种精度')
    if not d.is_finite() or d < 0 or d.as_tuple().exponent < -precision:
        raise ValueError('金额为负、非有限值或精度超限；不隐式舍入')
    return d


def _ids(v):
    values = v if isinstance(v, list) else [v]
    out = []
    for value in values:
        for item in _text(value, '标识清单').split(','):
            if not item.strip():
                raise ValueError('标识清单有空值')
            if item.strip() not in out:
                out.append(item.strip())
    return out


def _load(v):
    if not isinstance(v, str):
        raise ValueError('文件参数必须是本地 JSON 文件路径')
    p = Path(v)
    if not p.is_file():
        raise ValueError(f'文件不存在: {v}')
    try:
        return json.loads(p.read_text(encoding='utf-8'), parse_float=str)
    except (OSError, ValueError) as exc:
        raise ValueError('无法读取 JSON 文件') from exc


def _instant(value):
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if d.tzinfo is None:
            raise ValueError()
        return d
    except (AttributeError, TypeError, ValueError):
        raise ValueError('时间必须为带时区 RFC3339') from None


def _rows(data, key):
    value = data.get(key, [])
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise ValueError(f'fixture.{key} 必须为对象列表')
    return value


def _same(x, row):
    return x.get('store') == row['store'] and all(k not in row or x.get(k) == row[k] for k in ('sku', 'offer_id', 'product_id'))


def _product(row, data):
    if not any(k in row for k in ('sku', 'offer_id', 'product_id')):
        raise ValueError('须提供至少一种商品标识')
    matches = [p for p in _rows(data, 'products') if _same(p, row)]
    if len(matches) != 1:
        return None
    return matches[0]


def _belongs(x, product):
    keys = [k for k in ('sku', 'offer_id', 'product_id') if k in x]
    return x.get('store') == product.get('store') and bool(keys) and all(x[k] == product.get(k) for k in keys)


def _complete(data, key, row):
    # Completeness is explicit per store and dataset, never inferred from a page length.
    return data.get('completeness', {}).get(row['store'], {}).get(key) is True


def _base(status, key, row, **kw):
    return {'status': status, 'store': row['store'], 'source': {'kind': 'local_snapshot', 'key': key, 'platform_verified': False}, **kw}


def _blocked(row, key, reason):
    return _base('blocked', key, row, missing_reason=reason, next_step='补充同店完整且有观测时间的本地快照，重新预览')


def _preview(command, row, key, before, after, payload, impact):
    if before == after:
        return _base('skipped', key, row, reason='no_change', before=before, after=after)
    return _base('preview', key, row, before=deepcopy(before), after=deepcopy(after), impact=impact,
                 request={'operation': command, 'store': row['store'], 'payload': payload},
                 side_effects=[command], reversible='恢复旧值需新计划与授权',
                 readback={'source_key': key, 'expected': deepcopy(after)}, production_verified=False)


def _listing(row, data, key, records):
    if key not in data:
        return _base('partial', key, row, records=[], missing_reason='source_unavailable')
    records = [deepcopy(x) for x in records]
    if row.get('as_of'):
        cutoff = _instant(row['as_of'])
        records = [x for x in records if x.get('observed_at') and _instant(x['observed_at']) <= cutoff
                   and (not x.get('window_end') or _instant(x['window_end']) <= cutoff)
                   and (not x.get('effective_at') or _instant(x['effective_at']) <= cutoff)]
    if row.get('from') or row.get('to'):
        records = [x for x in records if x.get('business_date') and
                   (not row.get('from') or x['business_date'] >= row['from']) and
                   (not row.get('to') or x['business_date'] <= row['to'])]
    total = len(records)
    limit = _integer(row.get('limit', '100'), 'limit', 1)
    pages = _integer(row.get('max_pages', '1'), 'max_pages', 1)
    cursor = _integer(row.get('cursor', '0'), 'cursor')
    records = records[cursor:cursor + limit * pages]
    end = cursor + len(records)
    complete = _complete(data, key, row) and end >= total
    return _base('ok' if complete else 'partial', key, row, records=records, total=total,
                 total_basis='local_snapshot_only', pages_fetched=(len(records)+limit-1)//limit,
                 next_cursor=str(end) if end < total else None, complete=complete,
                 missing_reason=None if complete else ('truncated' if end < total else 'source_completeness_unknown'),
                 window={k: row[k] for k in ('from', 'to', 'tz', 'as_of') if k in row})


COMMANDS['stock show']['options'] = list(dict.fromkeys(
    COMMANDS['stock show']['options'] + ['archive-kind', 'archive-store', 'snapshot']))


def handle(command, options, row, data):
    if (any(k in options or k in row for k in ('archive_kind', 'archive_store'))
            or (command == 'stock show' and ('snapshot' in options or 'snapshot' in row))):
        from .stock_summary_archive import read_summary
        return read_summary(command, options, row, data)
    if command not in COMMANDS:
        raise ValueError('未知 trade 命令')
    row = {**options, **row}
    mode = COMMANDS[command]['mode']
    if row.get('apply') and mode != 'W':
        raise ValueError('R/P 命令禁止 apply')
    store = _text(_need(row, 'store'), 'store')
    for key in ('sku', 'offer_id', 'product_id', 'warehouse_id', 'action_id', 'supply_id', 'bundle_id'):
        if key in row:
            _text(row[key], key)
    if row.get('scheme') not in (None, 'fbs', 'fbo'):
        raise ValueError('scheme 仅支持 fbs/fbo')
    domain, verb = command.split()
    if domain == 'price':
        p = _product(row, data)
        if p is None:
            return _blocked(row, 'products', '商品缺失、标识冲突或归属不唯一')
        if verb == 'history':
            if not row.get('as_of'):
                raise ValueError('历史回放须 --as-of')
            result = _listing(row, data, 'history', [x for x in _rows(data, 'history') if _belongs(x, p) and x.get('kind') == 'price'])
            if not result.get('records'):
                result.update(status='partial', missing_reason='history_unavailable')
            return result
        prices = [x for x in _rows(data, 'prices') if _belongs(x, p)]
        if verb == 'quarantine':
            return _listing(row, data, 'prices', [{'store': store, 'sku': p.get('sku'), 'quarantine': x.get('quarantine'), 'reason': x.get('quarantine_reason'), 'observed_at': x.get('observed_at')} for x in prices])
        if verb == 'show':
            if row.get('source'):
                prices = [x for x in prices if x.get('source') == row['source']]
            if row.get('currency'):
                prices = [x for x in prices if x.get('currency') == row['currency']]
            result = _listing(row, data, 'prices', prices)
            result['missing_fields'] = sorted({k for x in prices for k in ('price', 'old_price', 'min_price', 'promo_price', 'front_price', 'green_price') if k not in x})
            if result['missing_fields']:
                result.update(status='partial', missing_reason='价格来源缺失；不以后台价替代')
            return result
        currency = _text(_need(row, 'currency'), 'currency')
        patch = {k: row[k] for k in ('price', 'old_price', 'min_price') if k in row}
        if not patch:
            raise ValueError('至少指定一个价格字段')
        for v in patch.values():
            _money(v, currency)
        snapshots = [x for x in prices if x.get('source') == 'seller']
        if len(snapshots) != 1 or not snapshots[0].get('observed_at'):
            return _blocked(row, 'prices', '需要唯一带 observed_at 的 seller 价格快照')
        before = snapshots[0]
        if before.get('currency') != currency or before.get('constraints_verified') is not True:
            return _blocked(row, 'prices', '币种不匹配或价格/活动限制未核实')
        after = {**before, **patch}
        if not all(k in after for k in ('price', 'min_price')):
            return _blocked(row, 'prices', '缺少当前价格/下限')
        price = _money(after['price'], currency)
        if price < _money(after['min_price'], currency):
            raise ValueError('价格低于最低价')
        if after.get('old_price') is not None and _money(after['old_price'], currency) not in (Decimal(0),) and _money(after['old_price'], currency) < price:
            raise ValueError('原价不得小于现价，0 表示不设原价')
        if before.get('promo_floor') is not None and price < _money(before['promo_floor'], currency):
            raise ValueError('价格低于活动下限')
        if before.get('promo_ceiling') is not None and price > _money(before['promo_ceiling'], currency):
            raise ValueError('价格超出活动上限')
        return _preview(command, row, 'prices', before, after, {'product': p, 'currency': currency, 'changes': patch}, [p])
    if domain == 'promo':
        return _promo(command, verb, row, data)
    if domain == 'discount':
        return _discount(command, verb, row, data)
    if command == 'warehouse list':
        return _listing(row, data, 'warehouses', [x for x in _rows(data, 'warehouses') if x.get('store') == store])
    if domain == 'stock':
        return _stock(command, verb, row, data)
    if verb == 'preview':
        return _planning(command, row, data)
    if domain == 'supply':
        if verb != 'list' and not (row.get('supply_id') or row.get('bundle_id')):
            raise ValueError('须提供 supply-id 或 bundle-id')
        # Seller adapter already validates scope/state and reports changed or
        # unknown states as gaps. Do not hide those records with local filters.
        filters = () if row.get('live') == 'seller' else ('supply_id', 'bundle_id', 'status')
        supplies = [x for x in _rows(data, 'supplies') if x.get('store') == store and all(k not in row or x.get(k) == row[k] for k in filters)]
        if verb in ('items', 'acceptance'):
            missing = [x.get('supply_id') for x in supplies if verb not in x]
            result = _listing(row, data, 'supplies', supplies)
            result['missing_sections'] = missing
            result['inventory_note'] = '在途与验收中不计可售；acceptance 保留 expected/received/difference 及标签引用'
            if missing:
                result.update(status='partial', missing_reason='supply_section_unavailable')
            return result
        return _listing(row, data, 'supplies', supplies)
    raise ValueError('不支持的命令')


def _promo(command, verb, row, data):
    store = row['store']
    keys = {'list': 'promotions', 'candidates': 'promo_candidates', 'members': 'promo_members', 'pending': 'promo_pending'}
    if verb in keys:
        key = keys[verb]
        # Activity catalog is store-level, not evidence of product eligibility.
        filters = ('action_id',) if verb == 'list' else ('action_id', 'auto_add_date', 'sku', 'offer_id', 'product_id')
        records = [x for x in _rows(data, key) if x.get('store') == store and all(k not in row or x.get(k) == row[k] for k in filters)]
        result = _listing(row, data, key, records)
        if verb == 'list':
            result.update(scope='store', eligibility_verified=False,
                          note='店铺活动目录，不代表此 SKU 可参加；资格须查 promo candidates')
        return result
    p = _product(row, data)
    if p is None:
        return _blocked(row, 'products', '商品归属无法唯一确认')
    members = [x for x in _rows(data, 'promo_members') if _belongs(x, p)]
    pending = [x for x in _rows(data, 'promo_pending') if _belongs(x, p)]
    if verb in ('disable-auto', 'remove-pending', 'leave-except'):
        keep = _ids(_need(row, 'keep_action_ids'))  # use literal "none" for explicitly empty protection
        if keep == ['none']:
            keep = []
        required = {'disable-auto': 'promo_auto', 'remove-pending': 'promo_pending', 'leave-except': 'promo_members'}[verb]
        if not _complete(data, required, row):
            return _blocked(row, required, '影响清单不完整，禁止签发保护计划')
        if verb == 'disable-auto':
            settings = [x for x in _rows(data, required) if _belongs(x, p)]
            if len(settings) != 1 or not settings[0].get('observed_at') or type(settings[0].get('enabled')) is not bool:
                return _blocked(row, required, '自动加入设置不唯一或未知')
            before = settings[0]
            after = {**before, 'enabled': False}
            return _preview(command, row, required, before, after, {'product': p, 'enabled': False, 'keep_action_ids': keep}, [p])
        if verb == 'remove-pending':
            action = _text(_need(row, 'action_id'), 'action_id')
            date = _text(_need(row, 'auto_add_date'), 'auto_add_date')
            try:
                datetime.strptime(date, '%Y-%m-%d')
            except ValueError:
                raise ValueError('auto-add-date 必须为 YYYY-MM-DD') from None
            if action in keep:
                return _blocked(row, required, '目标活动在保护名单中')
            targets = [x for x in pending if x.get('action_id') == action and x.get('auto_add_date') == date]
            remaining = [x for x in pending if x not in targets]
            before = pending
        else:
            targets = [x for x in members if x.get('action_id') not in keep]
            remaining = [x for x in members if x not in targets]
            before = members
        if any(not x.get('action_id') or not x.get('observed_at') for x in before):
            return _blocked(row, required, '成员身份或观测时间缺失')
        # Exactly one business request; no changes to the other two protection datasets.
        return _preview(command, row, required, before, remaining, {'product': p, 'targets': targets, 'keep_action_ids': keep}, targets)
    action = _text(_need(row, 'action_id'), 'action_id')
    actions = [x for x in _rows(data, 'promotions') if x.get('store') == store and x.get('action_id') == action]
    if len(actions) != 1 or not actions[0].get('observed_at'):
        return _blocked(row, 'promotions', '未知或重复活动/缺观测时刻')
    a = actions[0]
    existing = [x for x in members if x.get('action_id') == action]
    if not _complete(data, 'promo_members', row) or len(existing) > 1:
        return _blocked(row, 'promo_members', '成员清单不全或重复')
    if verb == 'leave':
        return _preview(command, row, 'promo_members', existing, [], {'product': p, 'action_id': action}, existing)
    if verb == 'update' and not existing:
        return _blocked(row, 'promo_members', '商品不是该活动成员')
    if verb == 'join' and existing:
        return _base('skipped', 'promo_members', row, reason='already_member')
    if verb == 'join':
        candidates = [x for x in _rows(data, 'promo_candidates') if _belongs(x, p) and x.get('action_id') == action and x.get('eligible') is True]
        if len(candidates) != 1 or not candidates[0].get('observed_at'):
            return _blocked(row, 'promo_candidates', '候选资格未核实')
    if a.get('registration_open') is not True or a.get('constraints_verified') is not True:
        return _blocked(row, 'promotions', '报名期限、价格限制或活动状态未核实')
    patch = {k: row[k] for k in ('price', 'quantity') if k in row}
    if not patch:
        raise ValueError('join/update 须明确 price 或 quantity')
    if 'price' in patch:
        val = _money(patch['price'], a.get('currency'))
        if a.get('max_price') is None or a.get('min_price') is None:
            return _blocked(row, 'promotions', '缺少活动价格区间')
        if not _money(a['min_price'], a['currency']) <= val <= _money(a['max_price'], a['currency']):
            raise ValueError('活动价格超限')
    if 'quantity' in patch:
        patch['quantity'] = _integer(patch['quantity'], 'quantity')
        candidate_stock = a.get('available_quantity')
        if candidate_stock is None:
            return _blocked(row, 'promotions', '缺少经核实活动可用库存')
        if patch['quantity'] > _integer(candidate_stock, 'available_quantity'):
            raise ValueError('活动数量超过可用量')
    after = {**(existing[0] if existing else {}), **patch, 'store': row['store'], 'action_id': action, 'sku': p.get('sku')}
    return _preview(command, row, 'promo_members', existing, [after], {'product': p, 'action_id': action, 'changes': patch}, [p])


def _discount(command, verb, row, data):
    ids = _ids(row['request_ids']) if 'request_ids' in row else None
    records = [x for x in _rows(data, 'discounts') if x.get('store') == row['store'] and (ids is None or x.get('request_id') in ids) and all(k not in row or x.get(k) == row[k] for k in ('sku', 'offer_id', 'product_id'))]
    if verb == 'list':
        return _listing(row, data, 'discounts', records)
    if ids is None:
        raise ValueError('必须明确 --request-ids')
    if verb == 'simulate':
        rules = _load(_need(row, 'rules'))
        if not isinstance(rules, dict) or 'min_price' not in rules or 'currency' not in rules:
            raise ValueError('rules 须含 min_price 与 currency')
        floor = _money(rules['min_price'], rules['currency'])
        proposed = []
        for x in records:
            eligible = x.get('state') == 'pending' and x.get('currency') == rules['currency'] and x.get('requested_price') is not None
            eligible = eligible and _money(x['requested_price'], rules['currency']) >= floor
            proposed.append({'request_id': x.get('request_id'), 'would_approve': eligible, 'executed': False})
        return _base('ok' if len(records) == len(ids) else 'partial', 'discounts', row, decisions=proposed, missing_ids=[i for i in ids if i not in [x.get('request_id') for x in records]], note='规则模拟不批准、不拒绝，不验证未来有效期')
    if len(ids) != 1:
        raise ValueError('approve 每行限一个请求；多个请求请用 input 分行')
    currency = _text(_need(row, 'currency'), 'currency')
    price = _money(_need(row, 'price'), currency)
    if len(records) != 1:
        return _blocked(row, 'discounts', '请求缺失或不唯一')
    x = records[0]
    if x.get('state') in ('approved', 'rejected', 'expired'):
        return _base('skipped', 'discounts', row, reason='already_processed', request_id=ids[0])
    if x.get('state') != 'pending' or x.get('currency') != currency or not x.get('observed_at') or not x.get('expires_at'):
        return _blocked(row, 'discounts', '状态、币种、观测时间或有效期未知')
    # Offline approval is only planned against a declared snapshot; safety must revalidate.
    expiry = _instant(x['expires_at'])
    if expiry <= datetime.now(timezone.utc):
        return _blocked(row, 'discounts', '请求已过期，必须重新获取有效请求')
    if 'min_price' not in x or 'requested_price' not in x:
        return _blocked(row, 'discounts', '缺少请求价格及下限')
    if not _money(x['min_price'], currency) <= price <= _money(x['requested_price'], currency):
        raise ValueError('批准价格超出允许区间')
    after = {**x, 'state': 'approved', 'approved_price': row['price']}
    return _preview(command, row, 'discounts', x, after, {'request_id': ids[0], 'price': row['price'], 'currency': currency, 'expires_at': x['expires_at']}, [x])


def _stock(command, verb, row, data):
    p = _product(row, data)
    if p is None:
        return _blocked(row, 'products', '商品缺失或标识归属冲突')
    key = 'history' if verb == 'history' else 'stocks'
    records = [x for x in _rows(data, key) if _belongs(x, p) and all(k not in row or x.get(k) == row[k] for k in ('warehouse_id', 'scheme')) and (verb != 'history' or x.get('kind') == 'stock')]
    if verb in ('history', 'show'):
        if verb == 'history' and not row.get('as_of'):
            raise ValueError('历史回放须 --as-of')
        result = _listing(row, data, key, records)
        if not records:
            result.update(status='partial', missing_reason='history_unavailable' if verb == 'history' else 'warehouse_stock_unavailable')
        return result
    if verb == 'coverage':
        window = _integer(_need(row, 'window'), 'window', 1)
        lead = _integer(row.get('lead_days', '0'), 'lead_days')
        inbound = _need(row, 'inbound')
        if inbound not in ('include', 'exclude'):
            raise ValueError('inbound 为 include/exclude')
        if not row.get('warehouse_id') or not row.get('scheme'):
            raise ValueError('coverage 须明确单仓 warehouse-id 和 scheme，禁止跨源相加')
        sales = [x for x in _rows(data, 'sales') if _belongs(x, p) and x.get('warehouse_id') == row['warehouse_id'] and x.get('scheme') == row['scheme'] and x.get('window_days') == window]
        if len(records) != 1 or len(sales) != 1:
            return _base('partial', 'stocks/sales', row, missing_reason='单仓库存或同窗销量不可用')
        s, stock = sales[0], records[0]
        if s.get('complete') is not True or not s.get('observed_at') or not stock.get('observed_at') or 'sellable' not in stock or not s.get('source'):
            return _base('partial', 'stocks/sales', row, missing_reason='销量来源、覆盖或可售数量不全')
        days = _integer(s.get('effective_days', '0'), 'effective_days', 1)
        if days > window:
            raise ValueError('有效天数超过窗口')
        qty = _integer(s.get('units'), 'sales.units')
        sellable = _integer(stock['sellable'], 'sellable')
        coverage = None if qty == 0 else Decimal(sellable) * Decimal(days) / Decimal(qty)
        inbound_rows = [x for x in _rows(data, 'inbound') if _belongs(x, p) and x.get('warehouse_id') == row['warehouse_id'] and x.get('scheme') == row['scheme']]
        gaps = []
        running = Decimal(sellable)
        if inbound == 'include':
            if not _complete(data, 'inbound', row) or any('eta_days' not in x or 'quantity' not in x or not x.get('observed_at') for x in inbound_rows):
                return _base('partial', 'inbound', row, missing_reason='批次到货清单或 ETA 不全')
            last = 0
            for batch in sorted(inbound_rows, key=lambda x: _integer(x['eta_days'], 'eta_days')):
                eta = _integer(batch['eta_days'], 'eta_days')
                demand = Decimal(qty) * Decimal(eta-last) / Decimal(days)
                gap = max(Decimal(0), demand-running)
                gaps.append({'batch_id': batch.get('batch_id'), 'eta_days': eta, 'gap_units': str(gap)})
                running = max(Decimal(0), running-demand) + _integer(batch['quantity'], 'quantity')
                last = eta
        return _base('ok', 'stocks/sales', row, sales_source=s, stock=stock, window_days=window, effective_days=days,
                     coverage_days=None if coverage is None else str(coverage), zero_sales=qty == 0,
                     lead_days=lead, gap_units_at_lead=str(max(Decimal(0), Decimal(qty)*lead/days-sellable)),
                     inbound_scenario=inbound, batch_gaps=gaps, scenario=row.get('scenario'),
                     note='预测仅用同仓明确销量/有效天数，不代表已入可售，不采购或调拨；Decimal 除法 28 位有效精度')
    scheme = _need(row, 'scheme')
    wh = _text(_need(row, 'warehouse_id'), 'warehouse_id')
    quantity = _integer(_need(row, 'quantity'), 'quantity')
    if scheme != 'fbs':
        raise ValueError('stock set 只支持明确 fbs，禁止 FBO')
    warehouses = [x for x in _rows(data, 'warehouses') if x.get('warehouse_id') == wh]
    if len(warehouses) != 1 or warehouses[0].get('store') != row['store'] or warehouses[0].get('scheme') != 'fbs' or warehouses[0].get('active') is not True or not warehouses[0].get('observed_at'):
        return _blocked(row, 'warehouses', '仓库跨店、重复、非 FBS、未启用或归属未知')
    if len(records) != 1 or 'quantity' not in records[0] or not records[0].get('observed_at'):
        return _blocked(row, 'stocks', '缺少唯一该仓原始数量及观测时刻；不补零')
    before = records[0]
    _integer(before['quantity'], 'snapshot.quantity')
    after = {**before, 'quantity': quantity}
    return _preview(command, row, 'stocks', before, after, {'product': p, 'warehouse_id': wh, 'scheme': 'fbs', 'quantity': quantity}, [{**p, 'warehouse_id': wh}])


def _planning(command, row, data):
    if command == 'warehouse preview':
        draft = _load(_need(row, 'draft'))
        if not isinstance(draft, dict):
            raise ValueError('draft 必须为对象')
        if 'store' in draft and draft['store'] != row['store']:
            raise ValueError('draft 跨店')
        missing = [k for k in ('name', 'scheme', 'address') if not draft.get(k)]
        if draft.get('scheme') not in (None, 'fbs', 'fbo'):
            raise ValueError('draft scheme 无效')
        return _base('partial' if missing else 'preview', 'draft', row, before=None, after=draft, impact=['仅建仓草稿，不创建仓库'],
                     request={'operation': command, 'store': row['store'], 'draft': draft, 'executable': False}, missing_fields=missing, execution_allowed=False)
    action = _need(row, 'action')
    if action not in ('book', 'create'):
        raise ValueError('action 为 book/create')
    warehouse = _text(_need(row, 'warehouse_id'), 'warehouse_id')
    items = _load(_need(row, 'items'))
    if not isinstance(items, list) or not items:
        raise ValueError('items 必须为非空对象列表')
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('items 元素须为对象')
        if item.get('store', row['store']) != row['store']:
            raise ValueError('items 跨店')
        sku = _text(_need(item, 'sku'), 'sku')
        _integer(_need(item, 'quantity'), 'quantity', 1)
        if sku in seen:
            raise ValueError('items 重复 sku')
        seen.add(sku)
    warehouses = [x for x in _rows(data, 'warehouses') if x.get('store') == row['store'] and x.get('warehouse_id') == warehouse]
    if len(warehouses) != 1:
        return _blocked(row, 'warehouses', '仓库未知或重复')
    slots = [x for x in _rows(data, 'supply_capabilities') if x.get('store') == row['store'] and x.get('warehouse_id') == warehouse and action in x.get('actions', [])]
    missing = []
    if len(slots) != 1 or not slots[0].get('observed_at'):
        missing.append('action_capability')
    if action == 'book' and (not row.get('slot') or not slots or row['slot'] not in slots[0].get('slots', [])):
        missing.append('available_slot')
    for item in items:
        if _product({**row, 'sku': item['sku']}, data) is None:
            missing.append('unknown_product:'+item['sku'])
    after = {'action': action, 'warehouse_id': warehouse, 'items': items, 'slot': row.get('slot')}
    return _base('partial' if missing else 'preview', 'supply_capabilities', row, before=None, after=after,
                 impact=items, request={'operation': command, 'store': row['store'], 'payload': after, 'executable': False},
                 missing_fields=missing, execution_allowed=False)
