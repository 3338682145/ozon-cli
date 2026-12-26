"""Synthetic posting-level accounting evidence; no network or real data."""
import copy
import json
import unittest

from orders import test_posting_archive as archive_tests

sample = archive_tests.sample


class UnallocatedAccrualTests(unittest.TestCase):
    setUp = archive_tests.PostingArchiveTests.setUp
    save = archive_tests.PostingArchiveTests.save
    call = archive_tests.PostingArchiveTests.call

    def unknown_event(self):
        event = copy.deepcopy(sample()['accruals'][0]['accruals'][0])
        event.update(sku=None, quantity=None, private='PRIVATE_SENTINEL')
        return event

    def test_unknown_fields_remain_posting_only_even_with_single_item(self):
        self.raw['postings'][0]['products'] = self.raw['postings'][0]['products'][:1]
        self.raw['accruals'][0]['accruals'] = [self.unknown_event()]
        self.save()
        out = self.call()
        posting = out['records'][0]
        self.assertNotIn('accruals', posting)
        event, = posting['unallocated_accruals']
        self.assertIsNone(event['sku'])
        self.assertIsNone(event['quantity'])
        self.assertNotIn('line_id', event)
        self.assertEqual(event['source_index'], [0, 0])
        self.assertEqual(event['accrued'], {'amount': '-12.3400', 'currency': 'RUB'})
        self.assertEqual(out['status'], 'partial')
        self.assertIn('accrual_sku_missing', out['missing_reasons'])
        self.assertIn('accrual_quantity_unknown', out['missing_reasons'])
        self.assertIn('accrual_product_line_ambiguous_or_missing', out['missing_reasons'])
        self.assertIn('posting_accrual_evidence_missing', out['missing_reasons'])
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(out))
        self.assertEqual(out['writes_performed'], 0)

    def test_17_postings_62_events_53_direct_9_unallocated(self):
        prototype = self.raw['postings'][0]
        direct = self.raw['accruals'][0]['accruals'][0]
        self.raw['postings'] = []
        self.raw['accruals'] = []
        for index in range(17):
            posting = copy.deepcopy(prototype)
            posting['posting_number'] = 'P' + str(index)
            posting['products'] = posting['products'][:1]
            self.raw['postings'].append(posting)
            events = [copy.deepcopy(direct) for _ in range(4 if index < 2 else 3)]
            if index < 9:
                events.append(self.unknown_event())
            self.raw['accruals'].append({'posting_number': posting['posting_number'],
                                         'accruals': events})
        self.save()
        out = self.call('order export', sku='123')
        self.assertEqual(len(out['records']), 17)
        allocated, unallocated = [], []
        for posting in out['records']:
            allocated.extend(posting.get('accruals', []))
            unallocated.extend(posting.get('unallocated_accruals', []))
        self.assertEqual(len(allocated), 53)
        self.assertEqual(len(unallocated), 9)
        indexes = [tuple(event['source_index']) for event in allocated + unallocated]
        self.assertEqual(len(indexes), len(set(indexes)))
        self.assertEqual(set(indexes), {(g, e) for g, group in enumerate(self.raw['accruals'])
                                        for e in range(len(group['accruals']))})
        self.assertTrue(all(event['sku'] is None and event['quantity'] is None
                            and 'line_id' not in event for event in unallocated))
        self.assertTrue(all('line_id' in event for event in allocated))
        self.assertEqual(out['status'], 'partial')
        for key in ('net_profit', 'total_amount', 'net_amount'):
            self.assertNotIn(key, json.dumps(out))

    def test_duplicate_product_lines_and_unmatched_sku_stay_unallocated(self):
        self.raw['postings'][0]['products'].append(
            copy.deepcopy(self.raw['postings'][0]['products'][0]))
        unmatched = copy.deepcopy(self.raw['accruals'][0]['accruals'][0])
        unmatched['sku'] = '999'
        self.raw['accruals'][0]['accruals'].append(unmatched)
        self.save()
        posting = self.call()['records'][0]
        self.assertEqual([event['sku'] for event in posting['accruals']], ['456'])
        self.assertEqual([event['sku'] for event in posting['unallocated_accruals']],
                         ['123', '999'])
        self.assertTrue(all('line_id' not in event for event in posting['unallocated_accruals']))

    def test_ambiguous_or_missing_posting_cannot_receive_unallocated_events(self):
        self.raw['accruals'][0]['accruals'] = [self.unknown_event()]
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                raw = copy.deepcopy(self.raw)
                if duplicate:
                    raw['postings'].append(copy.deepcopy(raw['postings'][0]))
                else:
                    raw['accruals'][0]['posting_number'] = 'missing'
                self.path.write_text(json.dumps(raw), encoding='utf-8')
                out = self.call()
                self.assertIn('accrual_posting_ambiguous_or_missing', out['missing_reasons'])
                self.assertTrue(all('accruals' not in posting and
                                    'unallocated_accruals' not in posting
                                    for posting in out['records']))

    def test_unallocated_projection_rejects_arbitrary_nested_fields(self):
        event = self.unknown_event()
        for key in ('type_id', 'accrued', 'accrual_date', 'quantity'):
            event[key] = {'private': 'PRIVATE_SENTINEL'}
        self.raw['accruals'][0]['accruals'] = [event, None]
        self.save()
        out = self.call()
        projected, = out['records'][0]['unallocated_accruals']
        self.assertEqual(set(projected), {'posting', 'sku', 'quantity', 'source_index'})
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(out))
        self.assertIn('accrual_row_invalid', out['missing_reasons'])


if __name__ == '__main__':
    unittest.main()
