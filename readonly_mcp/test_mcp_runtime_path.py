"""Runtime path regressions; never starts a child process."""
import unittest
from unittest.mock import patch

import readonly_mcp as m


class RuntimePathTests(unittest.TestCase):
    def test_invalid_configuration_is_sanitized_without_fallback(self):
        with patch.dict('os.environ', {'OZON_CLI_MCP_BIN': '/fallback/ozon-mcp'}), \
                patch('ozon_runtime.get_path', side_effect=ValueError('private configuration text')) as get_path, \
                patch('subprocess.Popen') as launch:
            with self.assertRaisesRegex(m.AdapterError, '^trusted_binary_unavailable$'):
                m._Transport().__enter__()
            get_path.assert_called_once_with('OZON_CLI_MCP_BIN')
            launch.assert_not_called()

    def test_missing_and_untrusted_paths_never_launch(self):
        for value in (None, '', 'ozon-mcp', '/synthetic/not-approved'):
            with self.subTest(value=value), \
                    patch('ozon_runtime.get_path', return_value=value), \
                    patch('subprocess.Popen') as launch:
                with self.assertRaisesRegex(m.AdapterError, '^trusted_binary_unavailable$'):
                    m._Transport().__enter__()
                launch.assert_not_called()

    def test_runtime_value_used_not_environment(self):
        with patch.dict('os.environ', {'OZON_CLI_MCP_BIN': '/environment/ozon-mcp',
                                      'OZON_CLIENT_ID': 'synthetic', 'OZON_API_KEY': 'synthetic'}), \
                patch('ozon_runtime.get_path', return_value='/configured/ozon-mcp') as get_path, \
                patch.object(m.Path, 'is_file', return_value=True), \
                patch('os.access', return_value=True), \
                patch('subprocess.Popen', side_effect=OSError('synthetic launch failure')) as launch:
            with self.assertRaisesRegex(m.AdapterError, '^mcp_initialization_failed$'):
                m._Transport().__enter__()
            get_path.assert_called_once_with('OZON_CLI_MCP_BIN')
            self.assertEqual(launch.call_args.args[0], ['/configured/ozon-mcp'])
            self.assertFalse(launch.call_args.kwargs['shell'])
            self.assertEqual(set(launch.call_args.kwargs['env']), {'OZON_CLIENT_ID', 'OZON_API_KEY'})


if __name__ == '__main__':
    unittest.main()
