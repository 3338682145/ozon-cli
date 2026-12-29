"""Contract reports use captured descriptions or local synthetic files only."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import contracts as c
from test_contracts import OP, OTHER, description


class DiffTests(unittest.TestCase):
    def setUp(self):
        self.old = description()
        self.new = deepcopy(self.old)

    def diff(self):
        return c.diff_contracts(self.old, self.new)

    def test_all_changes_and_rename_including_nested_arrays(self):
        self.new['request_schema']['properties']['filter']['required'] = ['status']
        self.new['request_schema']['properties']['limit'].update(maximum=99)
        result = self.new['response_schemas']['200']['properties']['result']['properties']
        result['next_id'] = result.pop('last_id')
        row = result['items']['items']['properties']
        row.pop('description')
        row['id']['type'] = 'string'
        self.new['safety'] = 'write'
        saved = deepcopy((self.old, self.new))
        changes = self.diff()
        self.assertCountEqual([(x['scope'], x['field'], x['kind']) for x in changes], [
            ('operation', 'safety', 'permission_changed'),
            ('request', 'filter.status', 'new_required_params'),
            ('request', 'limit', 'constraint_changed'),
            ('response', 'result.items[].description', 'removed_fields'),
            ('response', 'result.items[].id', 'type_changed'),
            ('response', 'result.last_id', 'removed_fields'),
            ('response', 'result.next_id', 'optional_added')])
        self.assertIn(dict(scope='response', status_code='200', field='result.items[].id',
                           kind='type_changed', before='integer', after='string', breaking=True), changes)
        for item in changes:
            self.assertEqual('status_code' in item, item['scope'] == 'response')
            self.assertEqual(item['breaking'], item['kind'] != 'optional_added')
        self.assertEqual(changes, self.diff())
        self.assertEqual((self.old, self.new), saved)

    def test_required_direction_annotations_and_response_status(self):
        self.old['response_schemas']['200']['required'] = ['result']
        self.new['request_schema'].update(required=[], description='docs')
        self.new['response_schemas']['200']['example'] = {'different': 1}
        self.old['response_schemas']['400'] = {'type': 'object'}
        self.new['response_schemas']['404'] = {'type': 'object'}
        self.assertCountEqual(self.diff(), [
            dict(scope='request', field='limit', kind='constraint_changed', breaking=False),
            dict(scope='response', status_code='200', field='result', kind='constraint_changed', breaking=True),
            dict(scope='response', status_code='400', field='', kind='removed_fields', breaking=True),
            dict(scope='response', status_code='404', field='', kind='constraint_changed', breaking=True)])

    def test_nested_required_new_properties_and_alternatives(self):
        for op in (self.old, self.new):
            req = op['request_schema']
            req['oneOf'] = [{'required': ['limit']}]
            req['properties']['rows'] = {'type': 'array', 'items': {
                'type': 'array', 'items': {'type': 'object', 'properties': {}}}}
        req = self.new['request_schema']
        req['oneOf'][0]['required'].append('filter')
        inner = req['properties']['rows']['items']['items']
        inner.update(required=['id'], properties={'id': {'type': 'integer'}})
        self.assertCountEqual(self.diff(), [
            dict(scope='request', field=field, kind='new_required_params', breaking=True)
            for field in ('rows[][].id', 'filter')])

    def test_new_body_reports_required_fields(self):
        self.old['request_schema'] = None
        self.assertIn(dict(scope='request', field='limit', kind='new_required_params', breaking=True),
                      self.diff())

    def test_parameters_matched_by_identity_and_not_position(self):
        self.old['parameters'] = [
            {'name': 'campaignId', 'in': 'path', 'required': True, 'schema': {'type': 'integer'}},
            {'name': 'page', 'in': 'query', 'required': False},
            {'name': 'locale', 'in': 'header'}]
        self.new['parameters'] = list(reversed(deepcopy(self.old['parameters'])))
        self.assertEqual(self.diff(), [])
        self.new['parameters'][0]['name'] = 'language'
        self.new['parameters'][1]['required'] = True
        self.new['parameters'][2]['schema']['type'] = 'string'
        self.new['parameters'].append({'name': 'limit', 'in': 'query', 'required': True})
        self.assertCountEqual([(x['scope'], x['field'], x['kind']) for x in self.diff()], [
            ('path', 'campaignId', 'type_changed'), ('query', 'page', 'new_required_params'),
            ('query', 'limit', 'new_required_params'), ('header', 'language', 'unsupported_parameter'),
            ('header', 'locale', 'removed_fields')])

    def test_safe_diagnostics_only(self):
        self.new.update(path='/private-value', parameters=[
            {'name': 'X-Api_Key-private-value', 'in': 'header', 'required': True},
            {'name': 'private-value\n', 'in': 'query'}])
        self.new['request_schema']['properties'].update({
            'secret_private_value': {'type': 'string'},
            'limit': {'type': 'private-value', 'enum': ['private-value']}})
        self.new['response_schemas']['private-value'] = {}
        changes = self.diff()
        self.assertGreaterEqual(len(changes), 6)
        self.assertNotIn('private', json.dumps(changes))
        self.assertTrue(any(x['field'] == '[redacted]' for x in changes))

    def test_limits_fail_closed(self):
        self.new['request_schema']['properties'].update(
            {f'f{i}': {} for i in range(513)})
        with self.assertRaisesRegex(c.ContractError, 'diff_limit'):
            self.diff()
        self.new = description()
        self.new['request_schema']['items'] = self.new
        with self.assertRaisesRegex(c.ContractError, 'diff_limit'):
            self.diff()


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.old = {OP: description(), OTHER: description(OTHER)}
        self.new = deepcopy(self.old)
        self.g = Mock()
        self.g.describe.side_effect = self.new.__getitem__
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'candidate.json'
        original = c._read
        def read(name):
            return {'version': 1, 'methods': self.old} if name == 'contracts.json' else original(name)
        reader = patch.object(c, '_read', side_effect=read)
        reader.start()
        self.addCleanup(reader.stop)

    def compare(self, op=OP, **kwargs):
        self.path.write_text(json.dumps({'version': 1, 'methods': self.new}), encoding='utf-8')
        return c.compare_file(self.path, op, **kwargs)

    def test_check_and_file_keep_first_error_and_show_other_changes(self):
        self.new[OP]['request_schema']['required'].append('filter')
        self.new[OP]['response_schemas']['200']['properties'].pop('result')
        default = self.compare()
        self.assertNotIn('changes', default['items'][0])
        for report in (self.compare(include_diff=True), c.check(self.g, OP, include_diff=True)):
            self.assertFalse(report['complete'])
            self.assertEqual(report['errors'][0]['code'], default['errors'][0]['code'])
            self.assertEqual(report['items'][0]['changes'], c.diff_contracts(self.old[OP], self.new[OP]))
            self.assertEqual(len(report['items'][0]['changes']), 2)
        self.g.describe.assert_called_once_with(OP)

    def test_compatible_and_deprecated_no_note_leak(self):
        self.new[OP].update(deprecated=True, deprecation_note='private-value')
        self.new[OP]['request_schema']['properties']['new'] = {'type': 'integer'}
        for report in (self.compare(include_diff=True), c.check(self.g, OP, include_diff=True)):
            self.assertTrue(report['complete'])
            self.assertNotIn('private-value', json.dumps(report))
            self.assertEqual(report['items'][0]['changes'], [
                dict(kind='optional_added', scope='request', field='new', breaking=False)])

    def test_only_file_absence_proves_removal(self):
        self.new.pop(OP)
        self.assertEqual(self.compare(include_diff=True)['items'][0]['changes'], [
            dict(kind='operation_removed', scope='operation', field='', breaking=True)])
        self.assertEqual(self.compare('NotPresent', include_diff=True)['items'][0]['changes'], [])
        for value, code in ((ValueError('private-value'), 'description_unavailable'),
                            (None, 'description_missing'), (self.old[OP] | {'parameters': None},
                                                          'description_incomplete')):
            self.g.describe.side_effect = [value]
            report = c.check(self.g, OP, include_diff=True)
            self.assertEqual(report['items'][0]['changes'], [])
            self.assertEqual([e['code'] for e in report['errors']], [code])
            self.assertNotIn('private-value', json.dumps(report))

    def test_permission_and_schema_changes_from_same_description(self):
        self.new[OP].update(safety='write', path='/private-value')
        self.new[OP]['request_schema']['properties'].pop('limit')
        report = c.check(self.g, OP, include_diff=True)
        self.assertEqual(report['errors'][0]['code'], 'permissions_mismatch')
        self.assertEqual(len(report['items'][0]['changes']), 3)
        self.assertNotIn('private-value', json.dumps(report))
        self.g.describe.assert_called_once_with(OP)

    def test_no_snapshot_path_leak_or_partial_success_on_limits(self):
        self.new[OP]['request_schema']['properties']['private-value'] = {'type': 'invalid'}
        report = self.compare(include_diff=True)
        self.assertEqual(report['errors'][0]['code'], 'schema_invalid')
        self.assertNotIn('private-value', json.dumps(report))
        for d in self.new.values():
            d['request_schema']['properties']['private-value'] = {'type': 'string'}
        with patch.object(c, '_DIFF_TOTAL', 1):
            report = self.compare(None, include_diff=True)
        self.assertFalse(report['complete'])
        self.assertEqual(report['errors'][0]['code'], 'diff_limit')
        self.assertEqual(sum(len(x['changes']) for x in report['items']), 1)


class BaselineTests(unittest.TestCase):
    def test_real_baseline_both_entrypoints(self):
        gateway = Mock()
        gateway.describe.side_effect = c._baseline().__getitem__
        path = Path(c.__file__).with_name('contracts.json')
        for report in (c.compare_file(path, include_diff=True), c.check(gateway, include_diff=True)):
            self.assertTrue(report['complete'], report['errors'])
            self.assertEqual(len(report['items']), len(c.METHODS))
            self.assertTrue(all(x['changes'] == [] for x in report['items']))
        self.assertEqual(gateway.describe.call_count, len(c.METHODS))
