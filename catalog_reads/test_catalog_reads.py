"""Offline synthetic tests. Every Seller seam is mocked; no service access."""
import json
import unittest
from unittest.mock import patch

import catalog_reads as reads
from readonly_mcp import AdapterError


class CatalogReadsTests(unittest.TestCase):
    def collect(self, command, row=None, responses=None, options=None):
        opts = {'live': 'seller', 'store': 'demo'}
        opts.update(options or {})
        with patch.object(reads, 'seller_read', side_effect=responses or []) as mock:
            data, meta = reads.collect(command, opts, row or {})
        json.dumps((data, meta))
        self.assertIn(meta['status'], ('ok', 'partial', 'blocked', 'failed'))
        self.assertEqual(meta['source'], 'seller')
        self.assertTrue(meta['observed_at'].endswith('Z'))
        self.assertIsInstance(meta['missing_reasons'], list)
        return data, meta, mock

    def test_opt_in_and_no_execution(self):
        for opts in ({}, {'live': 'performance'}, {'live': 'seller', 'fixture': None},
                     {'live': 'seller', 'source': None}, {'live': 'seller', 'apply': True},
                     {'live': 'seller', 'simulate': True}, {'live': 'seller', 'confirm_stdin': True}):
            with self.subTest(opts=opts), patch.object(reads, 'seller_read') as mock:
                with self.assertRaises(ValueError):
                    reads.collect('category tree', opts, {'store': 'demo'})
                mock.assert_not_called()

    def test_no_generic_or_write_commands(self):
        for command in ('api call', 'listing create', 'product show', 'listing verify', 'listing diff'):
            with self.assertRaises(ValueError):
                reads.collect(command, {'live': 'seller'}, {'store': 'demo'})

    def test_required_and_history_make_zero_calls(self):
        cases = [('category attributes', {}), ('category values', {'category_id': '1', 'type_id': '2'}),
                 ('listing status', {}), ('product rating', {}),
                 ('category tree', {'as_of': '2026-12-01T00:00:00Z'}),
                 ('category tree', {'from': '2026-12-01'}),
                 ('category tree', {'cursor': 'opaque'}), ('product list', {'category_id': '1'})]
        for command, row in cases:
            with self.subTest(command=command, row=row):
                data, meta, mock = self.collect(command, row)
                self.assertEqual(meta['status'], 'blocked')
                mock.assert_not_called()
                self.assertEqual(data, {})

    def test_missing_single_store(self):
        data, meta, mock = self.collect('category tree', options={'store': None})
        self.assertEqual(meta['status'], 'blocked')
        mock.assert_not_called()
        with self.assertRaises(ValueError):
            self.collect('category tree', options={'store': ['a', 'b']})

    def test_validate_before_requests(self):
        for row in ({'limit': True}, {'limit': '0'}, {'max_pages': '101'}, {'language': 'ru'}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.collect('category tree', row)

    def test_row_overrides_options(self):
        _, _, mock = self.collect('category tree', {'store': 'row'}, [{'result': []}])
        self.assertEqual(mock.call_args.args[0], 'row')

    def test_tree_hierarchy_type_leaves(self):
        roots = [{'description_category_id': 10, 'category_name': 'Toys', 'disabled': False,
                  'children': [{'type_id': 20, 'type_name': 'Blocks', 'children': []}]}]
        data, meta, mock = self.collect('category tree', {'language': 'EN'}, [{'result': roots}])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['categories'][1]['parent_id'], '10')
        self.assertEqual(data['categories'][1]['category_id'], 'type:20')
        mock.assert_called_once_with('demo', reads.TREE, {'language': 'EN'})
        from catalog import handle
        out = handle('category tree', {}, {'store': 'demo', 'language': 'EN', 'category_id': '10'}, data)
        self.assertEqual(len(out['items']), 2)

    def test_category_name_search(self):
        data, meta, mock = self.collect('category search', {'text': 'Toy'},
                                      [{'result': [{'description_category_id': 10, 'category_name': 'Toys'}]}])
        from catalog import handle
        self.assertEqual(handle('category search', {}, {'text': 'Toy'}, data)['items'][0]['name'], 'Toys')
        self.assertEqual(mock.call_args.args[1], reads.TREE)
        _, meta, mock = self.collect('category search', {'text': 'x', 'attribute_id': '3'})
        self.assertEqual(meta['status'], 'blocked')
        mock.assert_not_called()

    def test_schema_fields_and_domain_compatibility(self):
        row = {'category_id': '10', 'type_id': '20', 'language': 'EN'}
        data, meta, mock = self.collect('category attributes', row, [{'result': [
            {'id': 3, 'name': 'Color', 'is_required': True, 'dictionary_id': 8,
             'complex_id': 4, 'unit': 'mm', 'is_collection': True}]}])
        from catalog import handle
        result = handle('category attributes', {}, row, data)
        self.assertEqual(result['status'], 'ok')
        self.assertTrue(result['items'][0]['required'])
        self.assertEqual(result['items'][0]['complex_id'], 4)
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(mock.call_args.args[2]['description_category_id'], 10)

    def test_dictionary_bounded_pagination(self):
        row = {'category_id': '10', 'type_id': '20', 'attribute_id': '3', 'limit': '1', 'max_pages': '2'}
        responses = [{'result': [{'id': 3, 'dictionary_id': 8}]},
                     {'result': [{'id': 100, 'value': 'Red'}], 'has_next': True},
                     {'result': [{'id': 101, 'value': 'Blue'}], 'has_next': False}]
        data, meta, mock = self.collect('category values', row, responses)
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(mock.call_count, 3)
        self.assertEqual(mock.call_args.args[2]['last_value_id'], 100)
        from catalog import handle
        self.assertEqual(len(handle('category values', {}, row, data)['items']), 2)

    def test_dictionary_foreign_attribute_no_value_call(self):
        _, meta, mock = self.collect('category values',
            {'category_id': '10', 'type_id': '20', 'attribute_id': '3'}, [{'result': [{'id': 4}]}])
        self.assertEqual(meta['status'], 'partial')
        self.assertIn('attribute_not_in_category', meta['missing_reasons'])
        self.assertEqual(mock.call_count, 1)

    def test_dictionary_search_exact_schema(self):
        _, meta, mock = self.collect('category values',
            {'category_id': '10', 'type_id': '20', 'attribute_id': '3', 'text': 'Red', 'language': 'EN'},
            [{'result': [{'id': 3, 'dictionary_id': 8}]}, {'result': [{'id': 1, 'value': 'Red'}]}])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(mock.call_args.args[1], reads.SEARCH)
        self.assertNotIn('language', mock.call_args.args[2])
        self.assertEqual(mock.call_args.args[2]['value'], 'Red')

    def test_dictionary_pagination_failure_cases(self):
        row = {'category_id': '10', 'type_id': '20', 'attribute_id': '3', 'max_pages': '2'}
        for page, reason in [({'result': [], 'has_next': True}, 'dictionary_empty_page_with_has_next'),
                             ({'result': [], 'has_next': 'yes'}, 'dictionary_pagination_unproven')]:
            _, meta, _ = self.collect('category values', row, [{'result': [{'id': 3}]}, page])
            self.assertIn(reason, meta['missing_reasons'])
        _, meta, mock = self.collect('category values', row, [
            {'result': [{'id': 3}]}, {'result': [{'id': 1, 'value': 'a'}], 'has_next': True},
            {'result': [{'id': 1, 'value': 'a'}], 'has_next': True}])
        self.assertIn('dictionary_cursor_not_advancing', meta['missing_reasons'])
        self.assertEqual(mock.call_count, 3)

    def test_product_list_two_pages_and_domain(self):
        row = {'limit': '1', 'max_pages': '2', 'visibility': 'ALL'}
        data, meta, mock = self.collect('product list', row, [
            {'result': {'items': [{'product_id': 1, 'offer_id': '001'}], 'last_id': 'abc', 'total': 2}},
            {'result': {'items': [{'product_id': 2, 'offer_id': '002'}], 'last_id': 'def', 'total': 2}}])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(mock.call_args.args[2]['last_id'], 'abc')
        self.assertEqual(data['products'][0]['offer_id'], '001')
        self.assertNotIn('sku', data['products'][0])
        from catalog import handle
        self.assertEqual(len(handle('product list', {}, {'store': 'demo', **row}, data)['items']), 2)

    def test_product_list_truncated_and_empty(self):
        _, meta, _ = self.collect('product list', {}, [
            {'result': {'items': [{'product_id': 1}], 'last_id': 'a', 'total': 9}}])
        self.assertEqual(meta['status'], 'partial')
        self.assertIn('max_pages', meta['missing_reasons'])
        data, meta, _ = self.collect('product list', {}, [{'result': {'items': [], 'total': 0}}])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['products'], [])

    def test_product_list_failure_keeps_previous_page(self):
        data, meta, mock = self.collect('product list', {'max_pages': '2'}, [
            {'result': {'items': [{'product_id': 1}], 'last_id': 'a', 'total': 2}},
            AdapterError('secret=DO_NOT_ECHO')])
        self.assertEqual(len(data['products']), 1)
        self.assertEqual(meta['status'], 'partial')
        self.assertNotIn('DO_NOT_ECHO', json.dumps(meta))
        self.assertEqual(mock.call_count, 2)

    def test_transport_failure_no_retry_no_fallback(self):
        for command in ('category tree', 'product list'):
            data, meta, mock = self.collect(command, {}, [AdapterError('token=secret')])
            self.assertEqual(meta['status'], 'blocked')
            self.assertEqual(data, {})
            self.assertNotIn('secret', json.dumps(meta))
            self.assertEqual(mock.call_count, 1)

    def test_rating_resolves_then_correlates_unordered_response(self):
        data, meta, mock = self.collect('product rating', {'sku': '1', 'offer_id': '001'}, [
            {'items': [{'id': 20, 'sku': 1, 'offer_id': '001'}]},
            {'products': [{'sku': 2, 'rating': 10}, {'sku': 1, 'rating': 90}]}])
        self.assertEqual(meta['status'], 'ok')
        self.assertEqual(data['products'][0]['rating']['rating'], 90)
        self.assertEqual(mock.call_args.args[2], {'skus': ['1']})
        from catalog import handle
        self.assertEqual(handle('product rating', {}, {'store': 'demo', 'sku': '1'}, data)['rating']['rating'], 90)

    def test_identity_conflict_prevents_rating_call(self):
        _, meta, mock = self.collect('product rating', {'sku': '1', 'offer_id': 'target'}, [
            {'items': [{'id': 20, 'sku': 1, 'offer_id': 'other'}]}])
        self.assertEqual(meta['status'], 'blocked')
        self.assertEqual(mock.call_count, 1)

    def test_errors_redact_response(self):
        data, meta, mock = self.collect('product errors', {'sku': '1'}, [
            {'items': [{'id': 20, 'sku': 1, 'offer_id': 'a', 'errors': [
                {'code': 'BAD', 'message': 'private free text', 'buyer_email': 'secret'}],
                'api_key': 'secret'}]}])
        self.assertEqual(data['products'][0]['errors'], [{'code': 'BAD'}])
        self.assertNotIn('secret', json.dumps((data, meta)))
        self.assertEqual(meta['status'], 'partial')

    def test_sellability_does_not_infer_from_visibility(self):
        data, meta, mock = self.collect('product sellability', {'sku': '1'}, [
            {'items': [{'id': 20, 'sku': 1, 'is_fbo_visible': True}]}])
        self.assertEqual(meta['status'], 'partial')
        self.assertNotIn('sellability', data['products'][0])
        self.assertTrue(meta['diagnostic_evidence']['is_fbo_visible'])
        from catalog import handle
        out = handle('product sellability', {}, {'store': 'demo', 'sku': '1'}, data)
        self.assertEqual(out['status'], 'partial')
        self.assertIsNone(out['sellability'])

    def test_import_mixed_receipts_are_not_readback(self):
        data, meta, mock = self.collect('listing status', {'task_id': '123'}, [{'result': {'items': [
            {'offer_id': 'a', 'product_id': 1, 'status': 'imported', 'errors': []},
            {'offer_id': 'b', 'status': 'failed', 'errors': [{'code': 'BAD', 'message': 'secret'}]}]}}])
        self.assertEqual(meta['status'], 'partial')
        self.assertEqual(len(meta['receipt_items']), 2)
        self.assertNotIn('secret', json.dumps((data, meta)))
        from catalog import handle
        result = handle('listing status', {}, {'store': 'demo', 'offer_id': 'a', 'task_id': '123'}, data)
        self.assertEqual(result['status'], 'pending')
        self.assertIsNone(result['actual'])
        self.assertEqual(mock.call_count, 1)

    def test_invalid_response_no_fake_success(self):
        for response in ({}, {'result': None}, {'result': ['invalid']}):
            _, meta, _ = self.collect('category tree', {}, [response])
            self.assertEqual(meta['status'], 'blocked')

    def test_repeated_product_cursor_is_bounded(self):
        data, meta, mock = self.collect('product list', {'max_pages': '3'}, [
            {'result': {'items': [{'product_id': 1}], 'last_id': 'same', 'total': 10}},
            {'result': {'items': [{'product_id': 2}], 'last_id': 'same', 'total': 10}}])
        self.assertEqual(mock.call_count, 2)
        self.assertEqual(len(data['products']), 2)
        self.assertIn('product_list_cursor_missing_or_repeated', meta['missing_reasons'])

    def test_rating_missing_is_not_zero(self):
        data, meta, mock = self.collect('product rating', {'sku': '1'}, [
            {'items': [{'id': 20, 'sku': 1}]}, {'products': []}])
        self.assertEqual(meta['status'], 'blocked')
        self.assertEqual(data, {})
        self.assertEqual(mock.call_count, 2)

    def test_errors_absent_not_empty(self):
        data, meta, _ = self.collect('product errors', {'sku': '1'}, [
            {'items': [{'id': 20, 'sku': 1}]}])
        self.assertEqual(meta['status'], 'partial')
        self.assertNotIn('errors', data['products'][0])
        from catalog import handle
        out = handle('product errors', {}, {'store': 'demo', 'sku': '1'}, data)
        self.assertEqual(out['status'], 'partial')
        self.assertIsNone(out['errors'])

    def test_import_plan_cannot_claim_verification(self):
        _, meta, mock = self.collect('listing status', {'task_id': '1', 'plan': 'not-read.json'})
        self.assertEqual(meta['status'], 'blocked')
        mock.assert_not_called()


class ProductResumeTests(unittest.TestCase):
    """Synthetic resume regressions; no remote transport is used."""

    collect = CatalogReadsTests.collect

    def test_opaque_resume_preserved_and_partial(self):
        token = '000A+/=opaque:9'
        data, meta, mock = self.collect('product list', {'cursor': token}, [
            {'result': {'items': [{'product_id': 8}], 'last_id': 'next', 'total': 20}}])
        self.assertEqual(mock.call_args.args[2]['last_id'], token)
        self.assertEqual(meta['status'], 'partial')
        self.assertIn('earlier_pages_not_requested', meta['missing_reasons'])
        self.assertEqual(meta['next_cursor'], 'next')
        self.assertFalse(data['products_complete'])

    def test_resume_initial_cursor_loop(self):
        _, meta, mock = self.collect('product list', {'cursor': 'seed', 'max_pages': '4'}, [
            {'result': {'items': [{'product_id': 8}], 'last_id': 'seed', 'total': 20}}])
        self.assertEqual(mock.call_count, 1)
        self.assertIn('product_list_cursor_missing_or_repeated', meta['missing_reasons'])
        self.assertNotIn('next_cursor', meta)

    def test_resume_cycle_back_to_initial_cursor(self):
        _, meta, mock = self.collect('product list', {'cursor': 'seed', 'max_pages': '4'}, [
            {'result': {'items': [{'product_id': 8}], 'last_id': 'next', 'total': 20}},
            {'result': {'items': [{'product_id': 9}], 'last_id': 'seed', 'total': 20}}])
        self.assertEqual(mock.call_count, 2)
        self.assertIn('product_list_cursor_missing_or_repeated', meta['missing_reasons'])
        self.assertNotIn('next_cursor', meta)

    def test_resume_terminal_empty_token_or_empty_page(self):
        for items in ([], [{'product_id': 8}]):
            with self.subTest(items=items):
                data, meta, _ = self.collect('product list', {'cursor': 'seed'}, [
                    {'result': {'items': items, 'last_id': '', 'total': 20}}])
                self.assertEqual(meta['status'], 'partial')
                self.assertEqual(meta['missing_reasons'], ['earlier_pages_not_requested'])
                self.assertNotIn('next_cursor', meta)
                self.assertFalse(data['products_complete'])

    def test_resume_global_total_is_not_remaining_count(self):
        _, meta, mock = self.collect('product list', {'cursor': 'seed', 'max_pages': '3'}, [
            {'result': {'items': [{'product_id': 8}], 'last_id': 'next', 'total': 20}},
            {'result': {'items': [], 'last_id': 'stale', 'total': 20}}])
        self.assertEqual(mock.call_count, 2)
        self.assertEqual(meta['missing_reasons'], ['earlier_pages_not_requested'])
        self.assertNotIn('next_cursor', meta)
        self.assertEqual(meta['total_basis'], 'seller_response')

    def test_bad_resume_types_zero_calls(self):
        for cursor in (True, 12, ['a'], ' padded', 'bad\nvalue'):
            with self.subTest(cursor=cursor), patch.object(reads, 'seller_read') as mock:
                with self.assertRaises(ValueError):
                    reads.collect('product list', {'live': 'seller', 'store': 'demo', 'cursor': cursor}, {})
                mock.assert_not_called()

    def test_core_removes_remote_cursor_from_both_handler_inputs(self):
        import io
        from catalog import handle
        from core.cli import main

        def checked(command, options, row, data):
            self.assertNotIn('cursor', options)
            self.assertNotIn('cursor', row)
            return handle(command, options, row, data)

        registry = {'product list': {'mode': 'R', 'id': 'B01', 'help': '商品列表',
                                     'options': [], 'handle': checked}}
        stdout = io.StringIO()
        with patch.object(reads, 'seller_read', return_value={
                'result': {'items': [{'product_id': 8}], 'last_id': '', 'total': 20}}) as mock:
            code = main(['product', 'list', '--live', 'seller', '--store', 'demo',
                         '--cursor', 'opaque+/='], registry=registry, stdout=stdout, stderr=io.StringIO())
        self.assertEqual(code, 4)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(len(result['items'][0]['items']), 1)
        self.assertEqual(mock.call_args.args[2]['last_id'], 'opaque+/=')
        self.assertNotIn('next_cursor', result['items'][0]['read_meta'])


if __name__ == '__main__':
    unittest.main()
