"""Offline window validation; no gateway or live clock needed."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import windows


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2025, 3, 10, 12, 34, 56, 123456, timezone.utc)

    def window(self, opts):
        return windows.window(opts, now=self.now)

    def test_default_and_legacy_flag(self):
        result = self.window({})
        self.assertEqual(result, {
            'from': '2025-03-04', 'to': '2025-03-10',
            'timezone': 'Europe/Moscow', 'since': '2025-03-03T21:00:00Z',
            'until': '2025-03-10T12:34:56.123456Z',
            'inclusive_dates': True, 'unfinished': True, 'today_partial': True})

    def test_numeric_strings_and_unrelated_keys(self):
        opts = {'days': '1', 'limit': 10, 'status': 'anything', 'all': True}
        original = dict(opts)
        self.assertEqual(self.window(opts), self.window({'days': 1}))
        self.assertEqual(opts, original)
        self.assertEqual(self.window(opts)['from'], '2025-03-10')

    def test_complete_days(self):
        result = self.window({'complete_days': '2'})
        self.assertEqual(result['from'], '2025-03-08')
        self.assertEqual(result['to'], '2025-03-09')
        self.assertEqual(result['until'], '2025-03-09T20:59:59.999999Z')
        self.assertFalse(result['today_partial'])
        self.assertFalse(result['unfinished'])

    def test_explicit_historical_and_current(self):
        result = self.window({'from': '2025-03-01', 'to': '2025-03-02'})
        self.assertEqual(result['until'], '2025-03-02T20:59:59.999999Z')
        self.assertFalse(result['unfinished'])
        result = self.window({'from': '2025-03-10', 'to': '2025-03-10'})
        self.assertEqual(result['until'], self.now.isoformat().replace('+00:00', 'Z'))

    def test_local_date_in_selected_zone(self):
        now = datetime(2025, 3, 10, 1, tzinfo=timezone.utc)
        result = windows.window({'days': 1, 'tz': 'America/New_York'}, now)
        self.assertEqual(result['from'], '2025-03-09')
        self.assertEqual(result['since'], '2025-03-09T05:00:00Z')
        self.assertEqual(result['until'], '2025-03-10T01:00:00Z')

    def test_dst_complete_days(self):
        for stamp, day, start, end, hours in (
            ('2025-03-10T12:00:00+00:00', '2025-03-09',
             '2025-03-09T05:00:00Z', '2025-03-10T03:59:59.999999Z', 23),
            ('2025-11-03T12:00:00+00:00', '2025-11-02',
             '2025-11-02T04:00:00Z', '2025-11-03T04:59:59.999999Z', 25),
        ):
            with self.subTest(day=day):
                result = windows.window({'complete_days': 1, 'tz': 'America/New_York'},
                                        datetime.fromisoformat(stamp))
                self.assertEqual(result['from'], day)
                self.assertEqual(result['since'], start)
                self.assertEqual(result['until'], end)
                duration = (datetime.fromisoformat(end.replace('Z', '+00:00')) -
                            datetime.fromisoformat(start.replace('Z', '+00:00')))
                self.assertEqual(duration + timedelta(microseconds=1), timedelta(hours=hours))

    def test_replay_cutoff_and_local_day(self):
        result = self.window({'days': 1, 'as_of': '2025-03-02T23:15:00Z'})
        self.assertEqual(result['from'], '2025-03-03')
        self.assertEqual(result['until'], '2025-03-02T23:15:00Z')
        self.assertTrue(result['today_partial'])
        with self.assertRaises(ValueError):
            self.window({'from': '2025-03-03', 'to': '2025-03-04',
                         'as_of': '2025-03-02T23:15:00Z'})
        with self.assertRaises(ValueError):
            self.window({'as_of': '2025-03-10T12:34:56.123457Z'})

    def test_injected_clock_never_reads_live_clock(self):
        with patch.object(windows, '_now', side_effect=AssertionError('live clock')):
            self.assertEqual(self.window({'days': 1})['to'], '2025-03-10')
            self.assertEqual(self.window({'as_of': '2025-01-01T00:00:00+03:00'})['to'],
                             '2025-01-01')
        with patch.object(windows, '_now', return_value=self.now):
            self.assertEqual(windows.window({}), self.window({}))

    def test_invalid_options(self):
        invalid = [None, [], {'days': 1, 'complete_days': 1},
                   {'days': 1, 'from': '2025-01-01', 'to': '2025-01-02'},
                   {'complete_days': 1, 'from': '2025-01-01', 'to': '2025-01-02'},
                   {'from': '2025-01-01'}, {'to': '2025-01-01'},
                   {'from': '2025-03-02', 'to': '2025-03-01'},
                   {'from': '2025-03-10', 'to': '2025-03-11'},
                   {'from': '2024-01-01', 'to': '2025-01-01'},
                   {'from': '2025-02-29', 'to': '2025-03-01'},
                   {'from': '2025-3-01', 'to': '2025-03-01'}]
        for key in ('days', 'complete_days'):
            invalid += [{key: value} for value in
                        (True, False, None, 0, -1, 367, 1.0, '1.0', '+1', ' 1', '', [], {})]
        invalid += [{'tz': value} for value in (None, '', [], '../UTC', 'No/SuchZone')]
        invalid += [{'as_of': value} for value in
                    (None, '2025-01-01', '2025-01-01T00:00:00',
                     '2025-01-01 00:00:00Z', '2025-01-01T00:00:00+01:60',
                     '2025-01-01T00:00:00+24:00', '2025-01-01T24:00:00Z')]
        for opts in invalid:
            with self.subTest(options=opts), self.assertRaises(ValueError):
                self.window(opts)

    def test_rfc3339_fields_rejected_before_normalization(self):
        for clock in ('24:00:00', '24:01:00', '25:00:00', '99:00:00',
                      '00:60:00', '00:99:00', '00:00:60', '00:00:99'):
            for suffix in ('Z', 'z', '+00:00', '-03:00'):
                with self.subTest(clock=clock, suffix=suffix):
                    with self.assertRaisesRegex(ValueError, '^Invalid date window options$'):
                        self.window({'as_of': '2025-01-01T' + clock + suffix})
        for sign in ('+', '-'):
            for offset in ('24:00', '24:01', '99:00', '00:60', '01:60', '00:99'):
                with self.subTest(sign=sign, offset=offset):
                    with self.assertRaisesRegex(ValueError, '^Invalid date window options$'):
                        self.window({'as_of': '2025-01-01T00:00:00' + sign + offset})

    def test_rfc3339_valid_field_boundaries(self):
        for stamp, expected in (
            ('2025-01-02T00:00:00Z', '2025-01-02T00:00:00Z'),
            ('2025-01-02t23:59:59.999999z', '2025-01-02T23:59:59.999999Z'),
            ('2025-01-02T23:59:59+23:59', '2025-01-02T00:00:59Z'),
            ('2025-01-02T00:00:00-23:59', '2025-01-02T23:59:00Z'),
        ):
            with self.subTest(stamp=stamp):
                result = self.window({'days': 1, 'tz': 'UTC', 'as_of': stamp})
                self.assertEqual(result['until'], expected)

    def test_naive_clock_rejected_and_count_limit(self):
        with self.assertRaises(ValueError):
            windows.window({}, datetime(2025, 1, 1))
        self.assertEqual(self.window({'days': '366'})['to'], '2025-03-10')
        self.assertEqual(self.window({'complete_days': 366})['to'], '2025-03-09')


if __name__ == '__main__':
    unittest.main()
