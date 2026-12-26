"""Python 3.12, local snapshots only; deliberately no execution adapter."""
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_GROUPS = {
    'H01': ('R', 'ads', 'list inspect products limits'),
    'H02': ('R', 'ads', 'stats expense attribution'),
    'H03': ('R', 'ads', 'compare increment health'),
    'H04': ('W', 'ads', 'create'),
    'H05': ('W', 'ads', 'add remove bid'),
    'H06': ('W', 'ads', 'budget activate deactivate'),
    'I01': ('R', 'analytics', 'funnel'),
    'I02': ('R', 'analytics', 'search keywords'),
    'I03': ('R', 'market', 'product search rank reviews questions'),
    'I04': ('R', 'ops', 'ledger actions playbook history'),
    'I05': ('R', 'ops', 'daily weekly batch compare'),
}
_COMMON = ['store', 'sku', 'offer-id', 'product-id', 'from', 'to', 'tz', 'as-of',
           'limit', 'max-pages', 'cursor', 'include', 'snapshot']
_ADS = ['campaign-id', 'state', 'strategy', 'level', 'report-id', 'baseline-from',
        'baseline-to', 'control', 'rules', 'title', 'budget', 'period', 'currency', 'bid', 'unit']
_ANALYTICS = ['shop-id', 'confirm-report-access', 'collect', 'after-from', 'after-to']
_MARKET = ['source', 'query', 'region', 'target-sku']
_OPS = ['entity', 'keyword', 'batch', 'group', 'baseline-from', 'baseline-to']
COMMANDS = {}
for _id, (_mode, _domain, _verbs) in _GROUPS.items():
    for _verb in _verbs.split():
        _opts = _ADS if _domain == 'ads' else _ANALYTICS if _domain == 'analytics' else _MARKET if _domain == 'market' else _OPS
        COMMANDS[f'{_domain} {_verb}'] = {
            'id': _id, 'mode': _mode,
            'help': f'{_id} 本地快照{_verb}；无联网或发送。示例：{_domain} {_verb} --store demo --snapshot growth/example.json；参数及必填见 growth/README.md',
            'options': _COMMON + _opts,
        }


def _one(row, key, required=False):
    v = row.get(key)
    if isinstance(v, list):
        if len(v) != 1:
            raise ValueError(f'{key}: 每行业务仅接受单值，请拆行')
        v = v[0]
    if required and (v is None or v == '' or isinstance(v, bool)):
        raise ValueError(f'缺少 {key}')
    if v is not None and not isinstance(v, (str, int, bool)):
        raise ValueError(f'{key}: 必须是标量')
    return v


def _ident(row, key, required=False):
    v = _one(row, key, required)
    if v is not None and (isinstance(v, bool) or not str(v).strip()):
        raise ValueError(f'{key}: 无效标识')
    return None if v is None else str(v)


def _number(value, key, positive=True):
    try:
        if isinstance(value, bool):
            raise ValueError()
        d = Decimal(str(value))
        if not d.is_finite() or (d <= 0 if positive else d < 0):
            raise ValueError()
        return d
    except (InvalidOperation, ValueError):
        raise ValueError(f'{key}: 必须是有限正数' if positive else f'{key}: 必须是有限非负数') from None


def _stamp(value):
    try:
        if not isinstance(value, str):
            raise ValueError()
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if d.tzinfo is None:
            raise ValueError()
        return d
    except (ValueError, TypeError):
        raise ValueError('时间必须为带时区的 RFC3339') from None


def _day(v):
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        raise ValueError('日期必须为 YYYY-MM-DD') from None


def _window(row, prefix=''):
    a, b = _one(row, prefix + 'from'), _one(row, prefix + 'to')
    if (a is None) != (b is None):
        raise ValueError('日期区间必须同时提供起止日期')
    try:
        tz = ZoneInfo(_one(row, 'tz') or 'UTC')
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError('无效 IANA 时区') from None
    if a is None:
        return None
    start, end = _day(a), _day(b)
    if end < start:
        raise ValueError('日期区间逆序')
    return {'from': a, 'to': b, 'tz': str(tz),
            'start_inclusive': datetime.combine(start, time(), tz).isoformat(),
            'end_exclusive': datetime.combine(end + timedelta(days=1), time(), tz).isoformat()}


def _csv(v):
    if v is None:
        return []
    values = v if isinstance(v, list) else [v]
    if any(not isinstance(x, str) for x in values):
        raise ValueError('列表参数必须是字符串')
    return [part for value in values for part in value.split(',') if part]


def _load(row, data):
    if not isinstance(data, dict):
        raise ValueError('fixture 必须是字典')
    p = _one(row, 'snapshot')
    if p is None:
        return data
    try:
        path = Path(p)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 20_000_000:
            raise ValueError('snapshot 必须是至多20MB的普通本地JSON文件')
        obj = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, TypeError, json.JSONDecodeError) as e:
        raise ValueError(f'无法读取 snapshot: {type(e).__name__}') from None
    if not isinstance(obj, dict):
        raise ValueError('snapshot 根节点必须为字典')
    return obj


def _scope(item, row):
    for key in ('store', 'shop_id', 'campaign_id', 'sku', 'offer_id', 'product_id',
                'batch', 'entity', 'group', 'report_id', 'state', 'strategy', 'region', 'query', 'target_sku'):
        wanted = _ident(row, key)
        if wanted is not None and str(item.get(key, '')) != wanted:
            return False
    return True


def _read(data, name, row, window, as_of):
    """A source is an explicit envelope; missing evidence is never a zero."""
    sources = data.get('growth', {})
    if not isinstance(sources, dict):
        raise ValueError('growth 必须是对象')
    env = sources.get(name)
    result = {'source': name, 'kind': 'local_snapshot', 'platform_verified': False,
              'records': [], 'observed_at': None, 'complete': False, 'missing_reasons': [],
              'window': window}
    missing = result['missing_reasons']
    if env is None:
        missing.append('history_unavailable' if as_of else 'source_unavailable')
        return result
    if not isinstance(env, dict) or not isinstance(env.get('records'), list):
        raise ValueError(f'growth.{name}: 需要 records 列表')
    result['provenance'] = env.get('provenance')
    if env.get('error'):
        missing.append(str(env['error']))
    if env.get('complete') is not True:
        missing.append('source_incomplete')
    result['pagination'] = {k: env.get(k) for k in ('pages', 'total', 'next_cursor', 'truncated_reason')}
    if env.get('next_cursor') or env.get('truncated_reason'):
        missing.append('source_truncated')
    if env.get('observed_at'):
        _stamp(env['observed_at'])
        result['observed_at'] = env['observed_at']
    else:
        missing.append('observed_at_missing')
    records = []
    dates = set()
    for original in env['records']:
        if not isinstance(original, dict):
            raise ValueError(f'{name}: 每条记录必须是对象')
        if not _scope(original, row):
            continue
        rec = deepcopy(original)
        observed = rec.get('observed_at', env.get('observed_at'))
        if as_of:
            if not observed or _stamp(observed) > as_of:
                continue
            # Period-end is required for aggregate records; never substitute current data.
            ending = rec.get('window_end')
            if ending:
                if _stamp(ending) > as_of:
                    continue
            elif rec.get('date'):
                tz = ZoneInfo(window['tz'] if window else (_one(row, 'tz') or 'UTC'))
                cutoff = datetime.combine(_day(rec['date']) + timedelta(days=1), time(), tz)
                if cutoff > as_of:
                    continue
            elif rec.get('occurred_at'):
                if _stamp(rec['occurred_at']) > as_of:
                    continue
            elif name not in ('ledger', 'actions', 'playbook', 'history'):
                continue
            if rec.get('valid_from') and _stamp(rec['valid_from']) > as_of:
                continue
        if window:
            if rec.get('date'):
                day = _day(rec['date'])
                if not _day(window['from']) <= day <= _day(window['to']):
                    continue
                dates.add(str(day))
            elif rec.get('window_start') and rec.get('window_end'):
                start, end = _stamp(rec['window_start']), _stamp(rec['window_end'])
                if start < _stamp(window['start_inclusive']) or end > _stamp(window['end_exclusive']):
                    continue
            elif rec.get('occurred_at'):
                if not _stamp(window['start_inclusive']) <= _stamp(rec['occurred_at']) < _stamp(window['end_exclusive']):
                    continue
            else:
                missing.append('record_window_missing')
                continue
        if _one(row, 'keyword') and str(_one(row, 'keyword')) not in json.dumps(rec, ensure_ascii=False):
            continue
        rec.setdefault('observed_at', observed)
        records.append(rec)
    if as_of and not records:
        missing.append('history_unavailable')
    if window and name in ('ads_stats', 'ads_expense', 'ops_metrics'):
        expected = (_day(window['to']) - _day(window['from'])).days + 1
        result['coverage'] = {'visible_days': len(dates), 'expected_days': expected, 'dates': sorted(dates)}
        if len(dates) != expected:
            missing.append('missing_days')
    result['records'] = records
    result['missing_reasons'] = sorted(set(missing))
    result['complete'] = not result['missing_reasons']
    return result


def _product(data, row, required=False):
    keys = [k for k in ('sku', 'offer_id', 'product_id') if _ident(row, k) is not None]
    if required and not keys:
        raise ValueError('需要 sku、offer_id 或 product_id')
    if not keys:
        return None, None
    products = data.get('products', [])
    if not isinstance(products, list) or any(not isinstance(p, dict) for p in products):
        raise ValueError('products 必须是对象列表')
    matches = [p for p in products if str(p.get('store')) == _ident(row, 'store') and all(str(p.get(k, '')) == _ident(row, k) for k in keys)]
    if len(matches) != 1:
        return None, 'product_ownership_unknown_or_identifiers_conflict'
    return deepcopy(matches[0]), None


def _result(command, row, window, as_of, sources):
    return {'status': 'ok' if all(s['complete'] for s in sources) else 'partial',
            'version': 1, 'command': command, 'store': _ident(row, 'store'),
            'row_id': row.get('row_id'), 'window': window,
            'as_of': as_of.isoformat() if as_of else None, 'sources': sources,
            'missing_reasons': sorted({r for s in sources for r in s['missing_reasons']}),
            'next_step': '提供同店同窗口完整的授权本地快照；本模块不采集、不创建报表、不发送请求'}


def _blocked(base, reason):
    base.update(status='blocked')
    base['missing_reasons'] = sorted(set(base.get('missing_reasons', []) + [reason]))
    return base


def _page(base, row, records):
    limit = _one(row, 'limit') or 100
    try:
        limit_int = int(limit)
        pages = int(_one(row, 'max_pages') or 1)
        cursor = int(_one(row, 'cursor') or '0')
        if str(limit_int) != str(limit) or limit_int < 1 or pages < 1 or cursor < 0:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('limit/max_pages 必须为正整数，cursor 必须为非负整数本地偏移') from None
    capacity = limit_int * pages
    base['records'] = records[cursor:cursor + capacity]
    end = cursor + len(base['records'])
    truncated = end < len(records)
    base['pagination'] = {'pages_fetched': (len(base['records']) + limit_int - 1) // limit_int,
                          'total': len(records), 'total_basis': 'filtered_local_snapshot',
                          'next_cursor': str(end) if truncated else None,
                          'truncated_reason': 'local_page_limit' if truncated else None}
    if truncated and base['status'] == 'ok':
        base['status'] = 'partial'
    return base


def _require(row, *keys):
    for key in keys:
        _one(row, key, True)


def _comparison(source, baseline, control=None):
    # Preserve original denominators and currencies; no invented profit or causal formula.
    return {'current': source['records'], 'baseline': baseline['records'],
            'control': control['records'] if control else None,
            'incremental_orders': None,
            'causal_claim': False,
            'reason': 'observational_only; attribution_is_not_incrementality',
            'alignment_required': ['tz', 'window', 'stock', 'price', 'missing_days', 'currency', 'denominators']}


def handle(command, options, row, data):
    if command not in COMMANDS:
        raise ValueError('未知 growth 命令')
    row = {**options, **row}
    if COMMANDS[command]['mode'] == 'R' and row.get('apply'):
        raise ValueError('只读命令禁止 apply')
    _ident(row, 'store', True)
    for k in ('campaign_id', 'sku', 'offer_id', 'product_id', 'shop_id', 'report_id'):
        _ident(row, k)
    window = _window(row)
    as_of = _stamp(_one(row, 'as_of')) if row.get('as_of') else None
    domain, verb = command.split()
    if command == 'ops history' and not as_of:
        raise ValueError('历史回放必须提供 as_of')
    if row.get('include'):
        include = _csv(row['include'])
    else:
        include = None
    data = _load(row, data)
    read = lambda name, r=row, w=window: _read(data, name, r, w, as_of)
    if domain == 'ads' and COMMANDS[command]['mode'] == 'W':
        return _write_preview(command, verb, row, data, read, window, as_of)
    if domain == 'ads':
        if verb in ('inspect', 'products', 'limits', 'compare', 'increment', 'health'):
            _require(row, 'campaign_id')
        if verb in ('stats', 'expense', 'attribution'):
            _require(row, 'level')
            if _one(row, 'level') not in ('campaign', 'sku', 'phrase'):
                raise ValueError('level 必须为 campaign/sku/phrase')
        name = {'list': 'campaigns', 'inspect': 'campaigns', 'products': 'campaign_members',
                'limits': 'ads_limits', 'stats': 'ads_stats', 'expense': 'ads_expense',
                'attribution': 'ads_attribution'}.get(verb, 'ads_stats')
        source = read(name)
        if verb in ('stats', 'expense', 'attribution'):
            source['records'] = [r for r in source['records'] if r.get('level') == _one(row, 'level')]
        sources = [source]
        if verb in ('compare', 'increment', 'health'):
            _require(row, 'baseline_from', 'baseline_to')
            baseline = read(name, row, _window(row, 'baseline_'))
            stock, prices = read('stock'), read('prices')
            sources += [baseline, stock, prices]
            control = None
            if row.get('control'):
                control_row = dict(row, campaign_id=_ident(row, 'control'))
                control = read(name, control_row, window)
                sources.append(control)
            base = _result(command, row, window, as_of, sources)
            base['comparison'] = _comparison(source, baseline, control)
            base['alignment'] = {'stock': stock['records'], 'prices': prices['records'],
                                 'rules': row.get('rules'), 'automatic_action': False}
            if verb == 'increment' and control is None:
                base['status'] = 'partial'
                base['missing_reasons'].append('control_unavailable')
            return base
        base = _result(command, row, window, as_of, sources)
        if verb in ('stats', 'attribution', 'expense'):
            base['metric_policy'] = 'orders/modelOrders/sales/expense 原值分列；不相加，不跨层归因，缺值为未知'
        return _page(base, row, source['records'])
    if domain == 'analytics':
        _require(row, 'shop_id')
        if window is None:
            raise ValueError('analytics 必须提供 from/to')
        if verb == 'funnel':
            if row.get('confirm_report_access') is not True:
                return _blocked(_result(command, row, window, as_of, []), 'report_access_confirmation_required; requests=0')
            access = read('report_access')
            base = _result(command, row, window, as_of, [access])
            allowed = access['complete'] and len(access['records']) == 1 and access['records'][0].get('allowed') is True
            if not allowed:
                return _blocked(base, 'account_shop_subscription_or_report_access_unverified; requests=0')
            funnel = read('funnel')
            base = _result(command, row, window, as_of, [access, funnel])
            base['shop_totals'] = [r for r in funnel['records'] if r.get('scope') == 'shop']
            base['sku_metrics'] = [r for r in funnel['records'] if r.get('scope') == 'sku']
            base['policy'] = '独立店铺总计；禁止加总跨SKU人数；previous_period 不视为对照'
            return base
        _require(row, 'sku')
        product, error = _product(data, row, True)
        if error:
            return _blocked(_result(command, row, window, as_of, []), error)
        source = read('keywords' if verb == 'keywords' else 'search')
        base = _result(command, row, window, as_of, [source])
        base['product'] = product
        base['collection'] = {'requested': row.get('collect') is True, 'requests_sent': 0,
                              'reason': 'local_only; existing_adapter_not_connected'}
        # Keyword snapshots must cover the exact requested interval, not a smaller subset.
        expected_start, expected_end = _stamp(window['start_inclusive']), _stamp(window['end_exclusive'])
        valid = []
        for rec in source['records']:
            if not rec.get('window_start') or not rec.get('window_end') or _stamp(rec['window_start']) != expected_start or _stamp(rec['window_end']) != expected_end:
                base['status'] = 'partial'
                base['missing_reasons'].append('snapshot_window_mismatch')
            else:
                valid.append(rec)
        if verb == 'keywords':
            env = data.get('growth', {}).get('keywords', {})
            total = env.get('total_words')
            if total is None or total != len(valid) or not isinstance(env.get('pages'), int):
                base['status'] = 'partial'
                base['missing_reasons'].append('keyword_total_or_pages_unverified')
        after = _window(row, 'after_')
        if after:
            later = read('keywords' if verb == 'keywords' else 'search', row, after)
            base['sources'].append(later)
            if not later['complete']:
                base['status'] = 'partial'
            def by_word(records):
                out = {}
                for rec in records:
                    word = rec.get('word')
                    if not isinstance(word, str) or word in out:
                        raise ValueError('逐词快照需要唯一原词 word；不得标准化后合并')
                    out[word] = rec
                return out
            left, right = by_word(valid), by_word(later['records'])
            base['word_comparison'] = [{'word': w, 'before': left.get(w), 'after': right.get(w)} for w in sorted(left.keys() | right.keys())]
        return _page(base, row, valid)
    if domain == 'market':
        _require(row, 'source')
        if verb == 'search':
            _require(row, 'query')
        else:
            _require(row, 'target_sku')
        source = read('market_' + verb)
        source['records'] = [r for r in source['records'] if r.get('source') == _one(row, 'source')]
        base = _result(command, row, window, as_of, [source])
        records = []
        for rec in source['records']:
            rec.setdefault('placement', 'unknown')
            rec.setdefault('region', None)
            if rec.get('rank_type') not in ('organic', 'advertising'):
                rec['rank_type'] = 'unknown'
            if rec.get('region') is None:
                base['status'] = 'partial'
                base['missing_reasons'].append('sampling_region_unknown')
            records.append(rec)
        base['policy'] = '前台/竞品/自店分源；统计位不是自然位；搜索成交不是广告归因'
        return _page(base, row, records)
    if verb in ('ledger', 'actions', 'playbook', 'history'):
        source = read(verb)
        base = _result(command, row, window, as_of, [source])
        return _page(base, row, source['records'])
    allowed = {'ops_metrics', 'history', 'keywords', 'ads_stats', 'stock', 'prices', 'actions'}
    names = include or ['ops_metrics']
    if set(names) - allowed:
        raise ValueError('未知 include 来源: ' + ','.join(sorted(set(names) - allowed)))
    if verb == 'batch':
        _require(row, 'batch')
    sources = [read(name) for name in names]
    base = _result(command, row, window, as_of, sources)
    base['groups'] = {name: {'new': [r for r in s['records'] if r.get('cohort') == 'new'],
                            'existing': [r for r in s['records'] if r.get('cohort') == 'existing'],
                            'unknown': [r for r in s['records'] if r.get('cohort') not in ('new', 'existing')],
                            'card_totals': [r for r in s['records'] if r.get('scope') == 'card']} for name, s in zip(names, sources)}
    base['policy'] = '只展示已知日，不外推；状态回执与经营效果分列；整卡总计为独立记录，不加总人数'
    if verb == 'compare':
        _require(row, 'baseline_from', 'baseline_to')
        baseline = [read(n, row, _window(row, 'baseline_')) for n in names]
        base['sources'] += baseline
        base['comparison'] = [_comparison(a, b) for a, b in zip(sources, baseline)]
        if any(not s['complete'] for s in baseline):
            base['status'] = 'partial'
    return base


def _write_preview(command, verb, row, data, read, window, as_of):
    """One deterministic business request, no provider endpoints or credentials."""
    if as_of:
        return _blocked(_result(command, row, window, as_of, []), 'historical_snapshot_not_valid_for_write')
    _require(row, 'store')
    if verb == 'create':
        _require(row, 'title', 'strategy', 'budget', 'period', 'currency')
    else:
        _require(row, 'campaign_id')
    if verb in ('add', 'remove', 'bid'):
        _require(row, 'sku')
    if verb == 'bid':
        _require(row, 'bid', 'unit')
    if verb == 'budget':
        _require(row, 'budget', 'period', 'currency')
    for key in ('budget', 'bid'):
        if row.get(key) is not None:
            _number(_one(row, key), key)
    if row.get('currency') and (len(str(_one(row, 'currency'))) != 3 or not str(_one(row, 'currency')).isalpha() or not str(_one(row, 'currency')).isupper()):
        raise ValueError('currency 必须为三位大写币种')
    campaign_row = dict(row)
    for k in ('sku', 'offer_id', 'product_id', 'state', 'strategy'):
        campaign_row.pop(k, None)
    campaign_source = read('campaigns', campaign_row, None)
    sources = [campaign_source]
    base = _result(command, row, window, as_of, sources)
    base['requests_sent'] = 0
    if not campaign_source['complete']:
        return _blocked(base, 'complete_campaign_snapshot_required')
    caps = data.get('growth', {}).get('capabilities', {})
    if not isinstance(caps, dict):
        raise ValueError('capabilities 必须是对象')
    storecaps = caps.get(_ident(row, 'store'), {})
    if not isinstance(storecaps, dict):
        raise ValueError('店铺 capabilities 必须是对象')
    if verb == 'create':
        if storecaps.get('create_inactive_only') is not True:
            return _blocked(base, 'cannot_prove_inactive_creation_without_side_effects')
        if any(c.get('title') == _one(row, 'title') for c in campaign_source['records']):
            return _blocked(base, 'duplicate_campaign_title')
        before = None
        after = {k: _one(row, k) for k in ('title', 'strategy', 'budget', 'period', 'currency')}
        after.update(state='inactive', members=[])
        impact = {'members': [], 'scope': 'new_inactive_campaign', 'side_effects': ['create_inactive_campaign_only']}
        revision = storecaps.get('revision')
    else:
        campaigns = campaign_source['records']
        if len(campaigns) != 1:
            return _blocked(base, 'campaign_not_found_or_ambiguous')
        campaign = campaigns[0]
        revision = campaign.get('revision')
        if not revision:
            return _blocked(base, 'campaign_revision_required')
        before = deepcopy(campaign)
        after = deepcopy(campaign)
        # Enumerate ALL members without sku filtering; shared-group changes must not expand scope.
        member_row = {'store': row['store'], 'campaign_id': row['campaign_id']}
        members_source = read('campaign_members', member_row, None)
        sources.append(members_source)
        base['sources'] = sources
        members = members_source['records']
        if not members_source['complete']:
            return _blocked(base, 'complete_member_inventory_required')
        if campaign.get('member_count') is None or campaign['member_count'] != len(members):
            return _blocked(base, 'member_count_mismatch_or_unknown')
        if len({m.get('sku') for m in members}) != len(members) or any(not m.get('sku') for m in members):
            return _blocked(base, 'ambiguous_campaign_members')
        impact = {'members': [m['sku'] for m in members], 'scope': 'campaign', 'side_effects': [verb]}
        if verb in ('add', 'remove', 'bid'):
            product, error = _product(data, row, True)
            if error:
                return _blocked(base, error)
            if campaign.get('control_granularity') != 'sku':
                # This is an impact warning, NOT approval for a group action.
                # Return only object references, never arbitrary fixture fields.
                base['impact'] = {
                    'members': [m['sku'] for m in members],
                    'scope': 'blocked_campaign_wide_effect',
                    'campaign_id': _ident(row, 'campaign_id'),
                    'requested_scope': 'single_sku',
                    'requested_sku': _ident(row, 'sku'),
                    'side_effects': [],
                    'requests_sent': 0,
                }
                base['sources'] = [
                    {k: deepcopy(source[k]) for k in (
                        'source', 'kind', 'platform_verified', 'observed_at',
                        'complete', 'missing_reasons', 'window') if k in source}
                    | {'records': [
                        {k: rec[k] for k in ('store', 'campaign_id', 'sku') if k in rec}
                        for rec in source['records']
                    ]}
                    for source in sources
                ]
                return _blocked(base, 'shared_campaign_single_sku_control_unavailable; no_group_fallback')
            member = next((m for m in members if str(m['sku']) == _ident(row, 'sku')), None)
            if verb == 'add' and member is not None:
                base.update(status='skipped', reason='already_member')
                return base
            if verb in ('remove', 'bid') and member is None:
                return _blocked(base, 'sku_not_campaign_member')
            impact = {'members': [_ident(row, 'sku')], 'scope': 'single_sku', 'side_effects': [verb]}
            before = deepcopy(member)
            after = None if verb == 'remove' else {'sku': _ident(row, 'sku')} if verb == 'add' else deepcopy(member)
            if verb == 'bid' or (verb == 'add' and row.get('bid') is not None):
                _require(row, 'bid', 'unit')
                limits = read('ads_limits', row, None)
                sources.append(limits)
                applicable = [r for r in limits['records'] if r.get('unit') == _one(row, 'unit')]
                if not limits['complete'] or len(applicable) != 1 or applicable[0].get('min_bid') is None:
                    return _blocked(base, 'bid_unit_or_minimum_unverified')
                if _number(_one(row, 'bid'), 'bid') < _number(applicable[0]['min_bid'], 'min_bid', False):
                    raise ValueError('bid 低于最低出价')
                after.update(bid=str(_one(row, 'bid')), unit=_one(row, 'unit'))
            elif verb == 'add':
                return _blocked(base, 'explicit_initial_bid_and_unit_required')
        elif verb == 'budget':
            if campaign.get('currency') != _one(row, 'currency') or campaign.get('period') != _one(row, 'period'):
                return _blocked(base, 'budget_currency_or_period_mismatch')
            after['budget'] = str(_one(row, 'budget'))
        elif verb == 'activate':
            if campaign.get('state') not in ('inactive', 'paused'):
                return _blocked(base, 'campaign_state_not_activatable')
            if not members or any(m.get('sellable_stock') is None or _number(m['sellable_stock'], 'sellable_stock', False) <= 0 for m in members):
                return _blocked(base, 'member_stock_not_verified_positive')
            after['state'] = 'active'
        elif verb == 'deactivate':
            if any(row.get(k) is not None for k in ('sku', 'offer_id', 'product_id')):
                return _blocked(base, 'single_sku_stop_must_not_expand_to_campaign')
            if campaign.get('state') not in ('active', 'inactive', 'paused'):
                return _blocked(base, 'campaign_state_unknown')
            after['state'] = 'inactive'
    if not revision:
        return _blocked(base, 'snapshot_revision_required')
    if before == after:
        base.update(status='skipped', reason='no_change')
        return base
    base.update(status='preview', before=before, after=after, impact=impact,
                request={'action': command, 'store': _ident(row, 'store'),
                         'campaign_id': _ident(row, 'campaign_id'),
                         'sku': _ident(row, 'sku') if verb in ('add', 'remove', 'bid') else None,
                         'expected_revision': revision, 'target': after},
                dependencies={'complete': True, 'snapshot_only': True, 'revalidation_required': True},
                verification={'read': 'ads inspect / ads products / ads limits',
                              'required': 'ID、成员、状态、币种、周期、出价逐项回读；未生效返回 pending'},
                recovery='业务恢复需新预览和授权；本模块无传输；生产能力及新鲜度未实测')
    return base
