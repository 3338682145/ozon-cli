"""Synthetic regressions for MCP source-root precedence; no network access."""
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import api


class SourceFileRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.relative = Path('data') / 'seller_swagger.json'
        self.get_path = Mock(return_value=None)
        runtime = types.ModuleType('ozon_runtime')
        runtime.get_path = self.get_path
        self.modules = patch.dict('sys.modules', {'ozon_runtime': runtime})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def source(self, root):
        file = root / self.relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('{"paths": {}}', encoding='utf-8')
        return file

    def test_configured_root_precedes_default_discovery(self):
        configured = self.base / 'configured'
        expected = self.source(configured)
        self.get_path.return_value = str(configured)
        with patch.object(api.importlib.util, 'find_spec') as discover:
            self.assertEqual(api._source_file({}, self.relative), expected)
        discover.assert_not_called()
        self.get_path.assert_called_once_with('OZON_CLI_MCP_ROOT')

    def test_configured_checkout_root_supports_existing_nested_layout(self):
        configured = self.base / 'checkout'
        expected = self.source(configured / 'src' / 'ozon_mcp')
        self.get_path.return_value = str(configured)
        self.assertEqual(api._source_file({}, self.relative), expected)

    def test_explicit_root_overrides_runtime_configuration(self):
        explicit = self.base / 'explicit'
        expected = self.source(explicit)
        self.get_path.side_effect = ValueError('invalid configuration')
        self.assertEqual(api._source_file({'mcp_root': str(explicit)}, self.relative), expected)
        self.get_path.assert_not_called()

    def test_missing_explicit_root_never_falls_back(self):
        self.get_path.return_value = str(self.base / 'configured')
        self.source(self.base / 'configured')
        with patch.object(api.importlib.util, 'find_spec') as discover:
            result = api._source_file({'mcp_root': str(self.base / 'missing')}, self.relative)
        self.assertIsNone(result)
        self.get_path.assert_not_called()
        discover.assert_not_called()

    def test_missing_configured_root_never_falls_back(self):
        self.get_path.return_value = str(self.base / 'missing')
        with patch.object(api.importlib.util, 'find_spec') as discover:
            self.assertIsNone(api._source_file({}, self.relative))
        discover.assert_not_called()

    def test_unconfigured_preserves_home_discovery(self):
        expected = self.source(self.base / 'work' / 'ozon-mcp' / 'src' / 'ozon_mcp')
        with patch.object(api.Path, 'home', return_value=self.base), patch.object(api.importlib.util, 'find_spec', return_value=None):
            self.assertEqual(api._source_file({}, self.relative), expected)

    def test_unconfigured_preserves_installed_discovery(self):
        installed = self.base / 'installed'
        expected = self.source(installed)
        spec = types.SimpleNamespace(submodule_search_locations=[str(installed)])
        with patch.object(api.Path, 'home', return_value=self.base), patch.object(api.importlib.util, 'find_spec', return_value=spec):
            self.assertEqual(api._source_file({}, self.relative), expected)

    def test_configuration_error_propagates_without_content(self):
        error = ValueError('invalid configuration')
        self.get_path.side_effect = error
        for command in ('api search', 'api workflow'):
            with self.subTest(command=command), patch.object(api.importlib.util, 'find_spec') as discover:
                with self.assertRaises(ValueError) as raised:
                    api.handle(command, {}, {}, {})
                self.assertIs(raised.exception, error)
                discover.assert_not_called()


if __name__ == '__main__':
    unittest.main()
