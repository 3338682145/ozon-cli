"""One-accrual-per-row compatibility view; never a native transaction ledger.

Transport choice belongs exclusively to collect_accruals. This adapter neither
selects a provider nor retries, and never invokes the retired v3 transaction API.
"""
from .seller_finance import _scalar
from .accruals import collect_accruals

SOURCE_BASIS = 'seller_accrual_projection'
CALENDAR = 'Europe/Moscow'


def collect_projection(opts, store, limit, max_pages):
    # Transaction-type enums from v3 cannot be translated into accrual categories.
    # In particular, a posting-only read cannot enumerate a bounded daily source.
    for key in ('posting', 'type', 'scheme', 'campaign_id', 'action_id',
                'warehouse_id', 'status', 'reason', 'date_field'):
        if opts.get(key) is not None:
            raise ValueError('accrual projection does not support ' + key + ' filter')
    currency = _scalar(opts, 'currency')
    if currency is not None and not currency.strip():
        raise ValueError('currency must be nonempty')
    zone = _scalar(opts, 'tz', CALENDAR) or CALENDAR
    # Do not turn another calendar's business days into Moscow daily requests.
    # The underlying collector reports unsupported zones with zero requests.
    effective = {**opts, 'tz': zone}
    data, meta = collect_accruals(effective, store, limit, max_pages)
    env = data['finance'].pop('accruals')
    data['finance']['transactions'] = env
    meta['source_basis'] = env['source_basis'] = SOURCE_BASIS
    meta['source_calendar'] = env['source_calendar'] = CALENDAR
    meta['timezone_defaulted'] = env['timezone_defaulted'] = opts.get('tz') is None
    if isinstance(meta.get('window'), dict):
        meta['window']['timezone_defaulted'] = opts.get('tz') is None
    meta['native_transaction_equivalence'] = False
    meta['coverage']['transactions_inferred'] = False
    meta['coverage']['sku_allocation_performed'] = False
    meta['projection_notice'] = (
        'Daily Seller accrual rows, not the complete native v3 transaction ledger; '
        'accrual_id is not transaction_id; no product allocation performed.')
    for record in env['rows']:
        record['category'] = record['type']
        record['source_basis'] = SOURCE_BASIS
        record['source'] = meta['source']
        record['source_operation_id'] = 'GetFinanceAccrualByDay'
    if currency is not None:
        # Filtering is local and exact, after bounded source collection; partial
        # source coverage remains partial even when no matching row was fetched.
        meta['coverage']['source_returned'] = len(env['rows'])
        env['rows'] = [r for r in env['rows'] if r['currency'] == currency]
        meta['coverage']['returned'] = len(env['rows'])
        meta['filters'] = {'currency': currency, 'basis': 'exact_local_source_value'}
    if 'seller_schema_rejected' in meta['missing_reasons']:
        meta['next_step'] = (
            'MCP rejected the daily accrual schema. Review the read adapter/schema '
            'or explicitly select OZON_CLI_ACCRUAL_TRANSPORT=direct for a new '
            'invocation; no automatic transport switch or retry was performed.')
    return data, meta
