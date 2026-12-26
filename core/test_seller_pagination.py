"""Synthetic continuation regressions; no real transport or credentials."""
import io
import json
import types
import unittest
from unittest.mock import Mock, patch

from core.cli import main
from core.live_reads import SELLER_REMOTE_PAGINATION


class SellerPaginationTests(unittest.TestCase):
    def invoke(self, command, spec, args):
        out, err = io.StringIO(), io.StringIO()
        code = main(command.split() + ['--store', 'demo'] + args,
                    registry={command: spec}, stdout=out, stderr=err)
        return code, json.loads(out.getvalue())

    def test_real_trade_handle_opaque_warehouse_continuation(self):
        import trade
        import trade_reads
        spec = {**trade.COMMANDS['warehouse list'], 'handle': trade.handle}
        response = {'result': {'warehouses': [{'warehouse_id': 22, 'name': 'second'}],
                               'cursor': 'next-opaque', 'has_next': True}}
        with patch.object(trade_reads, 'seller_read', return_value=response) as network:
            code, result = self.invoke('warehouse list', spec,
                                      ['--live', 'seller', '--cursor', 'abc',
                                       '--limit', '1', '--max-pages', '1'])
        self.assertEqual(code, 4)
        item = result['items'][0]
        self.assertEqual([r['warehouse_id'] for r in item['records']], ['22'])
        self.assertFalse(result['complete'])
        self.assertFalse(item['complete'])
        self.assertEqual(item['read_meta']['next_cursor'], 'next-opaque')
        self.assertIn('resumed_page_not_full_dataset', item['read_meta']['missing_reasons'])
        self.assertEqual(network.call_count, 1)
        self.assertEqual(network.call_args.args[2]['cursor'], 'abc')

    def test_real_trade_handle_numeric_promo_continuation(self):
        import trade
        import trade_reads
        command = 'promo members'
        spec = {**trade.COMMANDS[command], 'handle': trade.handle}
        response = {'result': {'products': [{'id': 72, 'price': '10.00'}],
                               'last_id': '3', 'total': 3}}
        with patch.object(trade_reads, 'seller_read', return_value=response) as network:
            code, result = self.invoke(command, spec,
                                      ['--live', 'seller', '--action-id', '1',
                                       '--cursor', '2', '--limit', '1'])
        self.assertEqual(code, 4)
        item = result['items'][0]
        self.assertEqual([r['product_id'] for r in item['records']], ['72'])
        self.assertEqual(item['read_meta']['next_cursor'], '3')
        self.assertFalse(item['complete'])
        self.assertEqual(network.call_count, 1)
        self.assertEqual(network.call_args.args[2]['last_id'], '2')

    def test_pure_local_trade_cursor_still_slices(self):
        import trade
        from core.cli import execute, prepare_rows
        from pathlib import Path
        command = 'warehouse list'
        options = {'store': 'demo', 'cursor': '1', 'limit': '1'}
        data = {'warehouses': [{'store': 'demo', 'warehouse_id': str(n)} for n in range(3)],
                'completeness': {'demo': {'warehouses': True}}}
        result = execute(command, {**trade.COMMANDS[command], 'handle': trade.handle},
                         options, prepare_rows(options), data, Path('.unused-state'))
        item = result['items'][0]
        self.assertEqual([r['warehouse_id'] for r in item['records']], ['1'])
        self.assertEqual(item['next_cursor'], '2')

    def test_real_orders_reconcile_remote_cursor_preserves_posting_line(self):
        import orders
        import importlib
        original_import = importlib.import_module
        command = 'return reconcile'
        spec = {**orders.COMMANDS[command], 'handle': orders.handle}
        record = {'store': 'demo', 'return_id': 'R101', 'posting': 'P1',
                  'line_id': 'L1', 'sku': '001', 'category': 'post_delivery_return',
                  'refund': '10.00', 'logistics': 'received',
                  'received_quantity': 1, 'resalable_quantity': 1, 'reversal': '0'}
        data = {'returns': {'records': [record], 'complete': False,
                            'observed_at': '2020-01-01T00:00:00Z'}}
        meta = {'source': 'synthetic', 'status': 'partial',
                'missing_reasons': ['resumed_page_not_full_dataset'],
                'observed_at': '2020-01-01T00:00:00Z', 'next_cursor': '101'}
        collector = Mock(return_value=(data, meta))
        adapter = types.SimpleNamespace(COMMAND_SET={command}, collect=collector)

        def importer(name):
            if name == 'order_reads':
                return adapter
            return original_import(name)

        with patch('core.live_reads.importlib.import_module', side_effect=importer):
            code, result = self.invoke(command, spec,
                                      ['--live', 'seller', '--cursor', '100',
                                       '--include', 'posting-lines', '--limit', '1'])
        self.assertEqual(code, 4)
        item = result['items'][0]
        self.assertEqual(len(item['records']), 1)
        self.assertEqual(item['records'][0]['sku'], '001')
        self.assertTrue(item['records'][0]['reconciliation']['refund']['known'])
        self.assertEqual(item['read_meta']['next_cursor'], '101')
        self.assertFalse(result['complete'])
        self.assertEqual(collector.call_count, 1)
        for argument in collector.call_args.args[1:]:
            self.assertEqual(argument['cursor'], '100')
            self.assertEqual(argument['include'], 'posting-lines')

    def test_real_finance_handlers_receive_consumed_cursor_pages(self):
        import finance
        import importlib
        original_import = importlib.import_module
        for command, key in [('finance accruals', 'accruals'),
                             ('finance export', 'transactions')]:
            with self.subTest(command=command):
                spec = {**finance.COMMANDS[command], 'handle': finance.handle}
                data = {'finance': {key: {
                    'rows': [{'store': 'demo', 'row_id': 'A2', 'amount': '-1.25',
                              'currency': 'RUB', 'date': '2020-01-01'}],
                    'cursor': 'consumed-token', 'next_cursor': 'next-token',
                    'complete': False, 'pages_fetched': 1,
                    'observed_at': '2020-01-02T00:00:00Z'}}}
                meta = {'source': 'synthetic', 'status': 'partial',
                        'missing_reasons': ['earlier_pages_not_requested'],
                        'observed_at': '2020-01-02T00:00:00Z'}
                collector = Mock(return_value=(data, meta))
                adapter = types.SimpleNamespace(COMMAND_SET={command}, collect=collector)

                def importer(name):
                    if name == 'finance_reads':
                        return adapter
                    return original_import(name)

                with patch('core.live_reads.importlib.import_module', side_effect=importer):
                    code, result = self.invoke(command, spec,
                                              ['--live', 'seller', '--cursor', 'consumed-token'])
                self.assertEqual(code, 4)
                item = result['items'][0]
                self.assertEqual([r['row_id'] for r in item['rows']], ['A2'])
                self.assertEqual(item['known_row_totals'], {'RUB': '-1.25'})
                self.assertEqual(item['read_meta']['next_cursor'], 'next-token')
                self.assertEqual(item['pagination']['next_cursor'], 'next-token')
                if command == 'finance export':
                    self.assertEqual(item['export_rows'], item['rows'])
                self.assertEqual(collector.call_count, 1)
                self.assertEqual(collector.call_args.args[1]['cursor'], 'consumed-token')

    def test_remote_cursor_removed_from_both_handler_arguments_only(self):
        # Contract-level coverage for all routed commands, including finance's
        # page-number cursor. Real trade integration is tested separately above.
        import importlib
        original_import = importlib.import_module
        for command in sorted(SELLER_REMOTE_PAGINATION):
            with self.subTest(command=command):
                handler = Mock(return_value={'status': 'ok', 'records': [{'id': 'kept'}]})
                spec = {'id': 'TEST', 'mode': 'R', 'help': 'synthetic',
                        'options': [], 'handle': handler}
                key = 'transactions' if command == 'finance export' else command.split()[1]
                data = {'finance': {key: {'rows': [{'amount': '1'}], 'next_cursor': '3'}}}
                meta = {'source': 'synthetic', 'status': 'partial',
                        'missing_reasons': ['resumed_page_not_full_dataset'],
                        'observed_at': '2020-01-01T00:00:00Z', 'next_cursor': '3'}
                if command.startswith('finance '):
                    meta.pop('next_cursor')  # finance stores it in the envelope
                collector = Mock(return_value=(data, meta))
                adapter = types.SimpleNamespace(COMMAND_SET={command}, collect=collector)

                def importer(name):
                    if name == 'catalog_reads':
                        return adapter
                    return original_import(name)

                with patch('core.live_reads.importlib.import_module', side_effect=importer):
                    code, result = self.invoke(command, spec,
                                               ['--live', 'seller', '--cursor', '2'])
                self.assertEqual(code, 4)
                self.assertEqual(collector.call_args.args[1]['cursor'], '2')
                self.assertEqual(collector.call_args.args[2]['cursor'], '2')
                self.assertNotIn('cursor', handler.call_args.args[1])
                self.assertNotIn('cursor', handler.call_args.args[2])
                self.assertEqual(result['items'][0]['read_meta']['next_cursor'], '3')


if __name__ == '__main__':
    unittest.main()
