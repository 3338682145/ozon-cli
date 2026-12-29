"""Closed-vocabulary projection of offline contract audit data."""

OPERATIONS = frozenset('''ProductAPI_GetProductInfoList ProductAPI_GetProductAttributesV4
ProductAPI_GetProductInfoStocks ProductAPI_GetProductInfoPrices SellerAPI_SellerInfo
DescriptionCategoryAPI_GetTree DescriptionCategoryAPI_GetAttributes
DescriptionCategoryAPI_GetAttributeValues DescriptionCategoryAPI_SearchAttributeValues
ProductAPI_GetImportProductsInfo ProductAPI_GetProductList ProductAPI_GetProductRatingBySku
Promos ActionsCandidates ActionsProducts WarehouseListV2 SupplyOrderList SupplyOrderGet SupplyOrderBundle
PostingFbsList PostingFboList PostingAPI_GetFboPostingList PostingAPI_GetFboPosting
PostingAPI_GetFbsPostingUnfulfilledList PostingAPI_GetFbsPostingListV3 PostingAPI_GetFbsPostingV3
returnsList FinanceAPI_FinanceCashFlowStatementList FinanceAPI_FinanceTransactionListV3
GetFinanceAccrualByDay GetFinanceAccrualTypes'''.split())
REASONS = frozenset('''swagger_source_unavailable swagger_ambiguous swagger_invalid
swagger_unreadable_or_invalid schema_invalid external_reference_forbidden reference_cycle
reference_unresolved reference_siblings_unverified conditional_schema_unverified
request_body_unverified request_body_ambiguous operation_ambiguous operation_id_mismatch
operation_missing method_mismatch path_mismatch deprecated_unverified operation_deprecated
unknown_required_body_field schema_depth_unverified'''.split())
LIMITATIONS = ('nested_body_constraints_not_verified', 'types_not_verified',
               'live_availability_not_verified', 'permissions_not_verified')


def _choice(value, allowed, default):
    return value if isinstance(value, str) and value in allowed else default


def details(result):
    """Unknown/legacy report shapes retain the launcher's count-only behavior."""
    checks = result.get('checks')
    if not isinstance(checks, list) or not checks or any(
            not isinstance(check, dict) or not isinstance(check.get('operation_id'), str)
            or check['operation_id'] not in OPERATIONS for check in checks):
        return None
    clean = []
    issues = []
    for check in checks:
        op = check['operation_id']
        reasons = check.get('reasons', [check['reason']] if 'reason' in check else [])
        if not isinstance(reasons, list):
            reasons = ['contract_issue']
        reasons = list(dict.fromkeys(_choice(r, REASONS, 'contract_issue') for r in reasons))
        status = _choice(check.get('status'), {'ok', 'partial', 'blocked'}, 'blocked')
        if reasons and status == 'ok':
            status = 'partial'
        clean.append({'operation_id': op, 'status': status,
                      'lifecycle': _choice(check.get('lifecycle'),
                                           {'current', 'deprecated', 'unverified'}, 'unverified'),
                      'request_body_check': _choice(check.get('request_body_check'),
                                                   {'top_level_only', 'unverified'}, 'unverified'),
                      'reasons': reasons})
    for issue in result['issues']:
        if (isinstance(issue, dict) and isinstance(issue.get('operation_id'), str)
                and issue['operation_id'] in OPERATIONS):
            issues.append({'operation_id': issue['operation_id'],
                           'reason': _choice(issue.get('reason'), REASONS, 'contract_issue')})
        else:
            issues.append('contract_issue')
    return {'checks': clean, 'issues': issues, 'limitations': list(LIMITATIONS)}
