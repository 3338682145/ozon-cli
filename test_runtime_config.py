"""Exercise development paths without running any configured live service."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import diagnostics
import history
import opstasks


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'PATH': '/usr/bin:/bin'}, clear=True))

    def test_launchers_on_clean_home_and_explicit_python(self):
        for name in ('ozon', 'ozon-lite'):
            for config in ({'PATH': str(Path(sys.executable).parent) + os.pathsep + '/usr/bin:/bin'},
                           {'OZON_PYTHON_BIN': sys.executable}):
                result = subprocess.run([Path(__file__).with_name(name).absolute(), 'help', '--json'],
                                        env={**os.environ, **config}, cwd=self.home,
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['entry'], 'ozon')
        result = subprocess.run([Path(__file__).with_name('ozon').absolute(), '--help'],
                                env={**os.environ, 'OZON_PYTHON_BIN': 'relative'},
                                capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b'relative', result.stderr)

    def test_override_and_isolated_candidate(self):
        os.environ.update(OZON_DATA_BIN='/tools/data', OZON_DATA_DB='/db/home',
                          OZON_DATA_CANDIDATE_BIN='/candidate/bin/data', OZON_SKU_TABLE='/tables/sku.md',
                          OZON_OPS_ENGINE='/ops/engine.py', OZON_OPS_DB='/db/ops.db',
                          OZON_MCP_BIN='/tools/mcp', OZON_SELLER_PATH='/custom/bin:/usr/bin:/bin')
        self.assertEqual(diagnostics._paths()[1]['data_go'], Path('/tools/data'))
        self.assertEqual(diagnostics._paths()[1]['ozon_ops'], Path('/ops/engine.py'))
        self.assertEqual(opstasks._paths(), (Path('/ops/engine.py'), Path('/db/ops.db')))
        self.assertEqual(history._sku_table(history.__file__), Path('/tables/sku.md'))
        import runtime_config
        self.assertEqual(runtime_config.mcp_bin(), Path('/tools/mcp'))
        self.assertEqual(runtime_config.seller_path(), '/custom/bin:/usr/bin:/bin')
        for candidate, exe, root in [(False, '/tools/data', '/db/home'),
                                     (True, '/candidate/bin/data', '/candidate')]:
            with patch('history.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'{}')) as child:
                history._go_process(['sku', '7'], candidate=candidate)
            self.assertEqual(child.call_args.args[0], [exe, 'sku', '7'])
            self.assertEqual(child.call_args.kwargs['env'], {'OZON_DATA_HOME': root})

    def test_bad_paths_rejected_and_managed_dependencies_protected(self):
        import runtime_config
        for invalid in ('', './foo', 'tool', '/path/../other', '/x\ny'):
            with self.subTest(path=invalid), patch.dict(os.environ, {'OZON_MCP_BIN': invalid}):
                with self.assertRaises(ValueError):
                    runtime_config.mcp_bin()
        for value in (':/bin', '/bin:.', 'relative', '/usr/bin:'):
            with patch.dict(os.environ, {'OZON_SELLER_PATH': value}), self.assertRaises(ValueError):
                runtime_config.seller_path()
        os.environ.update(OZON_OPS_ENGINE='/other', OZON_MCP_BIN='/other',
                          OZON_DATA_BIN='/other', OZON_SKU_TABLE='/other')
        with patch.object(Path, 'resolve', return_value=Path('/bundle/releases/v2/mod.py')):
            self.assertEqual(runtime_config.mcp_bin(), self.home / 'work/ozon-mcp/.venv/bin/ozon-mcp')
            self.assertEqual(opstasks._paths()[0], Path('/bundle/releases/v2/deps/ops/engine.py'))
            self.assertEqual(history._sku_table('mod.py'), Path('/bundle/releases/v2/deps/ops/operations/sku.md'))
            self.assertEqual(diagnostics._paths()[1]['data_go'], self.home / 'work/ozon-runtime/data/bin/ozondata')

    def test_distribution_inventory_follows_runtime(self):
        import tomllib
        import release
        with Path(__file__).with_name('pyproject.toml').open('rb') as stream:
            targets = tomllib.load(stream)['tool']['hatch']['build']['targets']
        files = set(release.CLI_FILES) - {'ozon'}
        self.assertEqual(set(targets['sdist']['only-include']), files | {'src/ozon_cli', 'pyproject.toml'})
        self.assertEqual(targets['wheel']['force-include'],
                         {name: 'ozon_cli/_runtime/' + name for name in files})
