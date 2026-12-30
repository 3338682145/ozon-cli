"""Synthetic contract tests. No MCP process, shop, credentials or network."""
from copy import deepcopy
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import contracts as c

OP = 'ProductAPI_GetProductList'
OTHER = 'SellerAPI_SellerInfo'

# Exact installed identities from the supplied ops.txt, not inferred aliases.
ADDED = {
    'ActionsAutoAddProductsListV2': ('seller', 'POST', '/v2/actions/auto-add/products/list', 'read'),
    'SupplyOrderBundle': ('seller', 'POST', '/v1/supply-order/bundle', 'write'),
    'returnsList': ('seller', 'POST', '/v1/returns/list', 'read'),
    'GetFinanceAccrualPostings': ('seller', 'POST', '/v1/finance/accrual/postings', 'read'),
    'RatingAPI_ListFBSRatingIndexPostingsV1': ('seller', 'POST', '/v1/rating/index/fbs/posting/list', 'read'),
    'GetFinanceAccrualByDay': ('seller', 'POST', '/v1/finance/accrual/by-day', 'read'),
    'GetFinanceAccrualTypes': ('seller', 'POST', '/v1/finance/accrual/types', 'read'),
    'PostingAPI_GetFboPosting': ('seller', 'POST', '/v2/posting/fbo/get', 'read'),
    'PostingAPI_GetFbsPostingV3': ('seller', 'POST', '/v3/posting/fbs/get', 'read'),
}


def description(op=OP):
    api, method, path, safety = c.METHODS[op]
    reason = {'safety_reason': c.SUPPLY_BUNDLE_REASON} if op == 'SupplyOrderBundle' else {}
    return {**reason, 'operation_id': op, 'api': api, 'method': method, 'path': path, 'safety': safety,
            'request_schema': {'type': 'object', 'properties': {
                'limit': {'type': 'integer'}, 'filter': {'type': 'object', 'properties': {
                    'status': {'type': 'string'}}}}, 'required': ['limit']},
            'parameters': [], 'response_schemas': {'200': {'type': 'object', 'properties': {
                'result': {'type': 'object', 'properties': {
                    'items': {'type': 'array', 'items': {'type': 'object', 'properties': {
                        'id': {'type': 'integer'}, 'description': {'type': 'string'}}}},
                    'last_id': {'type': 'string'}, 'has_next': {'type': 'boolean'}}}}}}}


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.d = description()
        self.asset = {'version': 1, 'methods': {
            OP: c._description(OP, self.d), OTHER: c._description(OTHER, description(OTHER))}}
        self.permissions = {op: list(row[:3]) for op, row in c.METHODS.items()
                            if row[-1] == 'read'}
        def read(name):
            return deepcopy(self.asset if name == 'contracts.json' else self.permissions)
        self.reader = patch.object(c, '_read', side_effect=read)
        self.reader.start()
        self.addCleanup(self.reader.stop)
        self.approval = patch('gateway.approved', return_value=True)
        self.approval.start()
        self.addCleanup(self.approval.stop)

    def reject(self, change):
        d = deepcopy(self.d)
        change(d)
        with self.assertRaises(ValueError):
            c.require(OP, d)

    def test_fixed_inventory(self):
        self.assertEqual(len(c.METHODS), 44)
        self.assertNotIn('PromosProductsActivate', c.METHODS)
        self.assertNotIn('ActionsProductsDeactivate', c.METHODS)
        self.assertEqual(c.METHODS['ActionsProductsUpdate'], (
            'seller', 'POST', '/v1/actions/products/update', 'write'))
        self.assertEqual(c.METHODS['ActionsCandidates'][-1], 'write')
        self.assertEqual(c.METHODS['DeleteProducts'][-1], 'destructive')

    def test_added_exact_contracts_keep_all_validation(self):
        for op, identity in ADDED.items():
            with self.subTest(op=op):
                self.assertEqual(c.METHODS[op], identity)
                d = description(op)
                with self.assertRaisesRegex(ValueError, 'baseline_missing'):
                    c.require(op, d)
                self.asset['methods'][op] = c._description(op, d)
                c.require(op, d)
                for key in ('operation_id', 'api', 'method', 'path', 'safety'):
                    changed = deepcopy(d)
                    changed[key] = 'changed'
                    with self.assertRaisesRegex(ValueError, 'identity_or_permission_changed'):
                        c.require(op, changed)
                changed = deepcopy(d)
                changed['request_schema']['required'].append('filter')
                with self.assertRaisesRegex(ValueError, 'new_required'):
                    c.require(op, changed)
                changed = deepcopy(d)
                changed['response_schemas']['200']['properties']['result']['properties'].pop('last_id')
                with self.assertRaisesRegex(ValueError, 'consumed_field_missing'):
                    c.require(op, changed)

    def test_bundle_is_write_contract_not_read_permission(self):
        op = 'SupplyOrderBundle'
        self.assertNotIn(op, self.permissions)
        d = description(op)
        self.asset['methods'][op] = c._description(op, d)
        g = Mock()
        g.describe.return_value = d
        self.assertTrue(c.check(g, op)['complete'])
        # A stale permission must not turn this metadata write into a generic read.
        self.permissions[op] = list(ADDED[op][:3])
        result = c.check(g, op)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'][0]['code'], 'permissions_mismatch')
        self.assertEqual(result['errors'][0]['path'], '/safety')
        g.call.assert_not_called()
        g.submit.assert_not_called()

    def test_added_reads_require_permissions(self):
        for op, identity in ADDED.items():
            if identity[-1] != 'read':
                continue
            with self.subTest(op=op):
                d = description(op)
                self.asset['methods'][op] = c._description(op, d)
                g = Mock()
                g.describe.return_value = d
                self.assertTrue(c.check(g, op)['complete'])
                self.permissions.pop(op)
                self.assertEqual(c.check(g, op)['errors'], [{
                    'operation_id': op, 'code': 'permissions_missing',
                    'path': '/permissions.json/' + op}])
                g.call.assert_not_called()
                g.submit.assert_not_called()

    def test_removed_promotion_writes_are_rejected(self):
        for op, path in (
                ('PromosProductsActivate', '/v1/actions/products/activate'),
                ('ActionsProductsDeactivate', '/v2/actions/products/deactivate')):
            with self.subTest(op=op):
                d = {**deepcopy(self.d), 'operation_id': op, 'api': 'seller',
                     'method': 'POST', 'path': path, 'safety': 'write'}
                # Even a leftover permission cannot authorize a removed write.
                self.permissions[op] = ['seller', 'POST', path]
                with self.assertRaisesRegex(ValueError, 'unknown_operation'):
                    c.require(op, d)
                g = Mock()
                g.describe.return_value = d
                self.assertFalse(c.check(g, op)['complete'])
                g.call.assert_not_called()
                g.submit.assert_not_called()

    def test_promotion_update_remains_available(self):
        op = 'ActionsProductsUpdate'
        d = description(op)
        self.asset['methods'][op] = c._description(op, d)
        c.require(op, d)
        g = Mock()
        g.describe.return_value = d
        self.assertTrue(c.check(g, op)['complete'])
        g.describe.assert_called_once_with(op)
        g.call.assert_not_called()
        g.submit.assert_not_called()

    def test_exact_and_annotation_changes(self):
        c.require(OP, deepcopy(self.d))
        self.d['request_schema']['description'] = 'new documentation'
        c.require(OP, self.d)

    def test_optional_fields_nested_and_top_level(self):
        self.d['request_schema']['properties']['optional'] = {'type': 'string'}
        result = self.d['response_schemas']['200']['properties']['result']
        result['properties']['optional'] = {'type': 'integer'}
        c.require(OP, self.d)

    def test_new_required_and_nested_required_rejected(self):
        self.reject(lambda d: d['request_schema']['required'].append('filter'))
        self.reject(lambda d: d['request_schema']['properties']['filter'].update(required=['status']))

    def test_missing_consumed_and_pagination_fields(self):
        for field in ('items', 'last_id', 'has_next'):
            with self.subTest(field=field):
                self.reject(lambda d: d['response_schemas']['200']['properties']['result']['properties'].pop(field))
        self.reject(lambda d: d['request_schema']['properties'].pop('limit'))

    def test_type_nested_array_item_and_nullable_changes(self):
        self.reject(lambda d: d['request_schema']['properties']['limit'].update(type='string'))
        self.reject(lambda d: d['response_schemas']['200']['properties']['result']['properties']['items']['items']['properties']['id'].update(type='string'))
        self.reject(lambda d: d['request_schema']['properties']['limit'].update(nullable=True))

    def test_property_named_description_is_preserved(self):
        self.reject(lambda d: d['response_schemas']['200']['properties']['result']['properties']['items']['items']['properties'].pop('description'))

    def test_identity_and_permissions(self):
        for key in ('operation_id', 'api', 'method', 'path', 'safety'):
            with self.subTest(key=key):
                self.reject(lambda d: d.update({key: 'changed'}))

    def test_missing_schema_not_accepted(self):
        for key in ('request_schema', 'parameters', 'response_schemas'):
            with self.subTest(key=key):
                self.reject(lambda d: d.pop(key))

    def test_no_learning_missing_or_changed_baseline(self):
        saved = deepcopy(self.asset)
        self.reject(lambda d: d['request_schema']['properties']['limit'].update(type='string'))
        self.assertEqual(self.asset, saved)
        self.asset['methods'].pop(OP)
        with self.assertRaisesRegex(ValueError, 'baseline_missing'):
            c.require(OP, self.d)

    def test_parameter_order_optional_addition_and_required(self):
        self.d['parameters'] = [{'in': 'path', 'name': 'campaignId', 'required': True,
                                 'schema': {'type': 'integer'}}]
        self.asset['methods'][OP] = c._description(OP, self.d)
        self.d['parameters'].insert(0, {'in': 'query', 'name': 'optional', 'required': False,
                                       'schema': {'type': 'string'}})
        c.require(OP, self.d)
        self.d['parameters'][0]['required'] = True
        with self.assertRaisesRegex(ValueError, 'new_required_parameter'):
            c.require(OP, self.d)

    def test_reentrant_concurrent_checks_do_not_mutate_assets(self):
        from concurrent.futures import ThreadPoolExecutor
        saved = deepcopy(self.asset)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: c.require(OP, deepcopy(self.d)), range(16)))
        self.assertEqual(results, [None] * 16)
        self.assertEqual(self.asset, saved)

    def test_response_required_removed(self):
        self.d['response_schemas']['200']['required'] = ['result']
        self.asset['methods'][OP] = c._description(OP, self.d)
        self.d['response_schemas']['200'].pop('required')
        with self.assertRaisesRegex(ValueError, 'required_removed'):
            c.require(OP, self.d)

    def test_unknown_manual_read_pending(self):
        op = 'ManualRead'
        self.permissions[op] = ['seller', 'POST', '/v1/manual/read']
        d = {'operation_id': op, 'api': 'seller', 'method': 'POST',
             'path': '/v1/manual/read', 'safety': 'read'}
        c.require(op, d)  # Existing three-part authorization, no invented schema.
        g = Mock()
        g.describe.return_value = d
        result = c.check(g, op)
        self.assertFalse(result['complete'])
        self.assertEqual(result['meta']['baseline_pending'], [op])
        d['safety'] = 'write'
        with self.assertRaises(ValueError):
            c.require(op, d)
        self.permissions.clear()
        d['safety'] = 'read'
        with self.assertRaises(ValueError):
            c.require(op, d)

    def test_check_complete_and_permission_mismatch(self):
        g = Mock()
        g.describe.return_value = self.d
        self.assertTrue(c.check(g, OP)['complete'])
        self.permissions[OP][2] = '/changed'
        result = c.check(g, OP)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'][0]['code'], 'permissions_mismatch')

    def test_deprecated_available_is_warning_only_and_does_not_learn(self):
        saved = deepcopy(self.asset)
        self.d.update(deprecated=True, deprecation_note='Use the documented successor after review.')
        original = deepcopy(self.d)
        g = Mock()
        g.describe.return_value = self.d
        for _ in range(2):
            c.require(OP, self.d)
            result = c.check(g, OP)
            self.assertTrue(result['complete'])
            self.assertEqual(result['errors'], [])
            self.assertEqual(result['items'], [{
                'operation_id': OP, 'status': 'deprecated', 'deprecated': True,
                'deprecation_note': self.d['deprecation_note']}])
        self.assertEqual(g.describe.call_args_list, [unittest.mock.call(OP)] * 2)
        g.call.assert_not_called()
        g.submit.assert_not_called()
        self.assertEqual(self.asset, saved)
        self.assertEqual(self.d, original)
        self.assertNotIn('deprecated', c._description(OP, self.d))

    def test_deprecated_missing_or_invalid_note_has_visible_fallback(self):
        for note in (None, '', '  ', [], {'unexpected': 'shape'}, 7):
            with self.subTest(note=note):
                d = {**self.d, 'deprecated': True, 'deprecation_note': note}
                g = Mock()
                g.describe.return_value = d
                result = c.check(g, OP)
                self.assertTrue(result['complete'])
                item = result['items'][0]
                self.assertEqual(item['status'], 'deprecated')
                self.assertIsInstance(item['deprecation_note'], str)
                self.assertIn('deprecated', item['deprecation_note'])

    def test_only_explicit_top_level_deprecated_true_warns(self):
        for flag in (False, None, 'true', 1, {}, []):
            with self.subTest(flag=flag):
                d = deepcopy(self.d)
                d.update(deprecated=flag, deprecation_note='Not an operation warning alone.')
                d['request_schema']['properties']['limit']['deprecated'] = True
                g = Mock()
                g.describe.return_value = d
                result = c.check(g, OP)
                self.assertTrue(result['complete'])
                self.assertEqual(result['items'], [{'operation_id': OP, 'status': 'ok'}])

    def test_deprecated_does_not_mask_incompatibility_or_revoked_approval(self):
        self.d.update(deprecated=True, deprecation_note='Use another operation.')
        g = Mock()
        g.describe.return_value = self.d
        with patch('gateway.approved', return_value=False):
            result = c.check(g, OP)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'][0]['code'], 'permissions_unsupported')
        self.d['request_schema']['properties']['limit']['type'] = 'string'
        result = c.check(g, OP)
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'][0]['status'], 'incompatible')
        self.assertEqual(result['errors'][0]['path'], '/request_schema/properties/limit/type')
        self.asset['methods'].pop(OP)
        self.assertEqual(c.check(g, OP)['errors'][0]['code'], 'baseline_missing')

    def test_deprecation_warning_survives_other_operation_failure(self):
        self.d.update(deprecated=True, deprecation_note='Review migration.')
        def describe(op):
            if op == OP:
                return self.d
            if op == OTHER:
                raise ValueError('synthetic private diagnostic')
            return description(op)
        g = Mock()
        g.describe.side_effect = describe
        # Supply synthetic baselines for every other available operation.
        for op in c.METHODS:
            self.asset['methods'].setdefault(op, c._description(op, description(op)))
        result = c.check(g)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'], [
            {'operation_id': OTHER, 'code': 'description_unavailable'}])
        item = next(item for item in result['items'] if item['operation_id'] == OP)
        self.assertEqual(item['status'], 'deprecated')
        self.assertEqual(item['deprecation_note'], 'Review migration.')
        self.assertEqual(g.describe.call_count, len(c.METHODS))
        self.assertNotIn('synthetic private', json.dumps(result))

    def test_removed_operation_is_not_reported_as_deprecated(self):
        g = Mock()
        g.describe.side_effect = ValueError('synthetic private diagnostic')
        result = c.check(g, OP)
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'], [{'operation_id': OP, 'status': 'incompatible'}])
        self.assertEqual(result['errors'], [{'operation_id': OP, 'code': 'description_unavailable'}])
        self.assertNotIn('synthetic private', json.dumps(result))

    def test_deprecated_manual_read_stays_baseline_pending(self):
        op = 'ManualRead'
        self.permissions[op] = ['seller', 'POST', '/v1/manual/read']
        g = Mock()
        g.describe.return_value = {
            'operation_id': op, 'api': 'seller', 'method': 'POST',
            'path': '/v1/manual/read', 'safety': 'read',
            'deprecated': True, 'deprecation_note': 'Review migration.'}
        result = c.check(g, op)
        self.assertFalse(result['complete'])
        self.assertEqual(result['meta']['baseline_pending'], [op])
        self.assertEqual(result['items'][0]['status'], 'baseline_pending')
        self.assertTrue(result['items'][0]['deprecated'])
        self.assertEqual(result['errors'][0]['code'], 'baseline_pending')

    def test_cli_check_deprecation_visible_without_blocking(self):
        import cli
        self.d.update(deprecated=True, deprecation_note='Review the synthetic successor.')
        g = Mock()
        g.describe.return_value = self.d
        g.__enter__ = Mock(return_value=g)
        g.__exit__ = Mock(return_value=False)
        for args in (['api', 'check', OP], ['api', 'check', OP, '--json']):
            with self.subTest(args=args):
                out, err = io.StringIO(), io.StringIO()
                with patch('gateway.Gateway', return_value=g) as factory:
                    code = cli.main(args, stdin=io.StringIO(), stdout=out,
                                    stderr=err, environ={})
                self.assertEqual(code, 0)
                factory.assert_called_once_with(None)
                item = json.loads(out.getvalue())['items'][0]
                self.assertEqual(item['operation_id'], OP)
                self.assertEqual(item['status'], 'deprecated')
                self.assertEqual(item['deprecation_note'], self.d['deprecation_note'])
                self.assertEqual(err.getvalue(), '')
        self.assertEqual(g.describe.call_count, 2)
        g.call.assert_not_called()
        g.submit.assert_not_called()

    def test_check_isolation_and_no_error_leak(self):
        def describe(op):
            if op == OP:
                return self.d
            raise ValueError('secret synthetic marker')
        g = Mock()
        g.describe.side_effect = describe
        result = c.check(g)
        self.assertFalse(result['complete'])
        self.assertEqual(g.describe.call_count, len(c.METHODS))
        self.assertIn({'operation_id': OP, 'status': 'ok'}, result['items'])
        self.assertNotIn('secret synthetic marker', json.dumps(result))

    def test_only_three_operations_allow_empty_response_dict(self):
        allowed = {'AddProducts', 'DeleteProducts', 'UpdateProducts'}
        for op in c.METHODS:
            with self.subTest(op=op):
                d = description(op)
                d['response_schemas'] = {}
                if op in allowed:
                    self.asset['methods'][op] = c._description(op, d)
                    c.require(op, d)
                    for key in ('operation_id', 'api', 'method', 'path', 'safety'):
                        changed = deepcopy(d)
                        changed[key] = 'changed'
                        with self.assertRaises(ValueError):
                            c.require(op, changed)
                    changed = deepcopy(d)
                    changed['request_schema']['properties']['limit']['type'] = 'string'
                    with self.assertRaises(ValueError):
                        c.require(op, changed)
                    changed = deepcopy(d)
                    changed['parameters'] = [{'in': 'query', 'name': 'new', 'required': True}]
                    with self.assertRaises(ValueError):
                        c.require(op, changed)
                else:
                    with self.assertRaises(ValueError):
                        c._description(op, d)
                for invalid in ([], None, '', False):
                    d['response_schemas'] = invalid
                    with self.assertRaises(ValueError):
                        c._description(op, d)

    def test_empty_response_exception_does_not_drop_consumed_response(self):
        for op in ('AddProducts', 'DeleteProducts', 'UpdateProducts'):
            with self.subTest(op=op):
                d = description(op)
                self.asset['methods'][op] = c._description(op, d)
                d['response_schemas'] = {}
                with self.assertRaisesRegex(ValueError, 'consumed_field_missing'):
                    c.require(op, d)

    def test_snapshot_with_three_actual_empty_shapes(self):
        def describe(op):
            d = description(op)
            if op in {'AddProducts', 'DeleteProducts', 'UpdateProducts'}:
                d['response_schemas'] = {}
            return d
        g = Mock()
        g.describe.side_effect = describe
        result = c.snapshot(g)
        self.assertEqual(len(result['methods']), 44)
        for op in ('AddProducts', 'DeleteProducts', 'UpdateProducts'):
            self.assertEqual(result['methods'][op]['response_schemas'], {})
        g.call.assert_not_called()
        g.submit.assert_not_called()

    def test_known_read_permission_removed_is_rejected(self):
        self.permissions.pop(OP)
        g = Mock()
        g.describe.side_effect = description
        result = c.check(g, OP)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'], [{'operation_id': OP, 'code': 'permissions_missing',
                                          'path': '/permissions.json/' + OP}])
        g.describe.assert_not_called()
        result = c.check(g)
        self.assertIn({'operation_id': OTHER, 'status': 'ok'}, result['items'])
        self.assertIn({'operation_id': OP, 'code': 'permissions_missing',
                       'path': '/permissions.json/' + OP}, result['errors'])

    def test_revoked_approval_and_safety_diagnostics(self):
        g = Mock()
        g.describe.return_value = deepcopy(self.d)
        with patch('gateway.approved', return_value=False):
            error = c.check(g, OP)['errors'][0]
        self.assertEqual(error['code'], 'permissions_unsupported')
        self.assertEqual(error['path'], '/permissions.json/' + OP)
        g.describe.return_value['safety'] = 'write'
        error = c.check(g, OP)['errors'][0]
        self.assertEqual(error['code'], 'permissions_mismatch')
        self.assertEqual(error['path'], '/safety')

    def test_permission_change_paths_and_independent_methods(self):
        for index, value in enumerate(('performance', 'GET', '/changed')):
            with self.subTest(index=index):
                self.permissions[OP] = list(c.METHODS[OP][:3])
                self.permissions[OP][index] = value
                g = Mock()
                g.describe.side_effect = description
                result = c.check(g)
                error = next(e for e in result['errors'] if e.get('operation_id') == OP)
                self.assertEqual(error['code'], 'permissions_mismatch')
                self.assertEqual(error['path'], '/permissions.json/' + OP + '/' + str(index))
                self.assertIn({'operation_id': OTHER, 'status': 'ok'}, result['items'])

    def test_malformed_permission_entry_is_isolated(self):
        for invalid in (None, 'secret synthetic marker', ['seller'], ['seller', 'POST', 7]):
            with self.subTest(invalid=invalid):
                self.permissions[OP] = invalid
                g = Mock()
                g.describe.side_effect = description
                result = c.check(g)
                self.assertIn({'operation_id': OTHER, 'status': 'ok'}, result['items'])
                error = next(e for e in result['errors'] if e.get('operation_id') == OP)
                self.assertEqual(error['code'], 'permissions_invalid')
                self.assertEqual(error['path'], '/permissions.json/' + OP)
                self.assertNotIn('secret synthetic marker', json.dumps(result))

    def test_schema_and_identity_diagnostics_include_exact_paths(self):
        changes = [
            (lambda d: d.update(path='/changed'), '/path'),
            (lambda d: d['request_schema']['properties']['limit'].update(type='string'),
             '/request_schema/properties/limit/type'),
            (lambda d: d['request_schema']['required'].append('filter'),
             '/request_schema/required'),
            (lambda d: d['response_schemas']['200']['properties']['result']['properties'].pop('last_id'),
             '/response_schemas/200/properties/result/properties/last_id'),
        ]
        for change, path in changes:
            with self.subTest(path=path):
                d = deepcopy(self.d)
                change(d)
                g = Mock()
                g.describe.side_effect = lambda op: d if op == OP else description(op)
                result = c.check(g)
                error = next(e for e in result['errors'] if e.get('operation_id') == OP)
                self.assertEqual(error['path'], path)
                self.assertIn({'operation_id': OTHER, 'status': 'ok'}, result['items'])

    def test_parameter_change_diagnostic_path(self):
        d = deepcopy(self.d)
        d['parameters'] = [{'in': 'path', 'name': 'campaignId', 'required': True,
                            'schema': {'type': 'integer'}}]
        self.asset['methods'][OP] = c._description(OP, d)
        d['parameters'][0]['schema']['type'] = 'string'
        g = Mock()
        g.describe.return_value = d
        self.assertEqual(c.check(g, OP)['errors'][0]['path'], '/parameters/0/schema/type')

    def test_check_accepts_optional_properties(self):
        self.d['request_schema']['properties']['optional'] = {'type': 'string'}
        self.d['response_schemas']['200']['properties']['extra'] = {'type': 'string'}
        g = Mock()
        g.describe.return_value = self.d
        self.assertTrue(c.check(g, OP)['complete'])

    def test_snapshot_explicit_fixed_set_no_calls(self):
        g = Mock()
        g.describe.side_effect = description
        result = c.snapshot(g)
        self.assertEqual(set(result['methods']), set(c.METHODS))
        self.assertNotIn('PromosProductsActivate', result['methods'])
        self.assertNotIn('ActionsProductsDeactivate', result['methods'])
        self.assertIn('ActionsProductsUpdate', result['methods'])
        self.assertEqual(g.describe.call_count, len(c.METHODS))
        g.call.assert_not_called()
        g.submit.assert_not_called()
        self.assertNotIn('description', result['methods'][OP]['request_schema'])

    def test_main_stdout_json_and_no_file_writes(self):
        g = Mock()
        g.describe.side_effect = description
        g.__enter__ = Mock(return_value=g)
        g.__exit__ = Mock(return_value=False)
        out = io.StringIO()
        with patch('gateway.Gateway', return_value=g) as factory, redirect_stdout(out):
            self.assertEqual(c.main(['--snapshot']), 0)
        factory.assert_called_once_with(None)
        self.assertEqual(len(json.loads(out.getvalue())['methods']), 44)
        self.assertEqual(c.main([]), 2)

    def test_snapshot_failure_no_partial_json(self):
        out, err = io.StringIO(), io.StringIO()
        with patch('gateway.Gateway', side_effect=ValueError('synthetic secret')), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(c.main(['--snapshot']), 1)
        self.assertEqual(out.getvalue(), '')
        self.assertNotIn('secret', err.getvalue())


class CompareFileTests(unittest.TestCase):
    def setUp(self):
        self.old = {'version': 1, 'methods': {OP: description(), OTHER: description(OTHER)}}
        self.current = deepcopy(self.old)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'candidate.json'
        # Installed reviewed baseline is old; --against points to candidate new.
        self.reader = patch.object(c, '_read', side_effect=lambda name: deepcopy(self.old))
        self.reader.start()
        self.addCleanup(self.reader.stop)
        # Modules imported during dispatch must retain the actual Gateway class.
        self.gateway = patch('gateway.Gateway.__init__', side_effect=AssertionError('must stay offline'))
        self.gateway.start()
        self.addCleanup(self.gateway.stop)

    def compare(self, op=None):
        self.path.write_text(json.dumps(self.current, allow_nan=False), encoding='utf-8')
        saved = deepcopy((self.old, self.current))
        result = c.compare_file(self.path, op)
        self.assertEqual((self.old, self.current), saved)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), self.current)
        return result

    def test_same_snapshot_and_repeated_offline_result(self):
        result = self.compare()
        self.assertTrue(result['complete'])
        self.assertEqual(result, self.compare())
        self.assertEqual(result['meta']['checked'], 2)
        self.assertEqual(result['errors'], [])

    def test_optional_additions_and_annotations(self):
        row = self.current['methods'][OP]
        row['request_schema']['properties']['extra'] = {'type': 'string'}
        row['response_schemas']['200']['properties']['extra'] = {'type': 'integer'}
        row['request_schema']['description'] = 'documentation only'
        row['parameters'].append({'in': 'query', 'name': 'optional', 'required': False,
                                  'schema': {'type': 'string'}})
        result = self.compare()
        self.assertTrue(result['complete'])
        self.assertIn({'operation_id': OP, 'status': 'ok', 'compatible_changes': True},
                      result['items'])

    def test_added_visible_without_changing_permissions(self):
        self.old['methods'].pop(OTHER)
        with patch.object(c, '_permissions', side_effect=AssertionError('not authorization')):
            result = self.compare()
        self.assertTrue(result['complete'])
        self.assertIn({'operation_id': OTHER, 'status': 'added'}, result['items'])
        self.assertEqual(result['meta']['added'], [OTHER])

    def test_removed_and_unknown_selected_fail(self):
        self.current['methods'].pop(OP)
        result = self.compare()
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'], [{'operation_id': OP, 'code': 'operation_removed'}])
        self.assertIn({'operation_id': OTHER, 'status': 'ok'}, result['items'])
        self.assertEqual(self.compare('NotPresent')['errors'][0]['code'], 'operation_missing')

    def test_missing_posting_fbs_candidate_fails_and_cli_exits_one(self):
        import cli
        posting = 'PostingFbsList'
        self.old['methods'][posting] = description(posting)
        # The candidate lacks an operation present in the reviewed baseline.
        result = self.compare()
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'], [
            {'operation_id': posting, 'code': 'operation_removed'}])
        self.assertNotIn(posting, result['meta']['added'])
        for args in (['api', 'check', '--against', str(self.path)],
                     ['api', 'check', posting, '--against', str(self.path), '--json']):
            with self.subTest(args=args):
                out, err = io.StringIO(), io.StringIO()
                code = cli.main(args, stdin=io.StringIO(), stdout=out,
                                stderr=err, environ={})
                self.assertEqual(code, 1)
                self.assertFalse(json.loads(out.getvalue())['complete'])
                self.assertEqual(
                    err.getvalue(),
                    'api check: contract checks incomplete or failed; inspect JSON errors and metadata.\n')

    def test_candidate_consumed_fields_and_pagination_fail_with_exact_paths(self):
        original = deepcopy(self.current)
        for field in ('items', 'last_id', 'has_next'):
            with self.subTest(field=field):
                self.current = deepcopy(original)
                self.current['methods'][OP]['response_schemas']['200']['properties'][
                    'result']['properties'].pop(field)
                result = self.compare()
                self.assertFalse(result['complete'])
                self.assertEqual(result['errors'], [{
                    'operation_id': OP, 'code': 'schema:consumed_field_missing',
                    'path': '/response_schemas/200/properties/result/properties/' + field}])
                self.assertIn({'operation_id': OTHER, 'status': 'ok'}, result['items'])
        self.current = deepcopy(original)
        self.current['methods'][OP]['request_schema']['properties'].pop('limit')
        self.assertEqual(self.compare(OP)['errors'][0]['path'],
                         '/request_schema/properties/limit')

    def test_candidate_optional_change_direction_and_annotation_only(self):
        self.current['methods'][OP]['request_schema']['required'] = []
        result = self.compare(OP)
        self.assertTrue(result['complete'])
        self.assertTrue(result['items'][0]['compatible_changes'])
        self.current = deepcopy(self.old)
        self.current['methods'][OP]['request_schema']['description'] = 'new docs'
        result = self.compare(OP)
        self.assertEqual(result['items'], [{'operation_id': OP, 'status': 'ok'}])

    def test_candidate_identity_or_permission_changes_are_incompatible(self):
        for key, value in (('path', '/candidate/path'), ('method', 'GET'),
                           ('api', 'performance'), ('safety', 'write')):
            with self.subTest(key=key):
                original = deepcopy(self.current)
                self.current['methods'][OP][key] = value
                result = self.compare(OP)
                self.assertFalse(result['complete'])
                self.assertEqual(result['errors'][0]['code'], 'identity_or_permission_changed')
                self.assertEqual(result['errors'][0]['path'], '/' + key)
                self.current = original

    def test_schema_failures_do_not_hide_healthy_method(self):
        original = deepcopy(self.current)
        changes = [
            lambda d: d['request_schema']['required'].append('filter'),
            lambda d: d['request_schema']['properties']['limit'].update(type='string'),
            lambda d: d['response_schemas']['200']['properties'].pop('result'),
            lambda d: d['parameters'].append({'in': 'query', 'name': 'new', 'required': True}),
        ]
        for change in changes:
            with self.subTest(change=change):
                self.current = deepcopy(original)
                change(self.current['methods'][OP])
                result = self.compare()
                self.assertFalse(result['complete'])
                self.assertIn({'operation_id': OTHER, 'status': 'ok'}, result['items'])
                self.assertEqual(result['errors'][0]['operation_id'], OP)

    def test_malformed_unselected_or_added_rows_rejected(self):
        original = deepcopy(self.old)
        for change in (
                lambda a: a.update(version=True),
                lambda a: a.update(methods=[]),
                lambda a: a['methods'][OTHER].pop('request_schema'),
                lambda a: a['methods'][OTHER].update(parameters=[{'name': 'x', 'in': 'query', 'required': 'yes'}]),
                lambda a: a['methods'][OTHER]['request_schema'].update(required='limit'),
                lambda a: a['methods'][OTHER]['request_schema'].update(type='nonsense'),
                lambda a: a['methods'][OTHER]['request_schema'].update(properties={'bad': 3})):
            self.old = deepcopy(original)
            change(self.old)
            self.assertFalse(self.compare(OP)['complete'])
        self.old = original
        self.current['methods'][OTHER]['parameters'] = [None]
        self.assertFalse(self.compare(OP)['complete'])

    def test_invalid_files_are_bounded_sanitized_and_fail_closed(self):
        for raw in ('not json private marker', '{"version":1,"version":1,"methods":{}}',
                    '{"version":1,"methods":{},"extra":NaN}',
                    '{"version":1,"methods":{},"extra":Infinity}'):
            self.path.write_text(raw, encoding='utf-8')
            result = c.compare_file(self.path)
            self.assertFalse(result['complete'])
            self.assertNotIn('private marker', json.dumps(result))
        self.path.unlink()
        self.assertFalse(c.compare_file(self.path)['complete'])
        self.assertFalse(c.compare_file(self.path.parent)['complete'])
        self.path.write_text(' ' * (8 * 1024 * 1024 + 1), encoding='utf-8')
        self.assertEqual(c.compare_file(self.path)['errors'][0]['code'], 'asset_too_large')
        target = self.path.with_name('link.json')
        target.symlink_to(self.path)
        self.assertFalse(c.compare_file(target)['complete'])

    def test_invalid_operation_before_file_access(self):
        with patch.object(c, '_read_file', side_effect=AssertionError('no read')):
            self.assertEqual(c.compare_file(self.path, '../bad')['errors'],
                             [{'code': 'operation_invalid'}])


class AssetTests(unittest.TestCase):
    def test_real_baseline_is_compatible_with_export_format_offline(self):
        path = Path(c.__file__).absolute().with_name('contracts.json')
        with patch('gateway.Gateway', side_effect=AssertionError('must stay offline')):
            result = c.compare_file(path)
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(result['meta']['checked'], len(c.METHODS))
        self.assertEqual(result['meta']['added'], [])

    def test_installed_permissions_include_only_five_added_reads(self):
        permissions = c._permissions()
        for op, identity in ADDED.items():
            with self.subTest(op=op):
                if identity[-1] == 'read':
                    self.assertEqual(permissions[op], list(identity[:3]))
                else:
                    self.assertNotIn(op, permissions)

    def test_real_reader_uses_only_isolated_sibling_assets(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'contracts.json').write_text('{"version":1,"methods":{}}', encoding='utf-8')
            with patch.object(c, '__file__', str(root / 'contracts.py')):
                self.assertEqual(c._baseline(), {})
                (root / 'contracts.json').write_text('{"version":1,"version":1,"methods":{}}', encoding='utf-8')
                with self.assertRaises(ValueError):
                    c._baseline()


if __name__ == '__main__':
    unittest.main()
