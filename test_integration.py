"""Offline CLI -> business -> guard -> Gateway tests; never run a real transport.

Descriptions come exclusively from the installed contracts.json methods table.
An empty/missing baseline is a failure, not a synthetic schema or a skipped test.
"""
from copy import deepcopy
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import cli
import contracts
from gateway import Gateway


INFO = 'ProductAPI_GetProductInfoList'
PRICES = 'ProductAPI_GetProductInfoPrices'
STOCKS = 'ProductAPI_GetProductInfoStocksByWarehouseFbsV2'
PRICE = 'ProductAPI_ImportProductsPrices'
STOCK = 'ProductAPI_ProductsStocksV2'
ARCHIVE = 'ProductAPI_ProductArchive'
PRODUCTS = 'GetProductsV2'
IMPORT = 'ProductAPI_ImportProductsV3'
PIC_IMPORT = 'ProductImportPicturesV2'
TASK = 'ProductAPI_GetImportProductsInfo'
ATTRIBUTES = 'ProductAPI_GetProductAttributesV4'
PICTURES = 'ProductAPI_ProductInfoPicturesV2'
RESTORE = 'ProductAPI_ProductUnarchive'
A = 'https://cdn.ozon.ru/offline-a.jpg'
B = 'https://cdn.ozon.ru/offline-b.jpg'
C = 'https://cdn.ozon.ru/offline-c.jpg'
LISTING_OPTIONS = ['--offer', 'offline-offer', '--name', 'Synthetic product',
                   '--price', '123.45', '--currency', 'RUB', '--category-id', '10',
                   '--type-id', '20', '--weight', '100', '--width', '10',
                   '--height', '20', '--depth', '30', '--vat', '0.2',
                   '--image', B, '--image', C]
ENV = {
    'OZON_CLI_STORE': 'offline',
    'OZON_CLIENT_ID': 'offline-client',
    'OZON_API_KEY': 'offline-synthetic-api-key',
    'OZON_PERFORMANCE_CLIENT_ID': 'offline-performance-client',
    'OZON_PERFORMANCE_CLIENT_SECRET': 'offline-synthetic-performance-secret',
    'OZON_LITE_ENABLE_WRITES': '1',
}
PRICE_ARGS = ['price', 'set', '--product-id', '41', '--price', '123.45', '--currency', 'RUB']
STOCK_ARGS = ['stock', 'set', '--product-id', '41', '--warehouse-id', '7', '--quantity', '8']
BID_ARGS = ['ads', 'bid', '--campaign-id', '123', '--sku', '501', '--bid', '2']
ARCHIVE_ARGS = ['listing', 'archive', '--product-id', '41']
PROMO_ARGS = ['promo', 'join', '--product-id', '41', '--action-id', '9',
              '--price', '89.25', '--currency', 'RUB', '--stock', '3']


class OfflineService:
    """Stateful fake service below both real Gateway execution paths."""

    def __init__(self, methods):
        self.methods = methods
        self.lock = threading.RLock()
        self.calls = []
        self.writes = []
        self.price = 100.0
        self.quantity = 2
        self.archived = False
        self.campaign_state = 'CAMPAIGN_STATE_STOPPED'
        self.member = None
        self.disconnect = False
        self.stale = False
        self.product_pages = None
        self.product_exists = True
        self.product_fields = {'name': 'Previous synthetic product', 'vat': '0.2',
                               'description_category_id': 9, 'type_id': 19}
        self.details = {'weight': 90, 'width': 9, 'height': 19, 'depth': 29,
                        'dimension_unit': 'mm', 'weight_unit': 'g', 'attributes': []}
        self.images = [A, B]
        self.color_image = C
        self.task_status = 'imported'
        self.task_id = 701
        self.task_reads = []
        self.campaign_fields = {'productCampaignMode': 'PRODUCT_CAMPAIGN_MODE_MANUAL'}
        self.created_campaign = None
        self.ad_products = [{'sku': '501', 'bid': '1000000'}]

    def tool(self, gateway, name, arguments):
        if name == 'ozon_describe_method':
            return deepcopy(self.methods[arguments['operation_id']])
        if name == 'ozon_call_method':
            return {'ok': True, 'response': self.read(arguments['operation_id'], arguments['params'])}
        raise AssertionError('Unexpected MCP tool; no fallback permitted')

    async def request(self, gateway, api, method, path, body, query):
        # Match only the actual baseline routes, including extracted path IDs.
        matches = [op for op, d in self.methods.items()
                   if (d['api'], d['method'], d['path'].replace('{campaignId}', '123'))
                   == (api, method, path)]
        if len(matches) != 1:
            raise AssertionError('Unexpected service route')
        op = matches[0]
        with self.lock:
            self.calls.append((op, method, path, deepcopy(body), deepcopy(query)))
            if op in {'ActionsCandidates', 'ActionsProducts'} or self.methods[op]['safety'] == 'read':
                return self.read(op, body or query or {}, record=False)
            self.writes.append((op, method, path, deepcopy(body), deepcopy(query)))
            # Simulate a request accepted by the service followed by lost response.
            result = self.write(op, body or {})
            if self.disconnect:
                raise ConnectionError('offline-synthetic-api-key: lost response')
            return result

    def read(self, op, params, record=True):
        with self.lock:
            if record:
                self.calls.append((op, 'MCP', None, deepcopy(params), {}))
            if op == INFO:
                return {'items': [] if not self.product_exists else [{
                    'id': 41, 'sku': 501, 'offer_id': 'offline-offer',
                    'price': str(self.price), 'currency_code': 'RUB',
                    'is_archived': self.archived, 'is_autoarchived': False,
                    **deepcopy(self.product_fields)}]}
            if op == ATTRIBUTES:
                return {'result': [{'id': 41, 'offer_id': 'offline-offer',
                                    **deepcopy(self.details)}]}
            if op == PICTURES:
                return {'items': [{'product_id': 41, 'primary_photo': self.images[:1],
                                   'photo': list(self.images),
                                   'color_photo': [self.color_image] if self.color_image else [],
                                   'errors': []}]}
            if op == TASK:
                self.task_reads.append(deepcopy(params))
                if params != {'task_id': self.task_id}:
                    raise AssertionError('Unexpected task identifier')
                return {'result': {'items': [{'offer_id': 'offline-offer', 'product_id': 41,
                                              'status': self.task_status, 'errors': []}],
                                   'total': 1}}
            if op == PRICES:
                return {'items': [{'product_id': 41, 'offer_id': 'offline-offer',
                                   'price': {'price': self.price, 'currency_code': 'RUB'}}],
                        'cursor': '', 'has_next': False}
            if op == STOCKS:
                return {'products': [{'product_id': 41, 'offer_id': 'offline-offer',
                                      'warehouse_id': 7, 'free_stock': self.quantity,
                                      'present': self.quantity, 'reserved': 0}],
                        'cursor': '', 'has_next': False}
            if op == 'WarehouseListV2':
                return {'warehouses': [{'warehouse_id': 7}], 'cursor': '', 'has_next': False}
            if op == 'Promos':
                return {'result': [{'id': 9, 'title': 'Offline action'}]}
            if op in {'ActionsCandidates', 'ActionsProducts'}:
                rows = ([{'id': 41}] if op == 'ActionsCandidates'
                        else ([] if self.member is None else [deepcopy(self.member)]))
                return {'products': rows, 'last_id': '', 'has_next': False}
            if op == 'ListCampaigns':
                if self.created_campaign is not None:
                    ids = params.get('campaignIds')
                    return {'list': ([deepcopy(self.created_campaign)]
                                     if ids is None or '123' in ids else []), 'has_next': False}
                return {'list': [{'id': '123', 'title': 'Offline campaign',
                                  'state': self.campaign_state, 'advObjectType': 'SKU',
                                  'paymentType': 'CPC', 'placement': 'PLACEMENT_SEARCH_AND_CATEGORY',
                                  'productAutopilotStrategy': 'TARGET_BIDS',
                                  'dailyBudget': '100000000',
                                  **deepcopy(self.campaign_fields)}], 'has_next': False}
            if op == PRODUCTS:
                if self.product_pages is not None:
                    return deepcopy(self.product_pages[params['page']])
                return {'products': deepcopy(self.ad_products), 'has_next': False}
            raise AssertionError('Unexpected service read; no fallback permitted')

    def write(self, op, body):
        if op == PRICE:
            if not self.stale:
                self.price = float(body['prices'][0]['price'])
            return {'result': [{'product_id': 41, 'offer_id': 'offline-offer',
                                'updated': True, 'errors': []}]}
        if op == STOCK:
            if not self.stale:
                self.quantity = body['stocks'][0]['stock']
            return {'result': [{'product_id': 41, 'offer_id': 'offline-offer',
                                'warehouse_id': 7, 'updated': True, 'errors': []}]}
        if op in {ARCHIVE, RESTORE}:
            if not self.stale:
                self.archived = op == ARCHIVE
            return {'result': True}
        if op == IMPORT:
            item = body['items'][0]
            if not self.stale:
                self.product_exists = True
                self.price = float(item['price'])
                for key in self.product_fields:
                    self.product_fields[key] = deepcopy(item[key])
                for key in self.details:
                    if key in item:
                        self.details[key] = deepcopy(item[key])
                self.images = [item['primary_image'], *item['images']]
            return {'result': {'task_id': self.task_id}}
        if op == PIC_IMPORT:
            item = body['items'][0]
            if not self.stale:
                self.images = [item['primary_image'], *item['images']]
                self.color_image = item.get('color_image', '')
            return {'task_id': self.task_id}
        if op == 'CreateProductCampaignCPCV2':
            if not self.stale:
                self.created_campaign = {'id': '123', 'advObjectType': 'SKU',
                                         'paymentType': 'CPC',
                                         'state': 'CAMPAIGN_STATE_STOPPED', **deepcopy(body)}
            return {'campaignId': '123'}
        if op == 'PatchProductCampaign':
            if not self.stale:
                self.campaign_fields.update(deepcopy(body))
            return {'campaignId': '123'}
        if op in {'AddProducts', 'UpdateProducts', 'DeleteProducts'}:
            if not self.stale:
                if op == 'DeleteProducts':
                    self.ad_products = [row for row in self.ad_products if row['sku'] not in body['sku']]
                else:
                    for row in body['bids']:
                        self.ad_products = [old for old in self.ad_products if old['sku'] != row['sku']]
                        self.ad_products.append(deepcopy(row))
            return {}
        if op == 'ActionsProductsUpdate':
            row = body['products'][0]
            price = row['action_price']
            if (type(price) is not dict or set(price) != {'amount', 'currency'}
                    or type(price['amount']) is not str or price['currency'] != 'RUB'):
                raise AssertionError('Expected an explicit amount/currency object')
            if not self.stale:
                stock = row['stock'] if 'stock' in row else (
                    self.member['stock'] if self.member is not None else None)
                self.member = {'id': row['product_id'], 'action_price': deepcopy(price),
                               'stock': stock}
            return {'active_product_ids': ['41'], 'deactivated_product_ids': [],
                    'rejected': [], 'warnings': []}
        if op in {'ActivateCampaign', 'DeactivateCampaign'}:
            if not self.stale:
                self.campaign_state = ('CAMPAIGN_STATE_RUNNING' if op == 'ActivateCampaign'
                                       else 'CAMPAIGN_STATE_STOPPED')
            return {}
        raise AssertionError('Unexpected service write; no fallback permitted')


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(TemporaryDirectory(prefix='ozon-integration-'))
        home = str(Path(self.home).resolve())
        os.chmod(home, 0o700)
        self.enterContext(patch.dict(os.environ, {**ENV, 'HOME': home,
                                                  'TMPDIR': home, 'XDG_CONFIG_HOME': home}, clear=True))
        # Fail closed even if future code accidentally bypasses either fake seam.
        self.spawn = self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('No child processes')))
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('No network')))
        methods = json.loads(Path(__file__).with_name('contracts.json').read_text(encoding='utf-8'))['methods']
        self.service = OfflineService(methods)
        service = self.service

        def tool(g, name, arguments):
            return service.tool(g, name, arguments)

        async def request(g, api, method, path, body, query):
            return await service.request(g, api, method, path, body, query)

        self.enterContext(patch.object(Gateway, '_tool', tool))
        self.enterContext(patch.object(Gateway, '_request', request))
        self.assertTrue(methods, 'contracts.json.methods must not be empty')

    def invoke(self, args, confirmation='', store='offline'):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = [*args, '--store', store] if store is not None else list(args)
        code = cli.main(argv, stdin=io.StringIO(confirmation),
                        stdout=stdout, stderr=stderr)
        text = stdout.getvalue()
        for secret in (ENV['OZON_API_KEY'], ENV['OZON_PERFORMANCE_CLIENT_SECRET']):
            self.assertNotIn(secret, text + stderr.getvalue())
        self.spawn.assert_not_called()
        return code, json.loads(text) if text else {}, stderr.getvalue()

    def preview(self, args):
        count = len(self.service.writes)
        code, result, error = self.invoke(args)
        self.assertEqual((code, result.get('status')), (0, 'preview'), error)
        self.assertTrue(result.get('intent_id'))
        self.assertTrue(result.get('confirmation'))
        self.assertEqual(len(self.service.writes), count)
        return result

    def roundtrip(self, args, op):
        preview = self.preview(args)
        start = len(self.service.calls)
        count = len(self.service.writes)
        code, receipt, error = self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
        self.assertEqual((code, receipt.get('status')), (0, 'verified'), error)
        self.assertEqual(receipt['intent_id'], preview['intent_id'])
        self.assertEqual(len(self.service.writes), count + 1)
        self.assertEqual(self.service.writes[-1][0], op)
        sent = next(i for i in range(start, len(self.service.calls)) if self.service.calls[i][0] == op)
        self.assertGreater(len(self.service.calls), sent + 1, 'verified requires service read-back')
        # A consumed confirmation must never trigger another service write.
        code, replay, _ = self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
        self.assertNotEqual(code, 0)
        self.assertIn(replay.get('status'), {'rejected', 'unknown'})
        self.assertEqual(len(self.service.writes), count + 1)
        return preview

    @contextmanager
    def isolated_case(self, initial):
        # Keep the installed transport closure, but reset its service and guard DB.
        self.service.__init__(self.service.methods)
        for key, value in initial.items():
            setattr(self.service, key, deepcopy(value))
        with TemporaryDirectory(prefix='ozon-integration-case-') as directory:
            home = str(Path(directory).resolve())
            os.chmod(home, 0o700)
            with patch.dict(os.environ, {'HOME': home, 'TMPDIR': home,
                                        'XDG_CONFIG_HOME': home}):
                yield

    def remaining_write_cases(self):
        listing_item = {'offer_id': 'offline-offer', 'name': 'Synthetic product',
                        'price': '123.45', 'currency_code': 'RUB', 'vat': '0.2',
                        'description_category_id': 10, 'type_id': 20,
                        'weight': 100, 'width': 10, 'height': 20, 'depth': 30,
                        'dimension_unit': 'mm', 'weight_unit': 'g',
                        'primary_image': B, 'images': [C]}
        cases = []
        for verb in ('create', 'update'):
            cases.append((['listing', verb, *LISTING_OPTIONS], IMPORT,
                          {'product_exists': verb != 'create'},
                          {'items': [deepcopy(listing_item)]},
                          [TASK, INFO, ATTRIBUTES, PICTURES]))
        cases.append((['listing', 'restore', '--product-id', '41'], RESTORE,
                      {'archived': True}, {'product_id': [41]}, [INFO]))
        for verb, chosen, expected in (
                ('replace', [B, C], [B, C]),
                ('main', [B], [B, A]),
                ('reorder', [B, A], [B, A])):
            args = ['image', verb, '--offer', 'offline-offer']
            for image in chosen:
                args.extend(['--image', image])
            cases.append((args, PIC_IMPORT, {}, {'items': [{
                'offer_id': 'offline-offer', 'primary_image': expected[0],
                'images': expected[1:], 'color_image': C}]}, [TASK, INFO, PICTURES]))
        cases.append((['ads', 'create', '--title', 'New synthetic campaign',
                       '--placement', 'PLACEMENT_SEARCH_AND_CATEGORY',
                       '--strategy', 'TARGET_BIDS', '--daily-budget', '12.345678'],
                      'CreateProductCampaignCPCV2', {},
                      {'title': 'New synthetic campaign',
                       'placement': 'PLACEMENT_SEARCH_AND_CATEGORY',
                       'productAutopilotStrategy': 'TARGET_BIDS', 'dailyBudget': '12345678'},
                      ['ListCampaigns']))
        for verb, op, opts, body, initial, reads in (
                ('bid', 'UpdateProducts', ['--sku', '501', '--bid', '1.000001'],
                 {'bids': [{'sku': '501', 'bid': '1000001'}]}, {}, [PRODUCTS]),
                ('budget', 'PatchProductCampaign', ['--daily-budget', '42.000001'],
                 {'dailyBudget': '42000001'}, {}, ['ListCampaigns']),
                ('add', 'AddProducts', ['--sku', '501', '--bid', '2.5'],
                 {'bids': [{'sku': '501', 'bid': '2500000'}]},
                 {'ad_products': []}, [PRODUCTS]),
                ('remove', 'DeleteProducts', ['--sku', '501'], {'sku': ['501']},
                 {}, [PRODUCTS])):
            cases.append((['ads', verb, '--campaign-id', '123', *opts], op,
                          initial, body, reads))
        member = {'id': 41, 'action_price': {'amount': '95.00', 'currency': 'RUB'}, 'stock': 2}
        cases.append((['promo', 'update', *PROMO_ARGS[2:]], 'ActionsProductsUpdate',
                      {'member': member}, {'action_id': 9, 'products': [{
                          'product_id': 41, 'action_price': {'amount': '89.25', 'currency': 'RUB'},
                          'stock': 3}]}, [INFO, 'ActionsProducts']))
        cases.append((PROMO_ARGS, 'ActionsProductsUpdate', {'member': None},
                      {'action_id': 9, 'products': [{
                          'product_id': 41, 'action_price': {'amount': '89.25', 'currency': 'RUB'},
                          'stock': 3}]}, [INFO, 'ActionsProducts']))
        return cases

    def apply_once(self, args, preview):
        start = len(self.service.calls)
        count = len(self.service.writes)
        code, receipt, error = self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
        self.assertEqual(len(self.service.writes), count + 1, error)
        return code, receipt, error, start

    def assert_local_receipt(self, receipt, expected_code):
        before = len(self.service.calls)
        code, saved, error = self.invoke(['write', 'status', '--intent-id', receipt['intent_id']])
        self.assertEqual(code, expected_code, error)
        self.assertEqual(saved['status'], receipt['status'])
        for key in ('task_id', 'campaignId'):
            if key in receipt:
                self.assertEqual(saved[key], receipt[key])
        self.assertEqual(len(self.service.calls), before)

    def test_remaining_parameterized_commands_roundtrip(self):
        for args, op, initial, body, reads in self.remaining_write_cases():
            with self.subTest(command=args[:2]), self.isolated_case(initial):
                preview = self.preview(args)
                code, receipt, error, start = self.apply_once(args, preview)
                self.assertEqual((code, receipt.get('status')), (0, 'verified'), error)
                self.assertEqual(receipt['intent_id'], preview['intent_id'])
                self.assertEqual(self.service.writes[-1][0], op)
                self.assertEqual(self.service.writes[-1][3], body)
                sent = next(i for i in range(start, len(self.service.calls))
                            if self.service.calls[i][0] == op)
                self.assertEqual([row[0] for row in self.service.calls[sent + 1:]], reads)
                if op in {IMPORT, PIC_IMPORT}:
                    self.assertEqual(receipt.get('task_id'), 701)
                    self.assertEqual(self.service.task_reads, [{'task_id': 701}])
                if args[0] == 'ads':
                    self.assertEqual(receipt.get('campaignId'), 123)
                    if op != 'CreateProductCampaignCPCV2':
                        self.assertNotIn('campaignId', self.service.writes[-1][3])
                        self.assertIn('/campaign/123', self.service.writes[-1][2])
                self.assert_local_receipt(receipt, 0)
                code, replay, _ = self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
                self.assertNotEqual(code, 0)
                self.assertIn(replay.get('status'), {'rejected', 'unknown'})
                self.assertEqual(len(self.service.writes), 1)

    def test_remaining_commands_stale_readback_is_unknown_without_retry(self):
        for args, op, initial, _, _ in self.remaining_write_cases():
            with self.subTest(command=args[:2]), self.isolated_case(initial):
                preview = self.preview(args)
                self.service.stale = True
                code, receipt, error, _ = self.apply_once(args, preview)
                self.assertNotEqual(code, 0, error)
                self.assertEqual(receipt.get('status'), 'unknown')
                self.assertEqual(self.service.writes[-1][0], op)
                self.assert_local_receipt(receipt, code)
                self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
                self.assertEqual(len(self.service.writes), 1)

    def test_pending_import_waits_with_consumed_intent_then_checks_actual_product(self):
        for args, op, initial, _, reads in self.remaining_write_cases():
            if op not in {IMPORT, PIC_IMPORT}:
                continue
            with self.subTest(command=args[:2]), self.isolated_case(initial):
                preview = self.preview(args)
                read = self.service.read

                def delayed(endpoint, *params, **kwargs):
                    result = read(endpoint, *params, **kwargs)
                    if endpoint == TASK and len(self.service.task_reads) == 1:
                        row = result['result']['items'][0]
                        row['status'] = 'pending'
                        if args[:2] == ['listing', 'create']:
                            del row['product_id']
                    return result

                with patch.object(self.service, 'read', side_effect=delayed), patch('guard.time.sleep') as wait:
                    code, receipt, error, start = self.apply_once(args, preview)
                self.assertEqual((code, receipt.get('status')), (0, 'verified'), error)
                wait.assert_called_once_with(1)
                _, report, _ = self.invoke(['write', 'inspect', '--intent-id', preview['intent_id']])
                self.assertEqual([row['state'] for row in report['audit']],
                                 ['pending', 'sending', 'waiting', 'verified'])
                sent = next(i for i in range(start, len(self.service.calls))
                            if self.service.calls[i][0] == op)
                self.assertEqual([row[0] for row in self.service.calls[sent + 1:]], [TASK, *reads])
                self.assertEqual(self.service.task_reads, [{'task_id': 701}] * 2)
                self.assert_local_receipt(receipt, 0)
                self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
                self.assertEqual(len(self.service.writes), 1)

    def test_import_task_number_is_not_completion(self):
        for args, op, initial, _, _ in self.remaining_write_cases():
            if op not in {IMPORT, PIC_IMPORT}:
                continue
            for status in ('pending', 'failed'):
                with self.subTest(command=args[:2], status=status), self.isolated_case(initial):
                    preview = self.preview(args)
                    self.service.task_status = status
                    with patch('guard.time.sleep') as wait:
                        code, receipt, error, start = self.apply_once(args, preview)
                    delays = [1, 2, 4] if status == 'pending' else []
                    self.assertEqual([c.args[0] for c in wait.call_args_list], delays)
                    self.assertNotEqual(code, 0, error)
                    self.assertEqual(receipt.get('status'), 'unknown')
                    self.assertEqual(receipt.get('task_id'), 701)
                    self.assertEqual(self.service.task_reads, [{'task_id': 701}] * (1 + len(delays)))
                    sent = next(i for i in range(start, len(self.service.calls))
                                if self.service.calls[i][0] == op)
                    self.assertEqual([row[0] for row in self.service.calls[sent + 1:]],
                                     [TASK] * (1 + len(delays)))
                    self.assert_local_receipt(receipt, code)
                    self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
                    self.assertEqual(len(self.service.writes), 1)

    def test_wait_failure_preserves_receipt_and_blocks_replay_and_new_preview(self):
        args = ['image', 'replace', '--offer', 'offline-offer', '--image', C]
        for case in ('disconnect', 'interrupt', 'wrong_identity', 'stale', 'timeout'):
            with self.subTest(case=case), self.isolated_case({'stale': case == 'stale'}):
                preview = self.preview(args)
                read = self.service.read

                def transition(endpoint, *params, **kwargs):
                    result = read(endpoint, *params, **kwargs)
                    if endpoint == TASK:
                        row = result['result']['items'][0]
                        if len(self.service.task_reads) == 1 or case == 'timeout':
                            row['status'] = 'pending'
                        elif case == 'disconnect':
                            raise ConnectionError('read interrupted')
                        elif case == 'wrong_identity':
                            row['product_id'] = 42
                    return result

                with patch.object(self.service, 'read', side_effect=transition), patch(
                        'guard.time.sleep', side_effect=KeyboardInterrupt if case == 'interrupt' else None):
                    code, receipt, _, _ = self.apply_once(args, preview)
                self.assertNotEqual(code, 0)
                if case != 'interrupt':
                    self.assertEqual(receipt.get('status'), 'unknown')
                ident = preview['intent_id']
                _, saved, _ = self.invoke(['write', 'status', '--intent-id', ident])
                self.assertEqual((saved['status'], saved['task_id']), ('unknown', 701))
                _, report, _ = self.invoke(['write', 'inspect', '--intent-id', ident])
                self.assertIn('waiting', [row['state'] for row in report['audit']])
                self.assertFalse(report['retry_allowed'])
                for command, token in [(args, ''), ([*args, '--apply'], preview['confirmation'] + '\n')]:
                    code, blocked, _ = self.invoke(command, token)
                    self.assertNotEqual(code, 0)
                    self.assertEqual(blocked['status'], 'unknown')
                self.assertEqual(len(self.service.writes), 1)

    def test_description_line_breaks_roundtrip_and_other_fields_reject_controls(self):
        attrs = Path(self.home) / 'attributes.json'
        args = ['listing', 'update', *LISTING_OPTIONS, '--attributes-file', str(attrs)]
        for ident, value in [(4191, 'a\tb'), (4191, 'a\rb'), (4191, 'a\x00b'),
                             (4190, 'a\nb'), (4190, 'a\r\nb')]:
            with self.subTest(ident=ident, value=value):
                attrs.write_text(json.dumps([{'id': ident, 'values': [{'value': value}]}]))
                self.assertNotEqual(self.invoke(args)[0], 0)
        for value in ('a\nb', 'a\r\nb'):
            with self.subTest(value=value):
                attrs.write_text(json.dumps([{'id': 4191, 'values': [{'value': value}]}]))
                invalid = args.copy()
                invalid[invalid.index('--name') + 1] = value
                self.assertNotEqual(self.invoke(invalid)[0], 0)
                self.roundtrip(args, IMPORT)
                item = self.service.writes[-1][3]['items'][0]
                self.assertEqual(item['attributes'][0]['values'][0]['value'], 'a\nb')
                # Simulate CRLF in the stored before snapshot on the next update.
                self.service.details['attributes'][0]['values'][0]['value'] = 'a\r\nb'

    def test_remaining_commands_reject_extra_options_and_cross_store(self):
        for args, _, initial, _, _ in self.remaining_write_cases():
            with self.subTest(command=args[:2]), self.isolated_case(initial):
                code, _, _ = self.invoke([*args, '--raw-body', '{}'])
                self.assertNotEqual(code, 0)
                self.assertEqual(self.service.writes, [])
                preview = self.preview(args)
                code, _, _ = self.invoke([*args, '--apply'], preview['confirmation'] + '\n', store='other')
                self.assertNotEqual(code, 0)
                self.assertEqual(self.service.writes, [])

    def test_baseline_inventory(self):
        self.assertEqual(set(self.service.methods), set(contracts.METHODS))
        for op in ('PromosProductsActivate', 'ActionsProductsDeactivate'):
            with self.subTest(operation=op):
                self.assertNotIn(op, self.service.methods)
                self.assertNotIn(op, contracts.METHODS)
        self.assertIn('ActionsProductsUpdate', self.service.methods)
        self.assertIn('ActionsProductsUpdate', contracts.METHODS)

    def test_price_roundtrip(self):
        self.roundtrip(PRICE_ARGS, PRICE)
        self.assertEqual(self.service.writes[0][3], {
            'prices': [{'product_id': 41, 'price': '123.45', 'currency_code': 'RUB'}]})
        self.assertEqual(self.service.price, 123.45)

    def test_stock_roundtrip(self):
        self.roundtrip(STOCK_ARGS, STOCK)
        self.assertEqual(self.service.quantity, 8)

    def test_archive_roundtrip(self):
        self.roundtrip(ARCHIVE_ARGS, ARCHIVE)
        self.assertTrue(self.service.archived)

    def test_ads_activate_roundtrip_and_path(self):
        self.roundtrip(['ads', 'activate', '--campaign-id', '123'], 'ActivateCampaign')
        self.assertEqual(self.service.writes[0][1:], (
            'POST', '/api/client/campaign/123/activate', {}, {}))

    def test_price_get_conflicting_offer_is_partial(self):
        self.service.product_fields['offer_id'] = '001'
        code, result, error = self.invoke(['price', 'get', '--sku', '501'])
        self.assertEqual(code, 1, error)
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'][0]['offer_id'], '001')
        self.assertNotIn('price', result['items'][0])
        self.assertFalse(self.service.writes)

    def test_order_machine_filter_missing_identity_is_partial(self):
        for scheme in ('fbs', 'fbo'):
            with self.subTest(scheme=scheme):
                line = {'offer_id': '001', 'sku': 501}
                row = {'posting_number': 'a', 'products': [line, {'sku': 501}]}
                with patch.object(self.service, 'read', return_value={
                        'postings': [row], 'has_next': False}):
                    code, result, error = self.invoke(['--machine', 'order', 'list',
                        '--scheme', scheme, '--offer-id', '001'])
                self.assertEqual(code, 1, error)
                self.assertFalse(result['complete'])
                self.assertFalse(result['ok'])
                self.assertEqual(result['data']['items'], [dict(row, products=[line])])
                self.assertFalse(self.service.writes)

    def test_bid_non_target_change_rejects_confirmation(self):
        self.service.ad_products.append({'sku': '502', 'bid': '3000000'})
        preview = self.preview(BID_ARGS)
        self.service.ad_products[1]['bid'] = '3000001'
        code, result, error = self.invoke([*BID_ARGS, '--apply'], preview['confirmation'] + '\n')
        self.assertNotEqual(code, 0, error)
        self.assertEqual(result['status'], 'rejected')
        self.assertFalse(self.service.writes)

    def test_bid_non_target_on_second_page_must_survive_and_never_resend(self):
        for changed in (False, True):
            with self.subTest(changed=changed), self.isolated_case({}):
                other = {'sku': '502', 'bid': '3000000'}
                self.service.product_pages = {
                    1: {'products': self.service.ad_products, 'has_next': True},
                    2: {'products': [other], 'has_next': False},
                }
                preview = self.preview(BID_ARGS)
                original = self.service.write

                def write(op, body):
                    receipt = original(op, body)
                    self.service.product_pages[1]['products'] = self.service.ad_products
                    if changed:
                        other['bid'] = '3000001'
                    return receipt

                with patch.object(self.service, 'write', write):
                    code, result, error, _ = self.apply_once(BID_ARGS, preview)
                self.assertEqual((code, result['status']),
                                 (1, 'unknown') if changed else (0, 'verified'), error)
                self.assertEqual(self.service.writes[0][3],
                                 {'bids': [{'sku': '501', 'bid': '2000000'}]})
                self.assert_local_receipt(result, code)
                self.invoke([*BID_ARGS, '--apply'], preview['confirmation'] + '\n')
                self.assertEqual(len(self.service.writes), 1)

    def test_ads_deactivate_roundtrip(self):
        self.service.campaign_state = 'CAMPAIGN_STATE_RUNNING'
        self.roundtrip(['ads', 'deactivate', '--campaign-id', '123'], 'DeactivateCampaign')

    def test_promo_decimal_roundtrip(self):
        self.assertIsNone(self.service.member)
        self.roundtrip(PROMO_ARGS, 'ActionsProductsUpdate')
        self.assertEqual(self.service.writes[0][3], {'action_id': 9, 'products': [
            {'product_id': 41, 'action_price': {'amount': '89.25', 'currency': 'RUB'},
             'stock': 3}]})
        self.assertEqual(self.service.member, {
            'id': 41, 'action_price': {'amount': '89.25', 'currency': 'RUB'}, 'stock': 3})

    def test_promo_previews_warn_about_product_card_price_limit(self):
        for args, _, initial, _, _ in self.remaining_write_cases():
            if args[0] != 'promo':
                continue
            with self.subTest(command=args[:2]), self.isolated_case(initial):
                preview = self.preview(args)
                self.assertEqual(preview['plan']['op'], 'ActionsProductsUpdate')
                warning = preview['plan'].get('warning')
                self.assertIsInstance(warning, str)
                self.assertIn('商品卡', warning)
                self.assertIn('限价', warning)

    def test_promo_leave_is_rejected_without_submission(self):
        args = ['promo', 'leave', '--product-id', '41', '--action-id', '9']
        for member in (None, {'id': 41, 'action_price': {
                'amount': '95.00', 'currency': 'RUB'}, 'stock': 2}):
            with self.subTest(member=member), self.isolated_case({'member': member}):
                with patch.object(Gateway, 'submit', side_effect=AssertionError('No submission')) as submit:
                    for suffix, confirmation in (([], ''), (['--apply'], 'yes\n')):
                        code, result, _ = self.invoke([*args, *suffix], confirmation)
                        self.assertNotEqual(code, 0)
                        self.assertEqual(result.get('status'), 'blocked')
                    submit.assert_not_called()
                self.assertEqual(self.service.writes, [])

    def test_promo_requires_strict_receipt_without_retry(self):
        receipts = (
            {},
            {'result': {'product_ids': [41], 'rejected': []}},
            {'active_product_ids': [41], 'deactivated_product_ids': [],
             'rejected': [], 'warnings': []},
            {'active_product_ids': ['42'], 'deactivated_product_ids': [],
             'rejected': [], 'warnings': []},
            {'active_product_ids': ['41'], 'deactivated_product_ids': ['41'],
             'rejected': [], 'warnings': []},
            {'active_product_ids': ['41'], 'deactivated_product_ids': [],
             'rejected': [{'product_id': '41'}], 'warnings': []},
            {'active_product_ids': ['41'], 'deactivated_product_ids': [],
             'rejected': [], 'warnings': ['uncertain']},
        )
        for args, _, initial, _, _ in self.remaining_write_cases():
            if args[0] != 'promo':
                continue
            for response in receipts:
                with self.subTest(command=args[:2], response=response), self.isolated_case(initial):
                    preview = self.preview(args)
                    write = self.service.write

                    def bad_receipt(op, body):
                        write(op, body)
                        return deepcopy(response)

                    with patch.object(self.service, 'write', side_effect=bad_receipt):
                        code, receipt, error, start = self.apply_once(args, preview)
                    self.assertNotEqual(code, 0, error)
                    self.assertEqual(receipt.get('status'), 'unknown')
                    sent = next(i for i in range(start, len(self.service.calls))
                                if self.service.calls[i][0] == 'ActionsProductsUpdate')
                    self.assertEqual(self.service.calls[sent + 1:], [])
                    self.assert_local_receipt(receipt, code)
                    self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
                    self.assertEqual(len(self.service.writes), 1)

    def test_promo_requires_amount_currency_and_stock_readback(self):
        members = (
            None,
            {'id': 42, 'action_price': {'amount': '89.25', 'currency': 'RUB'}, 'stock': 3},
            {'id': 41, 'action_price': 89.25, 'stock': 3},
            {'id': 41, 'action_price': {'amount': '89.25'}, 'stock': 3},
            {'id': 41, 'action_price': {'amount': '89.25', 'currency': 'USD'}, 'stock': 3},
            {'id': 41, 'action_price': {'amount': '89.24', 'currency': 'RUB'}, 'stock': 3},
            {'id': 41, 'action_price': {'amount': '89.25', 'currency': 'RUB'}, 'stock': '3'},
            {'id': 41, 'action_price': {'amount': '89.25', 'currency': 'RUB'}},
        )
        for args, _, initial, _, _ in self.remaining_write_cases():
            if args[0] != 'promo':
                continue
            for member in members:
                with self.subTest(command=args[:2], member=member), self.isolated_case(initial):
                    preview = self.preview(args)
                    write = self.service.write

                    def mismatched_readback(op, body):
                        receipt = write(op, body)
                        self.service.member = deepcopy(member)
                        return receipt

                    with patch.object(self.service, 'write', side_effect=mismatched_readback):
                        code, receipt, error, start = self.apply_once(args, preview)
                    self.assertNotEqual(code, 0, error)
                    self.assertEqual(receipt.get('status'), 'unknown')
                    sent = next(i for i in range(start, len(self.service.calls))
                                if self.service.calls[i][0] == 'ActionsProductsUpdate')
                    self.assertEqual([row[0] for row in self.service.calls[sent + 1:]],
                                     [INFO, 'ActionsProducts'])
                    self.assert_local_receipt(receipt, code)
                    self.invoke([*args, '--apply'], preview['confirmation'] + '\n')
                    self.assertEqual(len(self.service.writes), 1)

    def test_preview_with_switch_off_apply_requires_exact_one(self):
        for value in ('', '0', 'true', '01'):
            with self.subTest(value=value), TemporaryDirectory(prefix='ozon-integration-switch-') as home:
                with patch.dict(os.environ, {'HOME': str(Path(home).resolve()),
                                              'OZON_LITE_ENABLE_WRITES': value}):
                    preview = self.preview(PRICE_ARGS)
                    code, receipt, _ = self.invoke([*PRICE_ARGS, '--apply'], preview['confirmation'] + '\n')
                    self.assertNotEqual(code, 0)
                    self.assertEqual(receipt.get('status'), 'rejected')
                    self.assertEqual(self.service.writes, [])

    def test_apply_switch_is_checked_after_enabled_preview(self):
        preview = self.preview(PRICE_ARGS)
        for value in ('', '0', 'true', '01'):
            with self.subTest(value=value), patch.dict(os.environ, {'OZON_LITE_ENABLE_WRITES': value}):
                code, result, _ = self.invoke([*PRICE_ARGS, '--apply'], preview['confirmation'] + '\n')
                self.assertNotEqual(code, 0)
                self.assertEqual(result.get('status'), 'rejected')
        self.assertEqual(self.service.writes, [])

    def test_write_requires_explicit_store_even_with_default(self):
        with patch.dict(os.environ, {'OZON_DEFAULT_STORE': 'offline'}):
            code, _, _ = self.invoke(PRICE_ARGS, store=None)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.service.calls, [])
        self.assertEqual(self.service.writes, [])

    def test_confirmation_and_store_binding(self):
        preview = self.preview(PRICE_ARGS)
        for line in ('', 'yes\n', preview['confirmation'][:-1] + '!\n'):
            code, result, _ = self.invoke([*PRICE_ARGS, '--apply'], line)
            self.assertNotEqual(code, 0)
            self.assertEqual(result.get('status'), 'rejected')
        code, _, _ = self.invoke([*PRICE_ARGS, '--apply'], preview['confirmation'] + '\n', store='other')
        self.assertNotEqual(code, 0)
        with patch.dict(os.environ, {'OZON_API_KEY': 'offline-rotated-key'}):
            code, result, _ = self.invoke([*PRICE_ARGS, '--apply'], preview['confirmation'] + '\n')
            self.assertNotEqual(code, 0)
            self.assertEqual(result.get('status'), 'rejected')
        self.assertEqual(self.service.writes, [])

    def test_unknown_after_disconnect_never_resends_and_status_is_local(self):
        preview = self.preview(PRICE_ARGS)
        self.service.disconnect = True
        for _ in range(2):
            code, result, _ = self.invoke([*PRICE_ARGS, '--apply'], preview['confirmation'] + '\n')
            self.assertNotEqual(code, 0)
            self.assertEqual(result.get('status'), 'unknown')
            self.assertEqual(len(self.service.writes), 1)
        before = len(self.service.calls)
        code, result, _ = self.invoke(['write', 'status', '--intent-id', preview['intent_id']])
        self.assertNotEqual(code, 0)
        self.assertEqual(result.get('status'), 'unknown')
        self.assertEqual(len(self.service.calls), before)
        code, blocked, _ = self.invoke(PRICE_ARGS)
        self.assertNotEqual(code, 0)
        self.assertEqual(blocked.get('status'), 'unknown')
        self.assertEqual(len(self.service.writes), 1)

    def test_success_receipt_without_matching_readback_is_unknown(self):
        preview = self.preview(PRICE_ARGS)
        self.service.stale = True
        code, result, _ = self.invoke([*PRICE_ARGS, '--apply'], preview['confirmation'] + '\n')
        self.assertNotEqual(code, 0)
        self.assertEqual(result.get('status'), 'unknown')
        self.assertEqual(len(self.service.writes), 1)

    def test_home_and_store_status_isolation(self):
        preview = self.preview(PRICE_ARGS)
        code, result, _ = self.invoke(['write', 'status', '--intent-id', preview['intent_id']], store='other')
        self.assertNotEqual(code, 0)
        self.assertEqual(result.get('status'), 'rejected')
        with TemporaryDirectory(prefix='ozon-integration-other-') as other:
            with patch.dict(os.environ, {'HOME': str(Path(other).resolve())}):
                code, result, _ = self.invoke(['write', 'status', '--intent-id', preview['intent_id']])
                self.assertNotEqual(code, 0)
                self.assertEqual(result.get('status'), 'rejected')
        code, result, _ = self.invoke(['write', 'status', '--intent-id', preview['intent_id']])
        self.assertNotEqual(code, 0)
        self.assertEqual(result.get('status'), 'pending')
        self.assertEqual(self.service.writes, [])

    def test_concurrent_confirmation_sends_once(self):
        preview = self.preview(PRICE_ARGS)
        barrier = threading.Barrier(2)

        def apply():
            barrier.wait(timeout=5)
            return self.invoke([*PRICE_ARGS, '--apply'], preview['confirmation'] + '\n')

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(apply) for _ in range(2)]
            results = [future.result(timeout=15) for future in futures]
        self.assertEqual(len(self.service.writes), 1)
        self.assertEqual(sum(result[1].get('status') == 'verified' for result in results), 1)

    def test_invalid_business_arguments_never_write(self):
        for args in (
            [*PRICE_ARGS, '--unexpected', 'x'],
            ['price', 'set', '--product-id', '41', '--price', 'NaN', '--currency', 'RUB'],
            ['stock', 'set', '--product-id', '41', '--warehouse-id', '7', '--quantity', '-1'],
            ['listing', 'archive', '--product-id', '0'],
            ['ads', 'activate', '--campaign-id', '../123'],
            [*PRICE_ARGS, '--product-id', '42'],
        ):
            with self.subTest(args=args):
                code, _, _ = self.invoke(args)
                self.assertNotEqual(code, 0)
        self.assertEqual(self.service.writes, [])

    def test_api_single_page_extracts_path_and_query(self):
        self.service.product_pages = {1: {'products': [{'sku': '501'}], 'has_next': True}}
        code, result, error = self.invoke(['api', 'call', PRODUCTS, '--campaignId', '123',
                                           '--page', '1', '--pageSize', '5'])
        self.assertEqual(code, 0, error)
        self.assertEqual(result, self.service.product_pages[1])
        self.assertEqual(self.service.calls, [(PRODUCTS, 'GET',
            '/api/client/campaign/123/v2/products', None, {'page': 1, 'pageSize': 5})])
        self.assertEqual(self.service.writes, [])

    def test_api_all_follows_pages(self):
        self.service.product_pages = {
            1: {'products': [{'sku': '501'}], 'has_next': True},
            2: {'products': [{'sku': '502'}], 'has_next': False},
        }
        code, result, error = self.invoke(['api', 'call', PRODUCTS, '--campaignId', '123',
                                           '--page', '1', '--pageSize', '5', '--all'])
        self.assertEqual(code, 0, error)
        self.assertTrue(result['complete'])
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['items'], [{'sku': '501'}, {'sku': '502'}])
        self.assertEqual(self.service.calls, [(PRODUCTS, 'GET',
            '/api/client/campaign/123/v2/products', None, {'page': page, 'pageSize': 5})
            for page in (1, 2)])
        self.assertEqual(self.service.writes, [])


if __name__ == '__main__':
    unittest.main()
