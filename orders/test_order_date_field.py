"""Synthetic regression coverage; no network or production verification."""
import copy
import unittest

from orders import handle
from orders.implementation import window
from orders.test_orders import fixture, ASOF


class OrderInProcessWindowTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        template = self.data['orders']['records'][0]
        template.pop('created_at')
        self.data['orders']['records'] = [
            dict(copy.deepcopy(template), posting=posting, in_process_at=timestamp)
            for posting, timestamp in (
                ('before', '2026-11-30T20:59:59Z'),
                ('start', '2026-11-30T21:00:00Z'),
                ('inside', '2026-12-01T23:59:59+03:00'),
                ('end', '2026-12-01T21:00:00Z'),
            )
        ]
        self.options = {'store': 'demo', 'scheme': 'fbs',
                        'date_field': 'in_process_at',
                        'from': '2026-12-01', 'to': '2026-12-01',
                        'tz': 'Europe/Moscow'}

    def call(self, verb, options=None):
        return handle('order ' + verb, {},
                      self.options if options is None else options, self.data)

    def test_list_export_explicit_half_open_window_without_created_at(self):
        before = copy.deepcopy(self.data)
        for verb in ('list', 'export'):
            with self.subTest(verb=verb):
                out = self.call(verb)
                self.assertEqual(out['status'], 'ok')
                self.assertEqual([r['posting'] for r in out['records']], ['start', 'inside'])
                self.assertEqual(out['window']['date_field'], 'in_process_at')
                self.assertEqual(out['window']['start_inclusive'], '2026-12-01T00:00:00+03:00')
                self.assertEqual(out['window']['end_exclusive'], '2026-12-02T00:00:00+03:00')
                self.assertTrue(all('created_at' not in r for r in out['records']))
        self.assertEqual(self.data, before)

    def test_default_remains_created_at_without_fallback(self):
        options = dict(self.options)
        options.pop('date_field')
        for verb in ('list', 'export'):
            out = self.call(verb, options)
            self.assertEqual(out['window']['date_field'], 'created_at')
            self.assertEqual(out['records'], [])
            self.assertIn('date_field_missing', out['missing_reasons'])

    def test_missing_in_process_does_not_use_created_at(self):
        record = self.data['orders']['records'][1]
        record.pop('in_process_at')
        record['created_at'] = '2026-12-01T12:00:00Z'
        for verb in ('list', 'export'):
            out = self.call(verb)
            self.assertEqual(out['status'], 'partial')
            self.assertEqual([r['posting'] for r in out['records']], ['inside'])
            self.assertIn('date_field_missing', out['missing_reasons'])

    def test_extension_is_limited_to_list_and_export(self):
        for verb in ('show', 'unfulfilled'):
            with self.subTest(verb=verb), self.assertRaises(ValueError):
                self.call(verb, dict(self.options, posting='start'))
        with self.assertRaises(ValueError):
            window([], self.options)
        for verb in ('list', 'export'):
            with self.assertRaises(ValueError):
                self.call(verb, dict(self.options, date_field='unknown_at'))

    def test_after_sales_still_requires_created_at(self):
        data = fixture()
        posting = data['orders']['records'][0]
        posting['in_process_at'] = posting.pop('created_at')
        out = handle('return rates', {}, {'store': 'demo', 'cohort': 'C1',
                     'as_of': ASOF, 'settle_days': '14'}, data)
        self.assertEqual(out['status'], 'partial')
        self.assertIn('cohort_date_unknown_or_future', out['missing_reasons'])
        self.assertEqual(out['groups'], [])


if __name__ == '__main__':
    unittest.main()
