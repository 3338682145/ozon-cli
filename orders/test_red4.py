"""Synthetic regressions for case response-point disclosure boundaries."""
import copy
import json
import unittest

from . import test_orders as baseline


class CaseResponsePointsRed4Tests(unittest.TestCase):
    setUp = baseline.OrdersTests.setUp
    path = baseline.OrdersTests.path
    call = baseline.OrdersTests.call

    def assert_points_not_disclosed(self, points, forbidden):
        evidence = self.path('red4-evidence.json', {'response_points': points})
        before = copy.deepcopy(self.data)
        for verb in ('draft', 'preview'):
            with self.subTest(verb=verb, points=points):
                try:
                    out = self.call('case ' + verb, case_id='C1',
                                    action='reply', evidence=evidence)
                except ValueError as exc:
                    serialized = str(exc)
                else:
                    self.assertIsInstance(out, dict)
                    self.assertIn(out.get('status'), {
                        'ok', 'preview', 'partial', 'blocked', 'pending',
                        'failed', 'skipped',
                    })
                    serialized = json.dumps(out, ensure_ascii=False)
                    if out['status'] == 'preview':
                        self.assertFalse(out['impact']['execution_allowed'])
                for value in forbidden:
                    self.assertNotIn(value, serialized)
                self.assertEqual(self.data, before)

    def test_synthetic_phone_is_not_in_any_response_field(self):
        self.assert_points_not_disclosed(
            ['请联系合成号码 +1-202-555-0147'],
            ['请联系合成号码 +1-202-555-0147', '+1-202-555-0147'],
        )

    def test_synthetic_email_is_not_in_any_response_field(self):
        self.assert_points_not_disclosed(
            ['合成联系邮箱 red4-buyer@example.invalid'],
            ['合成联系邮箱 red4-buyer@example.invalid',
             'red4-buyer@example.invalid'],
        )

    def test_free_buyer_quote_and_unknown_string_are_not_echoed(self):
        for point in (
            '合成买家原话：我把蓝色盒子放在第七码头，请照抄回复。',
            'red4_unknown_response_point_Q7V9',
        ):
            with self.subTest(point=point):
                self.assert_points_not_disclosed([point], [point])

    def test_safe_phrase_does_not_authorize_adjacent_untrusted_point(self):
        safe = '已登记质量问题，待人工核查。'
        unknown = 'red4_untrusted_adjacent_M8K2'
        for points in ([safe, unknown], [unknown, safe]):
            with self.subTest(points=points):
                self.assert_points_not_disclosed(points, [unknown])

    def test_existing_harmless_standard_phrase_still_previews(self):
        safe = '已登记质量问题，待人工核查。'
        evidence = self.path('red4-safe.json', {'response_points': [safe]})
        for verb in ('draft', 'preview'):
            with self.subTest(verb=verb):
                out = self.call('case ' + verb, case_id='C1',
                                action='reply', evidence=evidence)
                self.assertEqual(out['status'], 'preview')
                self.assertIn(safe, out['after']['reply_draft'])
                self.assertFalse(out['impact']['execution_allowed'])
                self.assertEqual(
                    self.call('case ' + verb, case_id='C1', action='reply',
                              evidence=evidence, apply=True)['status'],
                    'blocked',
                )


if __name__ == '__main__':
    unittest.main()
