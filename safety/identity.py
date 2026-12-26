"""Local preview identity and operation-scope extraction (no external lookup)."""
PRODUCT_IDS = ('sku', 'offer_id', 'product_id')
OTHER_IDS = ('erp_id', 'posting', 'campaign_id', 'request_id')


def target_scope(command, row, plan):
    product = set()
    other = set()
    scopes = {}
    scope_names = {
        'stock set': ('warehouse_id', 'scheme'),
        'promo join': ('action_id',),
        'promo update': ('action_id',),
        'promo leave': ('action_id',),
        'promo remove-pending': ('action_id', 'auto_add_date'),
    }.get(command, ())
    if command in ('ads add', 'ads remove', 'ads bid'):
        scope_names = ('campaign_id',)

    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in PRODUCT_IDS + OTHER_IDS + scope_names and child is not None:
                    if not isinstance(child, str) or not child:
                        raise ValueError(f'{key} 必须是非空字符串，保留前导零')
                    if key in PRODUCT_IDS:
                        product.add((key, child))
                    if key in OTHER_IDS:
                        other.add((key, child))
                    if key in scope_names:
                        scopes.setdefault(key, set()).add(child)
                elif isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(row)
    for key in ('impact', 'request', 'payload', 'before'):
        visit(plan.get(key))
    # Multiple warehouses/actions in one request are not a single-object scope.
    if any(len(values) != 1 for values in scopes.values()):
        raise ValueError('操作范围不唯一，必须拆分请求')
    scope = tuple((key, tuple(sorted(scopes.get(key, ())))) for key in scope_names)
    if command.startswith('ads ') and command not in ('ads add', 'ads remove', 'ads bid', 'ads create'):
        identities = {item for item in other if item[0] == 'campaign_id'}
    else:
        identities = product or (other - {item for item in other if item[0] in scope_names})
    return identities, scope
