"""Allow only the six synthetic Seller reads used by this rehearsal."""
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

import cli
from business import OPS
from gateway import Gateway

STORES = ('pilot-a', 'pilot-b')
LIST = 'ProductAPI_GetProductList'
METHODS = json.loads(Path(cli.__file__).with_name('contracts.json').read_bytes())['methods']


def read(store, day, op, params):
    base = 100 * (STORES.index(store) + 1)
    rows = [{'product_id': base + i, 'sku': base + i + 10, 'offer_id': f'{store}-{i}'}
            for i in (1, 2)]
    if op == LIST:
        offset = {'': 0, 'second': 1}[params.get('last_id', '')]
        return {'result': {'items': [rows[offset]], 'total': 2,
                           'last_id': 'second' if offset == 0 else ''}}
    if op == OPS['product']:
        return {'items': [dict(r, id=r['product_id']) for r in rows
                          if str(r['product_id']) in params['product_id']]}
    if op in (OPS['stock'], OPS['price']):
        items = []
        for r in rows:
            if str(r['product_id']) not in params['filter']['product_id']:
                continue
            if op == OPS['stock']:
                items.append(dict(r, stocks=[{'type': 'fbo', 'sku': r['sku'], 'present': 3,
                                              'reserved': 0, 'warehouse_ids': [41],
                                              'shipment_type': 'general'}]))
            else:
                items.append(dict(r, price={'price': 12.34, 'currency_code': 'RUB'}))
        return {'items': items, 'cursor': '', 'has_next': False}
    if op in (OPS['fbs'], OPS['fbo']):
        scheme = 'fbs' if op == OPS['fbs'] else 'fbo'
        if store == 'pilot-b' and scheme == 'fbo':
            return {'postings': [], 'has_next': False}
        offset = {'': 0, 'second': 1}[params['cursor']]
        more = scheme == 'fbs' and offset == 0
        stamp = f'{day}T10:00:00+03:00'
        posting = {'posting_number': f'{store}-{scheme}-{offset}', 'status': 'delivered',
                   'created_at': stamp, 'in_process_at': stamp,
                   'order_id': base + (20 if scheme == 'fbs' else 30) + offset,
                   'products': [dict(rows[offset], quantity=1, price='12.34')]}
        return {'postings': [posting], 'cursor': 'second' if more else '', 'has_next': more}
    raise AssertionError('Unexpected operation')


def invoke(home, store, day, args):
    def tool(gateway, name, request):
        if gateway.store != store or store not in STORES:
            raise AssertionError('Wrong store')
        op = request['operation_id']
        if name == 'ozon_describe_method':
            return METHODS[op]
        if name == 'ozon_call_method':
            return {'ok': True, 'response': read(store, day, op, request['params'])}
        raise AssertionError('Unexpected transport')

    env = {'HOME': str(home), 'TMPDIR': str(home), 'OZON_CLI_STORE': store,
           'OZON_CLIENT_ID': 'synthetic', 'OZON_API_KEY': 'synthetic-only'}
    out = io.StringIO()
    with (patch.dict(os.environ, env, clear=True), patch.object(Gateway, '_tool', tool),
          patch.object(Gateway, '_request', side_effect=AssertionError),
          patch('socket.socket', side_effect=AssertionError),
          patch('subprocess.Popen', side_effect=AssertionError)):
        code = cli.main(['--machine', *args, '--store', store], stdin=io.StringIO(),
                        stdout=out, stderr=io.StringIO(), environ=env)
    return code, json.loads(out.getvalue())
