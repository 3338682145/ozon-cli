"""Synthetic local replay regressions; no real accounts or transport."""
import copy
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orders import COMMANDS, handle
from orders.posting_archive import MAX_BYTES


def sample():
    return {
        'store': 'demo', 'sku': 123,
        'window': {'start': '2026-12-01T00:00:00Z', 'end': '2026-12-08T00:00:00Z'},
        'postings': [
            {'_schema': 'fbs', 'posting_number': 'P1', 'status': 'awaiting_packaging',
             'in_process_at': '2026-12-02T12:00:00Z', 'shipment_date': '2026-12-03T12:00:00Z',
             'products': [{'sku': 123, 'offer_id': '001', 'quantity': 2},
                          {'sku': '456', 'offer_id': '002', 'quantity': 1}],
             'customer': {'name': 'PRIVATE_SENTINEL'}, 'imei': 'PRIVATE_SENTINEL',
             'analytics_data': {'address': 'PRIVATE_SENTINEL'}},
            {'_schema': 'fbo', 'posting_number': 'P2', 'created_at': '2026-12-05T00:00:00Z',
             'products': [{'sku': '123', 'offer_id': '001', 'quantity': 1,
                           'imei': 'PRIVATE_SENTINEL'}]}],
        'accruals': [{'posting_number': 'P1', 'customer': 'PRIVATE_SENTINEL', 'accruals': [
            {'type_id': 7, 'sku': 123, 'accrued': {'amount': '-12.3400', 'currency': 'RUB',
                                                'private': 'PRIVATE_SENTINEL'},
             'accrual_date': '2026-12-04', 'quantity': -1, 'private': 'PRIVATE_SENTINEL'},
            {'type_id': '8', 'sku': '456', 'accrued': {'amount': '+1.00', 'currency': 'RUB'},
             'accrual_date': '2026-12-04T10:00:00Z', 'quantity': '1'}]}],
        'private': 'PRIVATE_SENTINEL'}


class PostingArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Canonical temp root avoids platform /var or /tmp symlink aliases.
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / 'raw.json'
        self.raw = sample()
        self.save()
        self.o = {'store': 'demo', 'archive_kind': 'posting-detail', 'snapshot': str(self.path)}

    def save(self):
        self.path.write_text(json.dumps(self.raw), encoding='utf-8')

    def call(self, command='order list', **kw):
        return handle(command, {**self.o, **kw}, {}, {})

    def test_registration_and_positive_projection(self):
        for command in ('order list', 'order export'):
            self.assertIn('archive-kind', COMMANDS[command]['options'])
            self.assertIn('snapshot', COMMANDS[command]['options'])
        out = self.call()
        self.assertEqual(out['status'], 'partial')
        self.assertEqual(len(out['records']), 2)
        self.assertEqual(out['records'][0]['items'][0]['sku'], '123')
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(out))
        self.assertNotIn('imei', json.dumps(out))
        self.assertEqual(out['source']['sha256'], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(out['source']['original_window'], self.raw['window'])
        self.assertIsNone(out['source']['observed_at'])
        self.assertFalse(out['source']['complete'])
        self.assertIn('pages_incomplete', out['missing_reasons'])
        self.assertEqual(out['writes_performed'], 0)

    def test_accounting_preserves_sign_date_type_quantity_without_sums(self):
        out = self.call()
        events = out['records'][0]['accruals']
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]['accrued'], {'amount': '-12.3400', 'currency': 'RUB'})
        self.assertEqual(events[0]['type_id'], 7)
        self.assertEqual(events[0]['quantity'], -1)
        self.assertEqual(events[0]['accrual_date'], '2026-12-04')
        self.assertEqual(events[1]['type_id'], '8')
        self.assertEqual(events[1]['accrued']['amount'], '+1.00')
        self.assertEqual(events[1]['sku'], '456')
        for event in events:
            line = next(i for i in out['records'][0]['items'] if i['sku'] == event['sku'])
            self.assertEqual(event['line_id'], line['line_id'])
        self.assertNotIn('net_profit', json.dumps(out))
        self.assertNotIn('total_amount', json.dumps(out))

    def test_string_accounting_type_is_not_coerced(self):
        self.raw['accruals'][0]['accruals'][0]['type_id'] = 'OperationAgentDeliveredToCustomer'
        self.save()
        self.assertEqual(self.call()['records'][0]['accruals'][0]['type_id'],
                         'OperationAgentDeliveredToCustomer')

    def test_empty_archive_still_cannot_prove_history(self):
        self.raw['postings'] = []
        self.raw['accruals'] = []
        self.save()
        out = self.call(as_of='2026-12-20T00:00:00Z')
        self.assertEqual(out['status'], 'partial')
        self.assertEqual(out['records'], [])
        self.assertIn('history_unavailable', out['missing_reasons'])

    def test_decimal_json_number_not_binary_float(self):
        text = json.dumps(self.raw).replace('"-12.3400"', '-12.3400')
        self.path.write_text(text, encoding='utf-8')
        self.assertEqual(self.call()['records'][0]['accruals'][0]['accrued']['amount'], '-12.3400')

    def test_reuses_line_filter_and_channel_filter(self):
        out = self.call(sku='123', scheme='fbs')
        self.assertEqual(len(out['records']), 1)
        self.assertEqual(len(out['records'][0]['items']), 2)  # full posting, not SKU sum
        self.assertEqual(len(out['records'][0]['matched_line_ids']), 1)
        out = self.call(sku='123', offer_id='002')
        self.assertIn('identifiers_point_to_different_lines', out['missing_reasons'])
        self.assertEqual(out['records'], [])

    def test_export_local_pagination_and_date_field(self):
        out = self.call('order export', limit='1', max_pages='1')
        self.assertEqual(out['pagination']['next_cursor'], '1')
        self.assertFalse(out['pagination']['source_complete'])
        out = self.call('order export', limit='1', cursor='1')
        self.assertEqual(out['records'][0]['posting'], 'P2')
        out = self.call('order export', date_field='in_process_at',
                        **{'from': '2026-12-02', 'to': '2026-12-02', 'tz': 'UTC'})
        self.assertEqual([r['posting'] for r in out['records']], ['P1'])
        self.assertIn('date_field_missing', out['missing_reasons'])

    def test_no_observation_cannot_be_as_of_even_with_forged_field(self):
        self.raw['observed_at'] = '2026-12-01T00:00:00Z'
        self.raw['postings'][0]['observed_at'] = '2026-12-01T00:00:00Z'
        self.save()
        out = self.call(as_of='2026-12-20T00:00:00Z')
        self.assertEqual(out['records'], [])
        self.assertIn('history_unavailable', out['missing_reasons'])
        self.assertIsNone(out['source']['observed_at'])

    def test_mixed_sources_and_execution_rejected_before_read(self):
        with patch('orders.posting_archive._read', side_effect=AssertionError('must not read')):
            for key in ('live', 'fixture', 'input', 'source', 'apply', 'simulate', 'confirm_stdin', 'plan'):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    self.call(**{key: ''})
            with self.assertRaises(ValueError):
                handle('order list', self.o, {}, {'orders': {}})

    def test_store_ownership_and_overrides(self):
        with self.assertRaises(ValueError):
            self.call(store='other')
        with self.assertRaises(ValueError):
            handle('order list', self.o, {'store': 'other'}, {})
        with self.assertRaises(ValueError):
            self.call(store=['demo', 'other'])
        self.raw['postings'][0]['products'][0]['store'] = 'other'
        self.save()
        with self.assertRaises(ValueError):
            self.call()

    def test_wrong_kind_missing_pair_and_unsupported_verbs(self):
        for opts in ({'store': 'demo', 'snapshot': str(self.path)},
                     {'store': 'demo', 'archive_kind': 'posting-detail'},
                     {**self.o, 'archive_kind': 'other'},
                     {**self.o, 'archive_kind': ['posting-detail']}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                handle('order list', opts, {}, {})
        for command in ('order show', 'order unfulfilled'):
            with self.assertRaises(ValueError):
                self.call(command)

    def test_bad_files_size_and_symlinks(self):
        alias = self.root / 'alias.json'
        alias.symlink_to(self.path)
        with self.assertRaises(ValueError):
            self.call(snapshot=str(alias))
        alias.unlink()
        folder = self.root / 'alias-dir'
        folder.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.call(snapshot=str(folder / 'raw.json'))
        with self.assertRaises(ValueError):
            self.call(snapshot=str(self.root))
        with self.assertRaises(ValueError):
            self.call(snapshot='https://example.invalid/raw.json')
        with self.path.open('wb') as stream:
            stream.truncate(MAX_BYTES + 1)
        with self.assertRaises(ValueError):
            self.call()
        for text in ('[]', '{"store":"demo","store":"other"}', '{"sku":NaN}', '{bad', '\ufeffnot json'):
            self.path.write_text(text, encoding='utf-8')
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.call()

    def test_missing_evidence_and_schema_window_errors(self):
        self.raw.pop('accruals')
        self.save()
        self.assertIn('accrual_evidence_missing', self.call()['missing_reasons'])
        for field, value in (('postings', {}), ('sku', True), ('window', {'start': '2026-12-08T00:00:00Z',
                                                                          'end': '2026-12-01T00:00:00Z'})):
            self.raw = sample()
            self.raw[field] = value
            self.save()
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.call()
        self.raw = sample()
        self.raw['postings'][0]['_schema'] = 'FBS'
        self.save()
        with self.assertRaises(ValueError):
            self.call()

    def test_ambiguous_posting_and_sku_do_not_multiply_events(self):
        self.raw['postings'].append(copy.deepcopy(self.raw['postings'][0]))
        self.save()
        out = self.call()
        self.assertIn('accrual_posting_ambiguous_or_missing', out['missing_reasons'])
        self.assertTrue(all('accruals' not in r for r in out['records']))
        self.raw = sample()
        self.raw['postings'][0]['products'].append(copy.deepcopy(self.raw['postings'][0]['products'][0]))
        self.save()
        out = self.call()
        self.assertIn('accrual_product_line_ambiguous_or_missing', out['missing_reasons'])
        self.assertEqual([x['sku'] for x in out['records'][0]['accruals']], ['456'])

    def test_invalid_accrual_fields_never_leak_nested_data(self):
        event = self.raw['accruals'][0]['accruals'][0]
        for key in ('type_id', 'accrual_date', 'quantity', 'accrued'):
            event[key] = {'private': 'PRIVATE_SENTINEL'}
        self.save()
        out = self.call()
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(out))
        self.assertIn('accrual_amount_or_currency_unknown', out['missing_reasons'])

    def test_cli_offline_json_csv_and_source_exclusion(self):
        from core.cli import main
        spec = {**COMMANDS['order export'], 'handle': handle, 'module': 'orders'}
        registry = {'order export': spec}
        argv = ['order', 'export', '--store', 'demo', '--archive-kind', 'posting-detail',
                '--snapshot', str(self.path)]
        for fmt in ('json', 'jsonl', 'csv'):
            stdout, stderr = io.StringIO(), io.StringIO()
            code = main(argv + ['--format', fmt], stdout=stdout, stderr=stderr, registry=registry)
            self.assertEqual(code, 4, stderr.getvalue() + stdout.getvalue())
            self.assertIn('sha256', stdout.getvalue())
            self.assertNotIn('PRIVATE_SENTINEL', stdout.getvalue())
        fixture = self.root / 'empty.json'
        fixture.write_text('{}', encoding='utf-8')
        stdout = io.StringIO()
        self.assertEqual(main(argv + ['--fixture', str(fixture)], stdout=stdout,
                              stderr=io.StringIO(), registry=registry), 2)


if __name__ == '__main__':
    unittest.main()
