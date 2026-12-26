"""Explicit read-only adapter routing. No transport or fixture fallback here."""
from datetime import datetime, timezone
import importlib

ADAPTERS = {
    'seller': ('catalog_reads', 'trade_reads', 'order_reads', 'finance_reads'),
    'ozondata': ('history_reads',),
    'performance': ('ad_reads',),
}


# Only commands whose Seller adapter consumes --cursor remotely. Local-only
# commands and other providers retain their original pagination semantics.
SELLER_REMOTE_PAGINATION = frozenset({
    'product list', 'warehouse list', 'promo candidates', 'promo members',
    'supply list', 'order list', 'order unfulfilled', 'order export',
    'return list', 'return reconcile', 'finance transactions', 'finance cashflow',
    'finance accruals', 'finance export',
})


LOCAL_READ_OPTIONS = frozenset({
    'source', 'fixture', 'snapshot', 'baseline', 'base_snapshot',
    'plan', 'patch', 'draft', 'expected', 'mapping', 'manifest',
    'evidence', 'assets', 'asset_dir', 'costs', 'rates', 'rules',
    'statement', 'scenarios', 'actual', 'file', 'files',
    'inbound_plan', 'refs', 'facts', 'params_file',
    'archive_kind', 'archive_store', 'basis', 'pad_days', 'fx_source', 'form',
})


def has_local_read_options(values, *, allow_source=False):
    return any((key in LOCAL_READ_OPTIONS and not (allow_source and key == 'source'))
               or key.endswith('_file') for key in values)


def guard(command, mode, options, rows, data):
    """Return a public rejection reason, or None; run before importing adapters."""
    if 'live' not in options:
        return None
    if command == 'api doctor':
        from .seller_doctor_reads import validate
        return validate(command, mode, options, rows, data)
    if options['live'] not in ADAPTERS:
        return '--live 只支持 seller|ozondata|performance'
    if mode != 'R' or any(k in options for k in ('apply', 'simulate', 'confirm_stdin')):
        return 'live 仅允许 R，只读来源不得用于写入或预览'
    if len(rows) != 1 or not isinstance(options.get('store'), str) or not options['store'].strip():
        return 'live 必须显式单店且只限一行'
    row = rows[0]
    if row.get('store') != options['store'] or row.get('_store_mismatch'):
        return 'live 店铺范围不符'
    # Input rows may label an invocation, but must never supply or replace the
    # explicitly approved CLI routing, identity, or query parameters.
    if any(k != 'row_id' and (k not in options or value != options[k])
           for k, value in row.items()):
        return 'live 行不得覆盖来源、身份或查询参数；请在 CLI 显式指定'
    if data or has_local_read_options(options) or has_local_read_options(row):
        return 'live 禁止混用离线文件、fixture、source 或快照'
    if options['live'] != 'ozondata':
        if any(k in row for k in ('as_of', 'baseline_from', 'baseline_to')):
            return '当前只读源不支持历史回放，请使用 ozondata'
    elif not row.get('as_of'):
        return 'ozondata 必须显式 --as-of，缺历史不得回退当前值'
    # Date windows may end within the cutoff business day; adapters must still
    # enforce exact observation/window timestamps, not substitute current data.
    from .cli import _stamp, _day, default_timezone
    from zoneinfo import ZoneInfo
    cutoff = _stamp(row['as_of']) if row.get('as_of') else datetime.now(timezone.utc)
    for key in ('to', 'baseline_to'):
        if key in row and _day(row[key]) > cutoff.astimezone(ZoneInfo(row.get('tz', default_timezone(command, options)))).date():
            return 'live 查询窗口不得晚于截止时间'
    if cutoff > datetime.now(timezone.utc):
        return 'live 禁止未来 as-of'
    if command == 'inspect sku':
        from .inspect_reads import validate
        try:
            validate(options, row)
        except ValueError as exc:
            return str(exc)
    return None


def _meta(source, reason, status='blocked'):
    return {'source': source, 'status': status, 'missing_reasons': [reason],
            'observed_at': datetime.now(timezone.utc).isoformat()}


def _has_data(value):
    if isinstance(value, dict):
        return any(_has_data(v) for k, v in value.items()
                   if k not in {'source', 'sources', 'status', 'observed_at', 'missing_reasons', 'meta', 'pages'})
    if isinstance(value, list):
        return any(_has_data(item) for item in value)
    return value is not None and value != ''


def collect(command, options, row):
    source = options['live']
    if command == 'api doctor':
        from .seller_doctor_reads import collect as collect_doctor
        return collect_doctor(command, options, row)
    # Fixed composition route, never dynamically selected by CLI/file content.
    names = ('core.inspect_reads',) if command == 'inspect sku' and source == 'seller' else ADAPTERS[source]
    for name in names:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        commands = getattr(module, 'COMMAND_SET', None)
        if not isinstance(commands, (set, frozenset)) or command not in commands:
            continue
        try:
            data, meta = module.collect(command, dict(options), dict(row))
            if (not isinstance(data, dict) or not isinstance(meta, dict)
                    or not isinstance(meta.get('source'), str) or not meta['source'].strip()
                    or meta.get('status') not in {'ok', 'partial', 'blocked', 'failed'}
                    or not isinstance(meta.get('missing_reasons'), list)
                    or any(not isinstance(v, str) for v in meta['missing_reasons'])):
                raise ValueError('invalid adapter contract')
            from .cli import _stamp, _canonical
            observed = _stamp(meta.get('observed_at'))
            # Contract requires UTC, not just an arbitrary timezone offset.
            if not meta['observed_at'].endswith(('Z', '+00:00')):
                raise ValueError('non UTC observation')
            _canonical((data, meta))
            # Finance adapters keep the remote page token in their dataset
            # envelope, unlike catalog/trade/order adapters. Expose it in the
            # same public read_meta location without changing the snapshot.
            if source == 'seller' and command in {
                    'finance transactions', 'finance cashflow', 'finance accruals', 'finance export'}:
                finance = data.get('finance', {})
                key = 'transactions' if command == 'finance export' else command.split()[1]
                env = finance.get(key, {}) if isinstance(finance, dict) else {}
                if isinstance(env, dict) and 'next_cursor' not in meta:
                    meta = {**meta, 'next_cursor': env.get('next_cursor')}
            if observed > datetime.now(timezone.utc):
                return {}, _meta(name, 'future_observation_rejected')
            # A nonempty history response can contain only timestamps. Filter
            # it before testing business data: cutoff exclusion means missing
            # history, not a permission block. Truly empty responses still block.
            from .cli import filter_history
            had_history = isinstance(data.get('history'), list) and bool(data['history'])
            data, history_meta = filter_history(data, options)
            history_unavailable = (had_history and history_meta is not None
                                   and history_meta.get('status') == 'history_unavailable')
            if history_unavailable and meta['status'] in {'ok', 'partial'}:
                meta = {**meta, 'status': 'partial', 'missing_reasons':
                        list(dict.fromkeys(meta['missing_reasons'] + ['history_unavailable']))}
            elif not _has_data(data) and meta['status'] in {'ok', 'partial'}:
                meta = {**meta, 'status': 'blocked', 'missing_reasons':
                        list(dict.fromkeys(meta['missing_reasons'] + ['no_usable_read_data']))}
            return data, meta
        except Exception:
            # Never print adapter exceptions: they may contain credentials/PII.
            return {}, _meta(name, 'read_adapter_failed_or_invalid_contract', 'failed')
    return {}, _meta(source, 'read_adapter_unavailable_or_command_unsupported')


def merge(payload, meta):
    result = {**payload, 'read_meta': meta}
    result['missing_reasons'] = list(dict.fromkeys(
        payload.get('missing_reasons', []) + meta['missing_reasons']))
    if meta['status'] in {'blocked', 'failed'}:
        result['status'] = meta['status']
    elif meta['status'] == 'partial' and result.get('status') in {'ok', 'skipped'}:
        result['status'] = 'partial'
    return result
