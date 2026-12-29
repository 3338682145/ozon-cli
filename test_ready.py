"""Offline acceptance of the v2.2.3 CLI. Only fake services are used."""
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cli
import gateway
import listing
import test_integration as fixture


class Readiness(unittest.TestCase):
    invoke = fixture.IntegrationTests.invoke
    preview = fixture.IntegrationTests.preview
    roundtrip = fixture.IntegrationTests.roundtrip

    def setUp(self):
        fixture.IntegrationTests.setUp(self)

    def test_multiline_description_only(self):
        self.service.product_exists = False
        attrs = Path(self.home) / 'attrs.json'
        args = ['listing', 'create', *fixture.LISTING_OPTIONS, '--attributes-file', str(attrs)]
        for ident, text in [(4190, 'a\nb'), (4191, 'a\tb'), (4191, 'a\rb')]:
            attrs.write_text(json.dumps([{'id': ident, 'values': [{'value': text}]}]))
            self.assertNotEqual(self.invoke(args)[0], 0)
        attrs.write_text(json.dumps([{'id': 4191, 'values': [{'value': 'a\r\nb'}]}]))
        self.roundtrip(args, fixture.IMPORT)
        item = self.service.writes[-1][3]['items'][0]
        self.assertEqual(item['attributes'][0]['values'][0]['value'], 'a\nb')

    def test_stock_absence_must_be_proven_and_bound(self):
        read = self.service.read
        def empty(op, *args, **kwargs):
            data = read(op, *args, **kwargs)
            if op == fixture.INFO:
                data['items'][0]['stocks'] = {'has_stock': False, 'stocks': []}
            if op == fixture.STOCKS:
                data['products'] = []
            return data
        with patch.object(self.service, 'read', side_effect=empty):
            self.assertNotEqual(self.invoke([*fixture.STOCK_ARGS[:-1], '0'])[0], 0)
            p = self.preview(fixture.STOCK_ARGS)
            self.assertIs(p['plan']['before']['stock']['row_present'], False)
        self.assertNotEqual(self.invoke(fixture.STOCK_ARGS + ['--apply'], p['confirmation'] + '\n')[0], 0)
        self.assertFalse(self.service.writes)

    def test_initial_stock_rejects_unproven_absence(self):
        read = self.service.read
        def broken(op, *args, **kwargs):
            data = read(op, *args, **kwargs)
            if op == fixture.INFO:
                data['items'][0]['stocks'] = {'has_stock': False, 'stocks': []}
            if op == fixture.STOCKS:
                data = {'products': [], **flags}
            return data
        with patch.object(self.service, 'read', side_effect=broken):
            for flags in [{}, {'partial': True}, {'has_next': False, 'partial': True},
                          {'has_next': False, 'success': False}, {'has_next': False, 'isError': True},
                          {'has_next': False, 'cursor': 'more'}, {'has_next': False, 'total': 1},
                          {'has_next': False, 'total': None}, {'has_next': False, 'total_items': False}]:
                with self.subTest(flags=flags):
                    code, result, _ = self.invoke(fixture.STOCK_ARGS)
                    self.assertNotIn('confirmation', result)
                    self.assertNotEqual(code, 0)
            self.assertEqual(self.service.writes, [])

    def test_picture_failure_allows_only_explicit_replacement(self):
        read = self.service.read
        def broken(op, *args, **kwargs):
            data = read(op, *args, **kwargs)
            if op == fixture.PICTURES:
                data['items'][0].update(primary_photo=[], photo=[fixture.B],
                                        errors=[{'code': 'pics_http_error', 'message': 'private-text'}])
            return data
        args = ['--offer', 'offline-offer', '--image', fixture.A, '--image', fixture.B]
        with patch.object(self.service, 'read', side_effect=broken):
            self.assertNotEqual(self.invoke(['image', 'reorder', *args])[0], 0)
            p = self.preview(['image', 'replace', *args])
            self.assertNotIn('private-text', json.dumps(p))
            self.assertEqual(p['plan']['before']['error_count'], 1)

    def test_wrong_dictionary_id_despite_matching_label(self):
        def value(ident):
            return [{'id': 9, 'values': [{'dictionary_value_id': ident, 'value': 'same'}]}]
        self.assertFalse(listing._attributes_match(value(3), value(4)))
        self.assertTrue(listing._attributes_match(value(3), value(3)))

    def test_contract_enum_updates_are_scoped(self):
        for op, obj, added in [
            ('PostingFbsList','response_schemas/200/properties/postings/items/properties/available_actions/items/enum',
             {'set_seal_number', 'edit_seal_number'}),
            ('returnsList','request_schema/properties/filter/properties/visual_status_name/enum',
             {'NotAccepted', 'PotentiallyLost', 'CheckAtPickupPoint', 'WriteOff', 'DisputeClosed'})]:
            current = self.service.methods[op]
            for field in obj.split('/'):
                current = current[field]
            self.assertLessEqual(added, set(current))
            current.append('unreviewed')
            self.assertNotEqual(self.invoke(['api', 'check', op])[0], 0)


class MachineDiagnostics(unittest.TestCase):
    def run_cli(self, *args):
        output, err = io.StringIO(), io.StringIO()
        env = {**fixture.ENV, 'OZON_CLI_STORE': 'demo'}
        with patch.dict(os.environ, env, clear=True):
            code = cli.main(['--machine', *args], stdout=output, stderr=err)
        self.assertNotIn('PRIVATE', output.getvalue() + err.getvalue())
        result = json.loads(output.getvalue())
        self.assertEqual(code, result['exit_code'])
        self.assertFalse(result['complete'])
        return result['errors'][0]['code']

    def test_typed_transport_errors_do_not_escape_or_bleed(self):
        with patch('gateway.subprocess.Popen', side_effect=FileNotFoundError('PRIVATE')):
            self.assertEqual(self.run_cli('api', 'check', 'PostingFbsList'), 'mcp_launch_failed')
        for error, reason in [(TimeoutError('PRIVATE'), 'mcp_timeout'),
                              (BrokenPipeError('PRIVATE'), 'mcp_disconnected')]:
            with patch.object(gateway._Session, 'start'), patch.object(gateway._Session, 'rpc', side_effect=error):
                self.assertEqual(self.run_cli('product', 'get', '--store', 'demo', '--sku', '101'), reason)
        self.assertEqual(self.run_cli('not', 'a-command'), 'usage_error')

    def test_seller_denial_and_contract_drift(self):
        method = json.loads(Path('contracts.json').read_text())['methods'][fixture.INFO]
        for value, reason in [(401, 'authentication_failed'), (403, 'permission_denied'),
                              ('403 PRIVATE', 'upstream_failed')]:
            with patch.object(gateway.Gateway, '_tool', side_effect=[
                    method, {'ok': False, 'error': {'status_code': value, 'message': 'PRIVATE'}}]):
                self.assertEqual(self.run_cli('product', 'get', '--store', 'demo', '--sku', '101'), reason)
        with patch.object(gateway.Gateway, '_tool', return_value={**method,'safety':'write'}):
            self.assertEqual(self.run_cli('product', 'get', '--store', 'demo', '--sku', '101'), 'contract_mismatch')

    def test_pagination_error(self):
        with patch.object(gateway.Gateway, 'call', return_value={'postings': [], 'has_next': True}):
            self.assertEqual(self.run_cli('order', 'list', '--store', 'demo', '--days', '1'), 'pagination_incomplete')


class ReadOnlyCommands(unittest.TestCase):
    invoke = fixture.IntegrationTests.invoke

    def setUp(self):
        fixture.IntegrationTests.setUp(self)

    def test_listing_cli_has_no_store_gateway_or_guard(self):
        from test_preflight import draft, catalog
        path = Path(self.home) / 'catalog.json'
        path.write_text(json.dumps(catalog()))
        item = draft()
        args = ['--machine', 'listing', 'validate', '--draft', '-']
        with patch('gateway.Gateway', side_effect=AssertionError), patch('guard.execute', side_effect=AssertionError):
            for extra, code in [([], 1), (['--catalog', str(path)], 0), (['--apply'], 2),
                                (['--draft', '-'], 2), (['--store', 'offline'], 2)]:
                actual, data, _ = self.invoke(args + extra, json.dumps(item), store=None)
                self.assertEqual((actual, data['complete']), (code, code == 0), data)
                self.assertNotIn(item['primary_image'], json.dumps(data))
            self.assertEqual(self.invoke(args, '{"a":0,"a":1}', store=None)[0], 2)

    def test_promo_cli_never_submits_and_uses_confirmed_lists(self):
        date = '2027-01-01T00:00:00Z'
        price = {'amount': '10', 'currency': 'RUB'}
        queued = 'ActionsAutoAddProductsListV2'
        calls = []
        def read(op, params, **kwargs):
            calls.append(op)
            if op == 'Promos':
                return {'result': [{'id': 9, 'auto_add_dates': [date]}]}
            if op in ('ActionsCandidates', 'ActionsProducts'):
                rows = [] if op == 'ActionsCandidates' else [
                    {'id': 41, 'add_mode': 'AUTO', 'price': price, 'action_price': price}]
                return {'products': rows, 'total': len(rows), 'last_id': ''}
            if op == queued:
                self.assertEqual(params['auto_add_date'], date)
                self.assertEqual(params['action_id'], 9)
                return {'products': [{'product_id': 42, 'price': price, 'base_price': price,
                                      'action_price_to_auto_add': price}], 'total': 1}
            if op == fixture.PRICES:
                rows = [{'product_id': int(pid), 'price': {'auto_add_to_ozon_actions_list_enabled': True}}
                        for pid in params['filter']['product_id']]
                return {'items': rows, 'cursor': '', 'total': len(rows)}
            raise AssertionError(op)
        args = ['--machine', 'promo', 'audit', '--action-id', '9']
        with patch.object(self.service, 'read', side_effect=read):
            for bad in (['--apply'], ['--action-id', '10']):
                self.assertEqual(self.invoke(args + bad)[0], 2)
            self.assertEqual(self.invoke(args, store='other')[0], 2)
            self.assertEqual(calls, [])
            for _ in range(2):
                code, data, _ = self.invoke(args)
                self.assertEqual(code, 0, data)
                items = data['data']['items']
                self.assertEqual({i['product_id'] for i in items}, {41, 42})
                self.assertTrue(all(i['auto_add_to_ozon_actions_list_enabled'] for i in items))
            self.assertEqual(calls.count(queued), 2)
            self.assertFalse(self.service.writes)

    def test_unknown_receipt_is_not_retryable(self):
        p = fixture.IntegrationTests.preview(self, fixture.BID_ARGS)
        self.service.disconnect = True
        args = ['--machine', *fixture.BID_ARGS, '--apply']
        code, result, _ = self.invoke(args, p['confirmation'] + '\n')
        self.assertEqual((code, result['errors'][0]['code']), (1, 'write_unknown'))
        self.assertEqual(result['data']['status'], 'unknown')
        self.invoke(args, p['confirmation'] + '\n')
        self.assertEqual(len(self.service.writes), 1)

    def test_auto_add_raw_partial_page_is_incomplete(self):
        args = ['--machine', 'api', 'call', 'ActionsAutoAddProductsListV2',
                '--body', '-']
        params = json.dumps({'action_id': 9, 'auto_add_date': '2027-01-01T00:00:00Z', 'limit': 1})
        with patch.object(self.service, 'read', return_value={'total': 2, 'products': [{'product_id': 41}]}):
            self.assertEqual(self.invoke(args, params)[0], 1)

    def test_partial_ad_pages_never_authorize_bid(self):
        for flag in ({'partial': True}, {'complete': False}, {'result': {'partial': True}}):
            self.service.product_pages = {1: dict(flag, products=self.service.ad_products, has_next=False)}
            with self.subTest(flag=flag):
                code, result, _ = self.invoke(fixture.BID_ARGS)
                self.assertNotIn('confirmation', result)
                self.assertNotEqual(code, 0)

    def test_partial_picture_list_blocks_replacement(self):
        read = self.service.read
        def broken(op, *args, **kwargs):
            data = read(op, *args, **kwargs)
            if op == fixture.PICTURES:
                data['partial'] = True
                data['items'][0].update(errors=[{'code': 'pics_http_error'}])
            return data
        with patch.object(self.service, 'read', side_effect=broken):
            code, result, _ = self.invoke(['image', 'replace', '--offer', 'offline-offer',
                                          '--image', fixture.A, '--image', fixture.B])
            self.assertNotIn('confirmation', result)
            self.assertNotEqual(code, 0)

    def test_local_contract_mismatch(self):
        candidate = Path(self.home) / 'candidate.json'
        methods = json.loads(Path('contracts.json').read_text())
        methods['methods']['PostingFbsList']['safety'] = 'write'
        candidate.write_text(json.dumps(methods))
        code, data, _ = self.invoke(['--machine','api','check','PostingFbsList','--against',str(candidate)], store=None)
        self.assertEqual(code, 1)
        self.assertEqual(data['errors'][0]['code'], 'contract_mismatch')

    def test_performance_denied(self):
        for status, expected in [(401, 'authentication_failed'), (403, 'permission_denied')]:
            exc = RuntimeError('PRIVATE')
            exc.status_code = status
            with patch.object(gateway.Gateway, '_request', side_effect=exc):
                code, data, _ = self.invoke(['--machine', 'ads', 'list'])
                self.assertEqual(code, 1)
                self.assertEqual(data['errors'][0]['code'], expected)
                self.assertNotIn('PRIVATE', json.dumps(data))

    def test_read_cannot_claim_write_outcome(self):
        page = {'total': 0, 'products': [], 'status': 'unknown', 'intent_id': 'fake'}
        args = ['--machine', 'api', 'call', 'ActionsAutoAddProductsListV2', '--body', '-']
        params = {'action_id': 9, 'auto_add_date': '2027-01-01T00:00:00Z', 'limit': 1}
        with patch.object(self.service, 'read', return_value=page):
            code, data, _ = self.invoke(args, json.dumps(params))
        self.assertEqual(code, 1)
        self.assertEqual(data['errors'][0]['code'], 'incomplete_result')
