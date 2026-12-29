"""Offline CLI -> Gateway.supply -> _request boundary regressions.

Only discovery and the final async transport are replaced.  In particular,
command registration, parsing, binding, contract checks and supply validation
remain real.  The supervisor runs these tests; no installed MCP is needed.
"""
import copy
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cli
from gateway import Gateway


STATES = (
    'DATA_FILLING', 'READY_TO_SUPPLY', 'ACCEPTED_AT_SUPPLY_WAREHOUSE',
    'IN_TRANSIT', 'ACCEPTANCE_AT_STORAGE_WAREHOUSE',
    'REPORTS_CONFIRMATION_AWAITING', 'REPORT_REJECTED', 'COMPLETED',
    'REJECTED_AT_SUPPLY_WAREHOUSE', 'CANCELLED', 'OVERDUE',
)
BUNDLE_REASON = 'POST without read indicators (default-to-write)'
PRIVATE = 'SYNTHETIC_PRIVATE_FIELD_MUST_NOT_ESCAPE'
ENV = {
    'OZON_CLI_STORE': 'demo',
    'OZON_CLIENT_ID': 'synthetic-client',
    'OZON_API_KEY': 'synthetic-not-a-real-key',
}
ROUTES = {
    '/v3/supply-order/list': 'SupplyOrderList',
    '/v3/supply-order/get': 'SupplyOrderGet',
    '/v1/supply-order/bundle': 'SupplyOrderBundle',
}


def order(oid):
    children = [{'supply_id': oid * 10 + 1, 'bundle_id': 'b%dA' % oid}]
    if oid == 1:
        children.append({'supply_id': 12, 'bundle_id': 'b1B'})
    return {
        'order_id': oid, 'order_number': 'N%d' % oid,
        'state': STATES[(oid - 1) % len(STATES)],
        'created_date': '2020-01-01T00:00:00Z',
        'state_updated_date': '2020-01-02T00:00:00Z',
        'supplies': children, 'address': PRIVATE,
    }


def line(sku, quantity=2):
    return {'sku': sku, 'offer_id': 'offer-%d' % sku,
            'quantity': quantity, 'address': PRIVATE}


def page(items, total=None, more=False, cursor='live-terminal'):
    return {'items': items, 'total_count': len(items) if total is None else total,
            'has_next': more, 'last_id': cursor, 'address': PRIVATE}


class SupplyBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Fixed project asset, not an installed MCP, home directory or fixture
        # path supplied through the environment.  Keep the real wire schemas.
        asset = json.loads(Path(__file__).with_name('contracts.json').read_text(encoding='utf-8'))
        cls.descriptions = {
            op: copy.deepcopy(asset['methods'][op]) for op in ROUTES.values()
        }
        # contracts.json intentionally omits prose. ops.txt records this exact
        # installed safety heuristic; do not mislabel the bundle as safety=read.
        cls.descriptions['SupplyOrderBundle']['safety_reason'] = BUNDLE_REASON

    def setUp(self):
        self.requests = []
        self.described = []

    def response(self, op, body):
        if op == 'SupplyOrderList':
            if not body.get('last_id'):
                return {'order_ids': list(range(1, 41)), 'last_id': 'list-next',
                        'has_next': True}
            self.assertEqual(body['last_id'], 'list-next')
            return {'order_ids': list(range(41, 56)), 'last_id': '', 'has_next': False}
        if op == 'SupplyOrderGet':
            return {'orders': [order(int(oid)) for oid in body['order_ids']]}
        bid = body['bundle_ids'][0]
        if bid == 'b1A':
            if not body.get('last_id'):
                return page([line(7)], total=2, more=True, cursor='bundle-next')
            self.assertEqual(body['last_id'], 'bundle-next')
            # Replayed identical lines must not be counted twice. A terminal
            # bundle cursor need not be empty (old red.txt correction).
            return page([line(7), line(8, 1)], total=2)
        if bid == 'b1B':
            return page([line(7, 3)])
        return page([line(1000 + int(bid[1:-1]))])

    def invoke(self, args=(), *, response=None, mutate_description=None, env=None,
               prefix=('supply', 'export')):
        environ = dict(ENV if env is None else env)
        responder = self.response if response is None else response
        out, err = io.StringIO(), io.StringIO()
        owner = self

        def tool(gateway, name, arguments):
            owner.assertEqual(name, 'ozon_describe_method')
            owner.assertEqual(set(arguments), {'operation_id'})
            op = arguments['operation_id']
            owner.assertIn(op, owner.descriptions)
            owner.described.append(op)
            description = copy.deepcopy(owner.descriptions[op])
            if mutate_description is not None:
                mutate_description(op, description)
            return description

        async def request(gateway, api, method, path, body, query):
            owner.assertEqual((gateway.store, api, method, query),
                              ('demo', 'seller', 'POST', {}))
            owner.assertIn(path, ROUTES)
            op = ROUTES[path]
            owner.assertEqual(owner.described[-1], op)
            owner.requests.append((op, copy.deepcopy(body)))
            return copy.deepcopy(responder(op, body))

        # No Gateway/session/command mocks: a mistaken generic call would try
        # ozon_call_method and fail the strict description-only fake above.
        # Clearing the environment excludes actual credentials and defaults.
        with patch.dict(os.environ, environ, clear=True), \
                patch.object(Gateway, '_tool', new=tool), \
                patch.object(Gateway, '_request', new=request):
            code = cli.main(list(prefix) + ['--store', 'demo', '--live', 'seller'] + list(args),
                            stdin=io.StringIO(''), stdout=out, stderr=err,
                            environ=environ)
        return code, out.getvalue(), err.getvalue()

    def assert_manifest(self, code, stdout, stderr, expected=3):
        self.assertEqual(code, expected, stderr)
        self.assertEqual(stdout, '')
        manifest = json.loads(stderr)
        self.assertIn(manifest['status'], ('partial', 'blocked'))
        self.assertIs(manifest['coverage']['complete'], False)
        self.assertTrue(manifest['gaps'])
        self.assertNotIn(PRIVATE, stderr)
        self.assertNotIn(ENV['OZON_API_KEY'], stderr)
        return manifest

    def test_recent_all_eleven_states_multibundle_paging_and_get_chunks(self):
        code, out, err = self.invoke()
        self.assertEqual(code, 0, err)
        envelope, manifest = json.loads(out), json.loads(err)
        self.assertEqual(envelope['schemaVersion'], 'fbo-supply.v1')
        self.assertEqual((envelope['store'], envelope['scope'], envelope['withBundle']),
                         ('demo', 'recent', True))
        self.assertEqual(len(envelope['rows']), 55)
        self.assertEqual({row['state'] for row in envelope['rows']}, set(STATES))
        self.assertEqual(manifest['status'], 'ok')
        self.assertIs(manifest['coverage']['complete'], True)
        lists = [body for op, body in self.requests if op == 'SupplyOrderList']
        self.assertEqual(len(lists), 2)
        for body in lists:
            self.assertEqual(set(body['filter']['states']), set(STATES))
            self.assertEqual(len(body['filter']['states']), 11)
            self.assertEqual((body['sort_by'], body['sort_dir'], body['limit']),
                             ('ORDER_STATE_UPDATED_AT', 'DESC', 100))
        chunks = [body['order_ids'] for op, body in self.requests if op == 'SupplyOrderGet']
        self.assertEqual([len(chunk) for chunk in chunks], [50, 5])
        self.assertEqual([int(oid) for chunk in chunks for oid in chunk], list(range(1, 56)))
        first = next(row for row in envelope['rows'] if str(row['order_id']) == '1')
        self.assertEqual({str(item['sku']): item['quantity'] for item in first['items']},
                         {'7': 5, '8': 1})
        bundles = [body for op, body in self.requests if op == 'SupplyOrderBundle']
        self.assertTrue(all(len(body['bundle_ids']) == 1 and body['limit'] == 100
                            for body in bundles))
        self.assertEqual([body.get('last_id', '') for body in bundles
                          if body['bundle_ids'] == ['b1A']], ['', 'bundle-next'])
        self.assertNotIn(PRIVATE, out + err)
        self.assertNotIn(ENV['OZON_API_KEY'], out + err)

    def test_single_order_skips_discovery_but_reads_every_child(self):
        code, out, err = self.invoke(['--supply-id', '1'])
        self.assertEqual(code, 0, err)
        envelope = json.loads(out)
        self.assertEqual(envelope['scope'], 'id')
        self.assertEqual(len(envelope['rows']), 1)
        self.assertNotIn('SupplyOrderList', self.described)
        gets = [body for op, body in self.requests if op == 'SupplyOrderGet']
        self.assertEqual([[int(x) for x in body['order_ids']] for body in gets], [[1]])
        self.assertEqual({body['bundle_ids'][0] for op, body in self.requests
                          if op == 'SupplyOrderBundle'}, {'b1A', 'b1B'})

    def test_partial_failure_is_exit_three_empty_stdout_and_safe_manifest(self):
        def fail_first(op, body):
            if op == 'SupplyOrderBundle' and body['bundle_ids'] == ['b1A']:
                raise RuntimeError(PRIVATE)
            return self.response(op, body)
        manifest = self.assert_manifest(*self.invoke(['--supply-id', '1'], response=fail_first))
        self.assertTrue(any(body.get('bundle_ids') == ['b1B'] for _, body in self.requests))
        self.assertTrue(manifest['orders'])

    def test_batch_partial_failure_does_not_publish_other_complete_orders(self):
        def missing(op, body):
            if op == 'SupplyOrderGet':
                return {'orders': [order(int(oid)) for oid in body['order_ids'] if int(oid) != 2]}
            return self.response(op, body)
        self.assert_manifest(*self.invoke(response=missing))
        self.assertTrue(any(op == 'SupplyOrderBundle' for op, _ in self.requests))

    def test_duplicate_scalars_rejected_before_discovery_or_send(self):
        for extra in (['--store=demo'], ['--live', 'seller'],
                      ['--supply-id', '1', '--supply-id=2'],
                      ['--max-pages', '1', '--max-pages=2'],
                      ['--sort-by', 'ORDER_STATE_UPDATED_AT',
                       '--sort-by=ORDER_STATE_UPDATED_AT']):
            with self.subTest(extra=extra):
                self.requests.clear()
                self.described.clear()
                code, out, err = self.invoke(extra)
                self.assertEqual(code, 2, err)
                self.assertEqual(out, '')
                self.assertTrue(err)
                self.assertEqual(self.requests, [])
                self.assertEqual(self.described, [])

    def test_cross_store_binding_never_discovers_or_sends(self):
        env = dict(ENV, OZON_CLI_STORE='other', OZON_DEFAULT_STORE='demo')
        code, out, err = self.invoke(['--supply-id', '1'], env=env)
        self.assertNotEqual(code, 0)
        self.assertEqual(out, '')
        self.assertTrue(err)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.described, [])

    def test_help_is_offline_even_without_binding_or_credentials(self):
        code, out, err = self.invoke(['--help'], env={})
        self.assertEqual(code, 0, err)
        self.assertIn('supply export', out)
        self.assertEqual(err, '')
        self.assertEqual(self.requests, [])
        self.assertEqual(self.described, [])

    def test_installed_bundle_heuristic_is_exact_not_blanket_write_permission(self):
        for field, value in (('safety_reason', 'unrecognized write reason'),
                             ('path', '/v1/not-the-supply-bundle'),
                             ('method', 'GET')):
            def change(op, description, field=field, value=value):
                if op == 'SupplyOrderBundle':
                    description[field] = value
            with self.subTest(field=field):
                self.requests.clear()
                self.assert_manifest(*self.invoke(['--supply-id', '1'],
                                                 mutate_description=change))
                self.assertFalse(any(op == 'SupplyOrderBundle' for op, _ in self.requests))

    def test_explicit_response_membership_conflicts_never_export(self):
        for location, field, value in (
                ('root', 'store', 'other'), ('root', 'bundle_id', 'wrong'),
                ('line', 'store', 'other'), ('line', 'order_id', 99),
                ('child', 'order_id', 99)):
            def conflict(op, body, location=location, field=field, value=value):
                result = self.response(op, body)
                if location == 'child' and op == 'SupplyOrderGet':
                    result['orders'][0]['supplies'][0][field] = value
                elif op == 'SupplyOrderBundle' and body['bundle_ids'] == ['b1A']:
                    if location == 'root':
                        result[field] = value
                    elif location == 'line':
                        result['items'][0][field] = value
                return result
            with self.subTest(location=location, field=field):
                self.assert_manifest(*self.invoke(['--supply-id', '1'], response=conflict))

    def test_discovery_cursor_contradictions_are_not_complete(self):
        for terminal in ({'order_ids': [1]},
                         {'order_ids': [1], 'last_id': '', 'has_next': True},
                         {'order_ids': [1], 'last_id': 'unexpected', 'has_next': False}):
            def malformed(op, body, terminal=terminal):
                if op == 'SupplyOrderList':
                    return terminal
                return self.response(op, body)
            with self.subTest(terminal=terminal):
                self.assert_manifest(*self.invoke(response=malformed))


if __name__ == '__main__':
    unittest.main()
