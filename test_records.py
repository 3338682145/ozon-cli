"""Offline protocol/allowlist checks; no transport execution."""
import io
import json
import unittest
from unittest.mock import patch

import records


class FakeGateway:
    replies = []
    calls = []

    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def call(self, op, params):
        self.calls.append((op, params.copy()))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class RecordsTests(unittest.TestCase):
    def setUp(self):
        FakeGateway.calls = []
        FakeGateway.replies = []
        self.gateway = patch.object(records, 'Gateway', FakeGateway)
        self.gateway.start()
        self.addCleanup(self.gateway.stop)

    def invoke(self, command='return list', args=(), replies=(), env=None):
        FakeGateway.replies = list(replies)
        stdout, stderr = io.StringIO(), io.StringIO()
        code = records.run(command, ['--live', 'seller', '--store', 'demo', *args], io.StringIO(), stdout, stderr,
                           {'OZON_CLI_STORE': 'demo'} if env is None else env)
        return code, json.loads(stdout.getvalue()) if stdout.getvalue() else None, stderr.getvalue()

    def accrual(self, ident='a', amount='12.30', day='2025-01-01'):
        return {'accrual_id': ident, 'date': day, 'accrued_category': 'sale',
                'total_amount': {'amount': amount, 'currency': 'RUB'},
                'customer': {'name': 'DO_NOT_EXPORT'}, 'transaction_id': 'DO_NOT_EXPORT'}

    def ret(self, ident=1):
        return {'id': ident, 'posting_number': 'p', 'schema': 'Fbs',
                'customer': 'DO_NOT_EXPORT', 'product': {'sku': 7, 'offer_id': 'a', 'quantity': 1}}

    def test_empty_is_explicit_success(self):
        code, result, _ = self.invoke(replies=[{'returns': [], 'has_next': False}])
        self.assertEqual(code, 0)
        self.assertEqual(result['meta']['status'], 'empty')
        self.assertTrue(result['complete'])
        self.assertEqual(FakeGateway.calls, [('returnsList', {'limit': 100, 'last_id': 0})])

    def test_explicit_store_binding_and_live_required(self):
        self.assertEqual(self.invoke(env={'OZON_CLI_STORE': 'other'})[0], 2)
        out = io.StringIO()
        self.assertEqual(records.run('return list', ['--store', 'demo'], io.StringIO(), out, io.StringIO(), {'OZON_CLI_STORE': 'demo'}), 2)
        self.assertFalse(FakeGateway.calls)

    def test_duplicate_unknown_and_write_flags_rejected(self):
        for args in (['--limit', '1', '--limit', '2'], ['--apply'], ['--body', 'x'], ['--include', 'customer']):
            self.assertEqual(self.invoke(args=args)[0], 2)
        self.assertFalse(FakeGateway.calls)

    def test_return_pagination_and_filter_before_optional_get(self):
        row1, row2 = self.ret(1), self.ret(2)
        row2['product']['offer_id'] = 'b'
        code, result, _ = self.invoke(args=['--max-pages', '2', '--offer-id', 'a', '--include', 'posting-lines'], replies=[
            {'returns': [row1], 'has_next': True}, {'returns': [row2], 'has_next': False},
            {'result': {'posting_number': 'p', 'products': [{'sku': 7, 'offer_id': 'a', 'quantity': 2}]}}])
        self.assertEqual(code, 0)
        self.assertEqual(len(result['items']), 1)
        self.assertTrue(result['items'][0]['line_identity_derived'])
        self.assertEqual(FakeGateway.calls[1][1]['last_id'], 1)
        self.assertEqual(FakeGateway.calls[2][0], 'PostingAPI_GetFbsPostingV3')
        self.assertNotIn('DO_NOT_EXPORT', json.dumps(result))

    def test_ambiguous_line_not_invented(self):
        code, result, _ = self.invoke(args=['--include', 'posting-lines'], replies=[
            {'returns': [self.ret()], 'has_next': False},
            {'posting_number': 'p', 'products': [{'sku': 7}, {'sku': 7}]}])
        self.assertEqual(code, 1)
        self.assertNotIn('line_id', result['items'][0])

    def test_reconcile_does_not_claim_refund(self):
        code, result, _ = self.invoke(command='return reconcile', replies=[{'returns': [], 'has_next': False}])
        self.assertEqual(code, 1)
        self.assertFalse(result['meta']['reconciliation_proven'])

    def test_unverified_return_filters_zero_calls(self):
        for args in (['--days', '7'], ['--reason', 'x'], ['--status', 'x']):
            self.assertEqual(self.invoke(args=args)[0], 1)
        self.assertFalse(FakeGateway.calls)

    def test_return_page_cap_is_not_complete(self):
        code, result, _ = self.invoke(replies=[{'returns': [self.ret()], 'has_next': True}])
        self.assertEqual(code, 1)
        self.assertEqual(result['meta']['next_params']['last_id'], 1)

    def test_return_repeated_cursor_detected(self):
        code, result, _ = self.invoke(args=['--max-pages', '2'], replies=[
            {'returns': [self.ret()], 'has_next': True}, {'returns': [self.ret()], 'has_next': True}])
        self.assertEqual(code, 1)
        self.assertIn('pagination_no_progress', result['errors'])

    def test_contract_return_overlap_at_terminal_page_is_incomplete(self):
        # Installed returnsList product fields: sku, offer_id, quantity;
        # neither line_id nor product_id is part of this source contract.
        for include in ([], ['--include', 'posting-lines']):
            with self.subTest(include=include):
                FakeGateway.calls = []
                replies = [
                    {'returns': [self.ret()], 'has_next': True},
                    {'returns': [self.ret()], 'has_next': False},
                ]
                if include:
                    replies.append({'posting_number': 'p', 'products': [
                        {'sku': 7, 'offer_id': 'a', 'quantity': 2}]})
                code, result, _ = self.invoke(
                    args=['--max-pages', '2', *include], replies=replies)
                self.assertEqual(code, 1)
                self.assertFalse(result['complete'])
                self.assertTrue(result['meta']['reached_end'])
                self.assertEqual(len(result['items']), 1)
                self.assertIn('duplicate_or_conflicting_identity', result['errors'])
                if include:
                    self.assertTrue(result['items'][0]['line_identity_derived'])
                    self.assertEqual(result['meta']['posting_line_queries'], 1)

    def test_contract_return_missing_identity_not_complete(self):
        for field in ('sku', 'offer_id'):
            with self.subTest(field=field):
                row = self.ret()
                del row['product'][field]
                code, result, _ = self.invoke(replies=[
                    {'returns': [row], 'has_next': False}])
                self.assertEqual(code, 1)
                self.assertEqual(len(result['items']), 1)
                self.assertIn('return_product_identity_missing', result['errors'])

    def test_contract_return_product_id_filter_cannot_claim_empty_success(self):
        code, result, _ = self.invoke(args=['--product-id', '7'], replies=[
            {'returns': [self.ret()], 'has_next': False}])
        self.assertEqual(code, 1)
        self.assertFalse(result['complete'])
        self.assertEqual(result['meta']['status'], 'incomplete')
        self.assertIn('return_product_id_filter_not_verified', result['errors'])
        self.assertFalse(FakeGateway.calls)

    def test_contract_accrual_sku_without_quantity_keeps_money_and_evidence(self):
        for command in ('finance accruals', 'finance transactions'):
            with self.subTest(command=command):
                row = self.accrual()
                row['posting'] = {'posting_number': 'p', 'products': [
                    {'sku': 7, 'commission': '1.20', 'delivery': '2.00',
                     'secret': 'DO_NOT_EXPORT'}]}
                code, result, _ = self.invoke(command=command,
                    args=['--from', '2025-01-01', '--to', '2025-01-01'],
                    replies=[{'accruals': [row], 'last_id': ''}])
                self.assertEqual(code, 1)
                self.assertTrue(result['meta']['reached_end'])
                self.assertFalse(result['complete'])
                item = result['items'][0]
                self.assertEqual(item['products'], [{'sku': '7'}])
                self.assertEqual(item['posting'], 'p')
                self.assertEqual((item['amount'], item['currency']), ('12.30', 'RUB'))
                self.assertIn('accrual_product_quantity_unknown', result['errors'])
                self.assertFalse(result['meta']['sku_allocation_performed'])
                self.assertNotIn('DO_NOT_EXPORT', json.dumps(result))

    def test_accrual_invalid_quantity_never_invented_or_sku_discarded(self):
        for quantity in (None, True, -1, '2'):
            with self.subTest(quantity=quantity):
                row = self.accrual()
                row['posting'] = {'products': [{'sku': 7, 'quantity': quantity}]}
                code, result, _ = self.invoke(command='finance accruals',
                    args=['--from', '2025-01-01', '--to', '2025-01-01'],
                    replies=[{'accruals': [row], 'last_id': ''}])
                self.assertEqual(code, 1)
                self.assertEqual(result['items'][0]['products'], [{'sku': '7'}])

    def test_daily_first_cursor_empty_and_dates_reset(self):
        code, result, _ = self.invoke(command='finance accruals', args=['--from', '2025-01-01', '--to', '2025-01-02', '--max-pages', '3'], replies=[
            {'accruals': [self.accrual()], 'last_id': 'next'},
            {'accruals': [], 'last_id': ''}, {'accruals': [], 'last_id': ''}])
        self.assertEqual(code, 0)
        self.assertEqual(FakeGateway.calls, [
            ('GetFinanceAccrualByDay', {'date': '2025-01-01', 'last_id': ''}),
            ('GetFinanceAccrualByDay', {'date': '2025-01-01', 'last_id': 'next'}),
            ('GetFinanceAccrualByDay', {'date': '2025-01-02', 'last_id': ''})])
        self.assertEqual(result['items'][0]['amount'], '12.30')
        self.assertNotIn('DO_NOT_EXPORT', json.dumps(result))

    def test_projection_not_native_or_settlement(self):
        code, result, _ = self.invoke(command='finance transactions', args=['--from', '2025-01-01', '--to', '2025-01-01'], replies=[{'accruals': [self.accrual()], 'last_id': ''}])
        self.assertEqual(code, 0)
        self.assertFalse(result['meta']['native_transaction_equivalence'])
        self.assertFalse(result['meta']['settlement_inferred'])
        self.assertNotIn('transaction_id', result['items'][0])
        self.assertEqual(result['items'][0]['source_basis'], 'seller_accrual_projection')

    def test_float_money_is_not_exact(self):
        code, result, _ = self.invoke(command='finance accruals', args=['--from', '2025-01-01', '--to', '2025-01-01'], replies=[{'accruals': [self.accrual(amount=12.3)], 'last_id': ''}])
        self.assertEqual(code, 1)
        self.assertIsNone(result['items'][0]['amount'])

    def test_accrual_limit_no_false_resume(self):
        code, result, _ = self.invoke(command='finance accruals', args=['--from', '2025-01-01', '--to', '2025-01-01', '--limit', '1'], replies=[{'accruals': [self.accrual('a'), self.accrual('b')], 'last_id': ''}])
        self.assertEqual(code, 1)
        self.assertFalse(result['meta']['resumable'])
        self.assertNotIn('next_params', result['meta'])

    def test_currency_filter_does_not_hide_partial_coverage(self):
        code, result, _ = self.invoke(command='finance transactions', args=['--from', '2025-01-01', '--to', '2025-01-02', '--currency', 'USD'], replies=[{'accruals': [self.accrual()], 'last_id': ''}])
        self.assertEqual(code, 1)
        self.assertEqual(result['items'], [])
        self.assertEqual(result['meta']['next_params']['date'], '2025-01-02')

    def test_no_sku_allocation_or_non_moscow_daily_calls(self):
        for args in (['--sku', '7'], ['--tz', 'UTC']):
            code, _, _ = self.invoke(command='finance accruals', args=args)
            self.assertEqual(code, 1)
        self.assertFalse(FakeGateway.calls)

    def test_optional_types_allowlist(self):
        code, result, _ = self.invoke(command='finance accruals', args=['--from', '2025-01-01', '--to', '2025-01-01', '--include', 'types'], replies=[{'accruals': [], 'last_id': ''}, {'accrual_types': [{'id': 1, 'name': 'sale', 'description': 'sale', 'secret': 'DO_NOT_EXPORT'}]}])
        self.assertEqual(code, 0)
        self.assertEqual(FakeGateway.calls[-1], ('GetFinanceAccrualTypes', {}))
        self.assertNotIn('DO_NOT_EXPORT', json.dumps(result))

    def test_exception_text_redacted(self):
        code, result, error = self.invoke(replies=[RuntimeError('DO_NOT_EXPORT')])
        self.assertEqual(code, 1)
        self.assertNotIn('DO_NOT_EXPORT', json.dumps(result) + error)

    def test_history_zero_live_calls(self):
        self.assertEqual(self.invoke(args=['--as-of', '2025-01-01T00:00:00Z'])[0], 1)
        self.assertFalse(FakeGateway.calls)

    def test_mixed_windows_rejected(self):
        code, _, _ = self.invoke(command='finance accruals', args=['--days', '1', '--complete-days', '1'])
        self.assertEqual(code, 2)
        self.assertFalse(FakeGateway.calls)


if __name__ == '__main__':
    unittest.main()
