"""Synthetic tests for closed response intents and single evidence reads."""
import copy
import json
import unittest
from unittest.mock import patch

from . import implementation as impl
from . import test_orders as baseline
from .case_intents import PHRASES


class CaseIntentTests(unittest.TestCase):
    setUp = baseline.OrdersTests.setUp
    path = baseline.OrdersTests.path
    call = baseline.OrdersTests.call

    def test_each_intent_and_legacy_phrase(self):
        before = copy.deepcopy(self.data)
        for intent, phrase in PHRASES.items():
            for point in (intent, phrase):
                for verb in ('draft', 'preview'):
                    evidence = self.path('intent.json', {'response_points': [point]})
                    with patch.object(impl, 'file_json', wraps=impl.file_json) as read:
                        out = self.call('case ' + verb, case_id='C1',
                                        action='reply', evidence=evidence)
                    self.assertEqual(read.call_count, 1)
                    self.assertEqual(out['status'], 'preview')
                    self.assertEqual(out['after']['reply_draft'], '1. ' + phrase)
                    self.assertEqual(out['evidence'], {'response_points': [phrase]})
                    self.assertTrue(out['after']['review_required'])
                    self.assertFalse(out['impact']['execution_allowed'])
        self.assertEqual(self.data, before)

    def test_unused_evidence_fields_are_dropped(self):
        marker = 'synthetic-private-contact@example.invalid'
        evidence = self.path('extra.json', {
            'response_points': ['quality_registered'],
            'notes': marker, marker: {'arbitrary': marker},
            'attachments': [{'caption': marker}],
        })
        for verb in ('draft', 'preview'):
            out = self.call('case ' + verb, case_id='C1', action='reply', evidence=evidence)
            self.assertNotIn(marker, json.dumps(out))
            self.assertEqual(set(out['evidence']), {'response_points'})

    def test_unknown_points_rejected_without_echo(self):
        marker = 'synthetic-private-location-42'
        for points in ([marker], ['quality_registered', marker],
                       [marker, 'quality_registered'],
                       [PHRASES['quality_registered'] + marker],
                       [{'notes': marker}], marker, None):
            evidence = self.path('unknown.json', {'response_points': points})
            for verb in ('draft', 'preview'):
                with self.assertRaises(ValueError) as caught:
                    self.call('case ' + verb, case_id='C1', action='reply', evidence=evidence)
                self.assertNotIn(marker, str(caught.exception))

    def test_missing_points_do_not_create_reply(self):
        for body in ({}, {'response_points': []}):
            evidence = self.path('empty.json', body)
            out = self.call('case draft', case_id='C1', action='reply', evidence=evidence)
            self.assertIsNone(out['after']['reply_draft'])
            self.assertIn('response_points_missing', out['missing_reasons'])
            self.assertEqual(out['evidence'], {'response_points': []})

    def test_direct_implementation_has_same_boundary(self):
        evidence = self.path('direct.json', {'response_points': ['untrusted-synthetic-value']})
        with self.assertRaises(ValueError) as caught:
            impl.handle('case draft', {}, {'store': 'demo', 'case_id': 'C1',
                        'action': 'reply', 'evidence': evidence}, self.data)
        self.assertNotIn('untrusted-synthetic-value', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
