"""Synthetic reason-bearing runtime errors; no engines or workers executed."""
import json
import unittest
from pathlib import Path
from unittest import mock

from finance import local_profit, local_quote


def path_error(reason):
    error = ValueError('private configuration')
    error.reason = reason
    return error


class RuntimePathReasonTests(unittest.TestCase):
    CASES = (
        ('empty', 'engine_path_unavailable'),
        ('relative', 'engine_path_not_absolute'),
        ('unknown', 'engine_path_configuration_invalid'),
        (None, 'engine_path_configuration_invalid'),
    )

    def test_profit_reason_mapping_before_file_access(self):
        for reason, expected in self.CASES:
            with self.subTest(reason=reason):
                with mock.patch.object(local_profit, 'get_path', side_effect=path_error(reason)) as getter, \
                     mock.patch.object(Path, 'open') as opened:
                    with self.assertRaises(local_profit.EngineUnavailable) as caught:
                        local_profit._load_engine()
                self.assertEqual(str(caught.exception), expected)
                self.assertNotIn('private configuration', str(caught.exception))
                getter.assert_called_once_with('OZON_FINANCE_PROFIT_FILE', default=None)
                opened.assert_not_called()

    def test_quote_reason_mapping_before_worker_start(self):
        for reason, expected in self.CASES:
            with self.subTest(reason=reason):
                with mock.patch.object(local_quote, '_form', return_value={
                        'source': 'synthetic', 'sku': '001', 'form': {}}), \
                     mock.patch.object(local_quote.impl, '_base', return_value={}), \
                     mock.patch.object(local_quote, 'get_path', side_effect=path_error(reason)) as getter, \
                     mock.patch.object(local_quote.subprocess, 'run') as worker:
                    result = local_quote.simulate({})
                getter.assert_called_once_with('OZON_AGENT_ROOT', default=None)
                worker.assert_not_called()
                self.assertEqual(result['status'], 'partial')
                self.assertIsNone(result['result'])
                self.assertEqual(result['missing_reasons'], [expected])
                self.assertNotIn('private configuration', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
