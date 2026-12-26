"""H05 regression: synthetic multi-member scope and safe blocked output."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from growth import handle
from growth.implementation import handle as implementation_handle


class SharedCampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = json.loads(Path(__file__).with_name('example_h05_shared.json').read_text(encoding='utf-8'))
        self.path = Path(self.tmp.name) / 'shared.json'
        self.path.write_text(json.dumps(self.data), encoding='utf-8')
        self.row = {'store': 'demo', 'campaign_id': 'shared01', 'sku': '001'}

    def assert_blocked(self, result):
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('shared_campaign_single_sku_control_unavailable; no_group_fallback', result['missing_reasons'])
        self.assertEqual(result['requests_sent'], 0)
        for key in ('request', 'requests', 'before', 'after'):
            self.assertNotIn(key, result)
        impact = result['impact']
        self.assertEqual(impact['members'], ['001', '002'])
        self.assertEqual(impact['campaign_id'], 'shared01')
        self.assertEqual(impact['scope'], 'blocked_campaign_wide_effect')
        self.assertEqual(impact['requested_scope'], 'single_sku')
        self.assertEqual(impact['requested_sku'], '001')
        self.assertEqual(impact['side_effects'], [])
        self.assertEqual(impact['requests_sent'], 0)

    def test_multi_member_bid_remove_and_add_both_entrypoints(self):
        original = deepcopy(self.data)
        for entrypoint in (handle, implementation_handle):
            for verb in ('bid', 'remove', 'add'):
                with self.subTest(entrypoint=entrypoint.__module__, verb=verb):
                    row = dict(self.row)
                    if verb == 'bid':
                        row.update(bid='5.00', unit='RUB/click')
                    first = entrypoint('ads ' + verb, {}, row, self.data)
                    self.assert_blocked(first)
                    self.assertEqual(first, entrypoint('ads ' + verb, {}, row, self.data))
        self.assertEqual(self.data, original)

    def test_blocked_sources_do_not_echo_sensitive_fixture_fields(self):
        marker = 'SYNTHETIC-PRIVATE-DO-NOT-ECHO'
        for name in ('campaigns', 'campaign_members'):
            env = self.data['growth'][name]
            env['provenance'] = marker
            env['total'] = marker
            for rec in env['records']:
                rec.update(api_key=marker, buyer_text=marker, private_metadata={'token': marker})
        for entrypoint in (handle, implementation_handle):
            for verb in ('bid', 'remove'):
                with self.subTest(entrypoint=entrypoint.__module__, verb=verb):
                    result = entrypoint('ads ' + verb, {}, dict(self.row, bid='5', unit='RUB/click'), self.data)
                    self.assert_blocked(result)
                    self.assertNotIn(marker, json.dumps(result))
                    for source in result['sources']:
                        for rec in source['records']:
                            self.assertLessEqual(set(rec), {'store', 'campaign_id', 'sku'})

    def test_snapshot_option_uses_multi_member_example(self):
        result = handle('ads remove', {}, dict(self.row, snapshot=str(self.path)), {})
        self.assert_blocked(result)

    def test_incomplete_or_mismatched_inventory_still_blocks(self):
        for change in ('incomplete', 'count_mismatch'):
            data = deepcopy(self.data)
            if change == 'incomplete':
                data['growth']['campaign_members']['complete'] = False
            else:
                data['growth']['campaigns']['records'][0]['member_count'] = 3
            result = handle('ads remove', {}, self.row, data)
            self.assertEqual(result['status'], 'blocked')
            self.assertNotIn('request', result)
            self.assertEqual(result['requests_sent'], 0)


if __name__ == '__main__':
    unittest.main()
