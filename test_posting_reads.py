"""Synthetic, offline probes of both read routes via the real CLI."""
import io
import json
import os
import unittest
from unittest.mock import patch

import cli
import contracts
import gateway
import machine

FIN = gateway.POSTING_ACCRUALS
INDEX = gateway.FBS_INDEX
NUMBERS = {'posting_numbers': ['TEST-1']}
SCOPE = dict(NUMBERS, date_from='2025-01-01T00:00:00Z', date_to='2025-01-31T23:59:59Z')
QUERY = {'filter': SCOPE, 'limit': 10}
EVENT = dict(posting_number='TEST-1', posting_error_type='SELLER_DELAY', error_at=SCOPE['date_from'],
             charge_price=2.75, charge_price_currency_code='RUB')
PAGE = dict(errors=[EVENT], cursor='opaque', has_next=False)
ENTRY = dict(accrual_date='2025-01-01', accrued={'amount': '-2.75', 'currency': 'RUB'}, type_id=77)
GROUP = dict(posting_number='TEST-1', accruals=[ENTRY])


class PostingReadTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(OZON_CLI_STORE='demo', OZON_CLIENT_ID='demo', OZON_API_KEY='synthetic')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.methods = contracts._baseline()

    def invoke(self, op, params, response, *, success=True, accepted=True, called=True):
        sent = []

        def tool(name, args):
            self.assertEqual(args['operation_id'], op)
            if name == 'ozon_describe_method':
                return self.methods[op]
            self.assertEqual(name, 'ozon_call_method')
            sent.append(args['params'])
            return dict(ok=accepted, response=response)

        out = io.StringIO()
        with patch.object(gateway.Gateway, '_tool', side_effect=tool):
            code = cli.main(['--machine', 'api', 'call', op, '--store', 'demo', '--body', '-'],
                            stdin=io.StringIO(json.dumps(params)), stdout=out, stderr=io.StringIO(),
                            environ=self.env)
        envelope = json.loads(out.getvalue())
        self.assertEqual(sent, [params] if called else [])
        self.assertEqual(code == 0, success, envelope)
        self.assertEqual(envelope['complete'], success)
        self.assertEqual(envelope['ok'], success)
        self.assertEqual(bool(envelope['errors']), not success)
        if not success:
            self.assertEqual(code, 1 if called else 2)
            if called:
                self.assertNotEqual(envelope['errors'][0]['code'], 'usage_error')
        return envelope['data']

    def test_finance_signed_string_no_sku_and_empty_collection(self):
        for rows in ([ENTRY, ENTRY], []):
            response = dict(posting_accruals=[dict(GROUP, accruals=rows)])
            self.assertEqual(self.invoke(FIN, NUMBERS, response), response)

    def test_bad_finance_coverage_or_money(self):
        for groups in ([], [GROUP, GROUP], [dict(GROUP, posting_number='OTHER')],
                       [dict(GROUP, accruals=None)], [dict(GROUP, accruals=[{}])],
                       [dict(GROUP, accruals=[dict(ENTRY, accrued=dict(amount='NaN', currency='RUB'))])]):
            self.invoke(FIN, NUMBERS, dict(posting_accruals=groups), success=False)

    def test_nested_failures_never_become_empty_success(self):
        for group in (dict(GROUP, accruals=[], partial=True, errors=['truncated']),
                      dict(GROUP, complete=False), dict(GROUP, accruals=[dict(ENTRY, ok=False)]),
                      dict(GROUP, accruals=[dict(ENTRY, accrual_date='2025-02-30')])):
            self.invoke(FIN, NUMBERS, dict(posting_accruals=[group]), success=False)
        for event in (dict(EVENT, partial=True), dict(EVENT, posting_error_type='INVALID')):
            self.invoke(INDEX, QUERY, dict(PAGE, errors=[event]), success=False)

    def test_scope_rejected_before_transport(self):
        for numbers in ([], [''], ['A B'], [True], ['X', 'X'], 'TEST-1', list(map(str, range(201)))):
            self.invoke(FIN, dict(posting_numbers=numbers), {}, success=False, called=False)
        for scope in ({}, dict(SCOPE, posting_numbers=[]), dict(SCOPE, extra=True),
                      dict(SCOPE, date_from='2025-02-01T00:00:00Z'), dict(SCOPE, date_to='2025-02-01')):
            self.invoke(INDEX, dict(QUERY, filter=scope), {}, success=False, called=False)
        for params in (dict(QUERY, limit=True), dict(QUERY, limit=1001), dict(QUERY, cursor=123)):
            self.invoke(INDEX, params, {}, success=False, called=False)

    def test_business_errors_only_for_index(self):
        self.assertEqual(self.invoke(INDEX, QUERY, PAGE), PAGE)
        zero = dict(EVENT, charge_price=0, charge_price_currency_code='')
        page = dict(PAGE, errors=[zero])
        self.assertEqual(self.invoke(INDEX, QUERY, page), page)
        self.assertFalse(machine._request_complete(['api', 'call', FIN], PAGE))
        self.assertFalse(machine._request_complete(['api', 'call', INDEX, '--all'], PAGE))
        self.invoke(INDEX, QUERY, PAGE, success=False, accepted=False)
        for bad in (dict(PAGE, partial=True), dict(PAGE, errors=[{'code': 500}]),
                    dict(PAGE, errors=[dict(EVENT, posting_number='OTHER')]),
                    dict(PAGE, errors=[dict(EVENT, charge_price_currency_code='')]),
                    dict(PAGE, has_next='false'), dict(PAGE, has_next=True, cursor='')):
            self.invoke(INDEX, QUERY, bad, success=False)

    def test_index_continuation_retains_page_and_can_resume(self):
        first = dict(PAGE, has_next=True)
        self.assertEqual(self.invoke(INDEX, QUERY, first, success=False), first)
        resume = dict(QUERY, cursor=first['cursor'])
        self.invoke(INDEX, resume, first, success=False)
        last = dict(PAGE, errors=[])
        self.assertEqual(self.invoke(INDEX, resume, last), last)
