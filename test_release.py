"""Offline, synthetic-only release tests. No child process or real HOME reads."""
import ast
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

import release


# Independent packaging expectation, not generated from the implementation constant.
PROJECT_FILES = (
    'ozon', 'cli.py', 'business.py', 'gateway.py', 'contracts.py',
    'permissions.json', 'guard.py', 'windows.py', 'stores.py', 'trade.py',
    'ads.py', 'listing.py', 'supply.py', 'records.py', 'history.py',
    'opstasks.py', 'seller.py', 'diagnostics.py', 'machine.py', 'release.py',
    'paging.py', 'contracts.json', 'lineage.py', 'lineage.json', 'preflight.py', 'read_status.py', 'runtime_config.py',
    'cli_args.py', 'cli_dispatch.py', 'text_rules.py',
)


class RuntimeLayoutTests(unittest.TestCase):
    def test_fixed_go_path_retains_fingerprint_and_permission_checks(self):
        home = Path('/synthetic-home')
        go = home / 'work/ozon-runtime/data/bin/ozondata'
        fingerprint = {'sha256': 'fixture', 'size': 10, 'executable': True}
        with patch.object(Path, 'home', return_value=home), patch.object(
                release, '_read', return_value=b'synthetic go1.24.1') as read, patch.object(
                release.os, 'access', return_value=True) as access, patch.object(
                release, '_fingerprint', return_value=fingerprint) as digest, patch.object(
                release, '_python', return_value={}), patch.object(
                release, '_mcp_sources', return_value={}), patch.object(
                release.subprocess, 'run', side_effect=AssertionError('unexpected execution')):
            result = release._runtime()
            read.assert_called_once_with(go)
            access.assert_called_once_with(go, os.X_OK)
            self.assertEqual(digest.call_args_list[0].args, (go,))
            self.assertEqual(result['go'], {'build': fingerprint, 'toolchains': ['go1.24.1']})
            access.return_value = False
            with self.assertRaisesRegex(release.ReleaseError, 'go-runtime'):
                release._runtime()


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='ozon-release-test-')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / 'installation'
        self.source = self.base / 'source'
        self.ops = self.base / 'ops'
        self.seller = self.base / 'seller'
        for directory in (self.root, self.source, self.ops, self.seller):
            directory.mkdir()
        for name in PROJECT_FILES:
            self.put(self.source / name, '# synthetic code\n')
        (self.source / 'ozon').chmod(0o755)
        for name in ('engine.py', 'operations/sku.md'):
            self.put(self.ops / name, '# synthetic ops\n')
        self.put(self.seller / 'ozon.py', '# synthetic seller\n')
        self.put(self.seller / 'main.py', '# unrelated seller helper\n')
        self.put(self.seller / 'tasks/keywords.json', '{"keywords":[]}\n')
        self.put(self.seller / 'tasks/what_to_sell_queries.json', '{"queries":[]}\n')
        for name in ('markers_seller_ru.json', 'frontend_ozon_ru.json', 'identity_ozon_ru.json'):
            self.put(self.seller / 'profiles' / name, '{"synthetic_rules":[]}\n')
        self.put(self.seller / 'requirements.txt', 'example==1.0\n')
        self.put(self.seller / 'scripts/run.sh', '#!/bin/sh\nexit 0\n')
        (self.seller / 'scripts/run.sh').chmod(0o755)
        self.runtime = {'home': '/synthetic-home', 'go': {'version': 'fixture'},
                        'python_mcp': {'version': '3.12.1'},
                        'python_seller': {'dependencies': {'example': '1.0'}}}
        probe = patch.object(release, '_runtime', side_effect=lambda: copy.deepcopy(self.runtime))
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def put(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')

    def install(self, version='v1', **kwargs):
        return release.install(self.root, version, self.source, self.ops, self.seller, **kwargs)

    def selected(self):
        return os.readlink(self.root / 'current')

    def test_install_verify_list_and_explicit_rollback(self):
        first = self.install()
        self.assertEqual(self.selected(), 'releases/v1')
        manifest = release.verify_runtime(first)
        self.assertEqual(manifest['version'], 'v1')
        self.assertEqual(set(manifest['files']), set(PROJECT_FILES) | {
            'deps/ops/engine.py', 'deps/ops/operations/sku.md', 'deps/seller/main.py',
            'deps/seller/ozon.py',
            'deps/seller/requirements.txt', 'deps/seller/scripts/run.sh',
            'deps/seller/tasks/keywords.json', 'deps/seller/tasks/what_to_sell_queries.json',
            'deps/seller/profiles/markers_seller_ru.json',
            'deps/seller/profiles/frontend_ozon_ru.json',
            'deps/seller/profiles/identity_ozon_ru.json'})
        self.put(self.source / 'cli.py', '# second build\n')
        self.install('v2')
        self.assertEqual(self.selected(), 'releases/v2')
        release.rollback(self.root, 'v1')
        self.assertEqual(self.selected(), 'releases/v1')
        self.assertEqual(release.list_releases(self.root), [
            {'version': 'v1', 'current': True}, {'version': 'v2', 'current': False}])

    def test_source_removal_does_not_break_installed_verification(self):
        directory = self.install()
        # Simulate an unavailable Workspace, using only the synthetic sources.
        self.source.rename(self.base / 'removed-source')
        self.ops.rename(self.base / 'removed-ops')
        self.seller.rename(self.base / 'removed-seller')
        self.assertEqual(release.verify_runtime(directory)['version'], 'v1')

    def test_whitelist_excludes_data_secrets_tests_and_nested_seller(self):
        for parent, name in ((self.source, 'test_cli.py'), (self.source, 'secret.json'),
                             (self.ops, 'tasks.sqlite3'), (self.seller, 'data/orders.json'),
                             (self.seller, '.env'), (self.seller, 'nested/helper.py'),
                             (self.seller, 'scripts/login.sh'),
                             (self.seller, 'tasks/private.json'),
                             (self.seller, 'profiles/private.json'),
                             (self.seller, 'profiles/nested/markers_seller_ru.json'),
                             (self.seller, 'profiles/markers_seller_ru.json.bak'),
                             (self.seller, 'tasks/nested/keywords.json')):
            self.put(parent / name, 'MUST_NOT_PACKAGE')
        directory = self.install()
        self.assertFalse(any(b'MUST_NOT_PACKAGE' in p.read_bytes()
                             for p in directory.rglob('*') if p.is_file()))

    def test_existing_version_is_immutable_and_no_activate_is_supported(self):
        first = self.install()
        before = (first / 'release.json').read_bytes()
        with self.assertRaises(release.ReleaseError):
            self.install()
        self.assertEqual((first / 'release.json').read_bytes(), before)
        self.install('v2', activate=False)
        self.assertEqual(self.selected(), 'releases/v1')

    def test_missing_required_new_module_fails_without_current(self):
        (self.source / 'machine.py').unlink()
        with self.assertRaises(release.ReleaseError):
            self.install()
        self.assertFalse((self.root / 'current').exists())
        self.assertEqual(list((self.root / 'releases').iterdir()), [])

    def test_bad_version_or_root_symlink_rejected(self):
        for version in ('../escape', '..', '', '/absolute', 'a/b', '.hidden'):
            with self.subTest(version=version), self.assertRaises(release.ReleaseError):
                self.install(version)
        alias = self.base / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(release.ReleaseError):
            release.install(alias, 'v1', self.source, self.ops, self.seller)

    def test_source_symlinks_rejected_even_inside_parent(self):
        original = self.source / 'cli.py'
        original.unlink()
        original.symlink_to(self.source / 'business.py')
        with self.assertRaises(release.ReleaseError):
            self.install()
        original.unlink()
        self.put(original, '# fixture')
        operations = self.ops / 'operations'
        operations.rename(self.ops / 'real-operations')
        operations.symlink_to(self.ops / 'real-operations', target_is_directory=True)
        with self.assertRaises(release.ReleaseError):
            self.install()

    def test_tamper_missing_extra_mode_and_runtime_drift_fail_closed(self):
        first = self.install()
        second = self.install('v2')
        cli = first / 'cli.py'
        original = cli.read_bytes()
        cli.write_text('# drift', encoding='utf-8')
        with self.assertRaises(release.ReleaseError):
            release.rollback(self.root, 'v1')
        self.assertEqual(self.selected(), 'releases/v2')
        cli.write_bytes(original)
        cli.chmod(0o755)
        with self.assertRaises(release.ReleaseError):
            release.verify_runtime(first)
        cli.chmod(0o644)
        extra = first / 'orders.sqlite3'
        self.put(extra, 'fixture')
        with self.assertRaises(release.ReleaseError):
            release.verify_runtime(first)
        extra.unlink()
        launcher = first / 'deps/seller/scripts/run.sh'
        launcher.unlink()
        with self.assertRaises(release.ReleaseError):
            release.verify_runtime(first)
        self.runtime['home'] = '/different-home'
        with self.assertRaises(release.ReleaseError):
            release.verify_runtime(second)

    def test_dependencies_must_match_exact_pins(self):
        for text in ('example>=1.0\n', 'example==2.0\n', '',
                     'example==1.0\nExample==1.0\n', '-r /elsewhere\n'):
            self.put(self.seller / 'requirements.txt', text)
            with self.subTest(text=text), self.assertRaises(release.ReleaseError):
                self.install()
        self.assertFalse((self.root / 'current').exists())

    def test_atomic_replace_failure_preserves_previous_current(self):
        self.install()
        self.install('v2', activate=False)
        with patch.object(release.os, 'replace', side_effect=OSError('fixture')):
            with self.assertRaises(release.ReleaseError):
                release.rollback(self.root, 'v2')
        self.assertEqual(self.selected(), 'releases/v1')
        self.assertFalse(list(self.root.glob('.switch-*')))

    def test_untrusted_current_and_release_symlink_rejected(self):
        self.install()
        current = self.root / 'current'
        current.unlink()
        current.symlink_to('../source')
        with self.assertRaises(release.ReleaseError):
            release.rollback(self.root, 'v1')
        current.unlink()
        current.mkdir()
        with self.assertRaises(release.ReleaseError):
            release.rollback(self.root, 'v1')

    def test_duplicate_manifest_keys_and_manifest_version_rejected(self):
        directory = self.install()
        manifest = directory / 'release.json'
        self.put(manifest, '{"schema":1,"schema":1}')
        with self.assertRaises(release.ReleaseError):
            release.verify_runtime(directory)

    def test_installed_default_never_falls_back(self):
        missing = self.root / 'releases' / 'missing'
        missing.mkdir(parents=True)
        with patch.object(release, '__file__', str(missing / 'release.py')):
            with self.assertRaises(release.ReleaseError):
                release.verify_runtime()
        standalone = self.base / 'standalone'
        standalone.mkdir()
        self.put(standalone / 'release.json', '{}')
        with patch.object(release, '__file__', str(standalone / 'release.py')):
            with self.assertRaises(release.ReleaseError):
                release.verify_runtime()

    def test_verify_cli_outputs_only_summary(self):
        directory = self.install()
        output = io.StringIO()
        with patch('sys.stdout', output):
            code = release.main(['verify', '--directory', str(directory)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue()), {'version': 'v1', 'status': 'ok'})

    def test_mcp_sources_only_scan_src_and_include_package_json(self):
        root = self.base / 'mcp'
        self.put(root / 'src/ozon_mcp/server.py', '# synthetic MCP')
        self.put(root / 'src/ozon_mcp/data/contracts.json', '{}')
        self.put(root / 'data/private.json', 'excluded')
        self.put(root / '.venv/unrelated.py', '# excluded')
        original_glob = Path.glob
        original_rglob = Path.rglob

        def glob(path, pattern, **kwargs):
            self.assertNotEqual(path, root, 'MCP root must not be enumerated')
            return original_glob(path, pattern, **kwargs)

        def rglob(path, pattern, **kwargs):
            self.assertNotEqual(path, root, 'MCP root must not be enumerated')
            return original_rglob(path, pattern, **kwargs)

        with patch.object(Path, 'glob', glob), patch.object(Path, 'rglob', rglob):
            before = release._mcp_sources(root)
        self.assertEqual(before['count'], 2)
        self.assertEqual(set(before), {'count', 'sha256'})
        self.put(root / 'src/ozon_mcp/data/contracts.json', '{"changed":true}')
        self.assertNotEqual(before, release._mcp_sources(root))
        before = release._mcp_sources(root)
        self.put(root / 'data/private.json', 'excluded changed')
        self.assertEqual(before, release._mcp_sources(root))
        source = root / 'src/ozon_mcp/server.py'
        source.unlink()
        source.symlink_to(self.source / 'cli.py')
        with self.assertRaises(release.ReleaseError):
            release._mcp_sources(root)

    def test_missing_dependency_and_runtime_probe_failure_preserve_current(self):
        self.install()
        del self.runtime['python_seller']['dependencies']['example']
        with self.assertRaises(release.ReleaseError):
            self.install('v2')
        self.assertEqual(self.selected(), 'releases/v1')
        with patch.object(release, '_runtime', side_effect=OSError('private detail')):
            with self.assertRaisesRegex(release.ReleaseError,
                                        r'^Local release verification failed\. Stage: runtime\.$'):
                release.verify_runtime(self.root / 'releases/v1')

    def test_python_metadata_and_source_fingerprints_without_execution(self):
        home = patch.object(release.Path, 'home', return_value=self.base)
        home.start()
        self.addCleanup(home.stop)
        run = patch.object(release.subprocess, 'run', return_value=subprocess.CompletedProcess(
            [], 0, stdout=b'Python 3.12.2\n', stderr=b''))
        runner = run.start()
        self.addCleanup(run.stop)
        venv = self.base / '.ozon-seller/venv'
        python = venv / 'bin/python'
        self.put(python, 'synthetic interpreter, never executed')
        python.chmod(0o755)
        self.put(venv / 'pyvenv.cfg', 'version = 3.12.2\n')
        site = venv / 'lib/python3.12/site-packages'
        self.put(site / 'example-1.0.dist-info/METADATA',
                 'Metadata-Version: 2.1\nName: example\nVersion: 1.0\n')
        self.put(site / 'example.py', '# fixture')
        first = release._python(python)
        self.assertEqual(first['version'], '3.12.2')
        self.assertEqual(first['dependencies'], {'example': '1.0'})
        runner.assert_called_once_with([str(python), '-IBS', '--version'],
                                       capture_output=True, timeout=10, check=True,
                                       env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, cwd='/')
        self.assertEqual(set(first['sources']), {'count', 'sha256'})
        # Emulate case-insensitive rglob matching a lowercase directory on
        # every platform, without traversing any real installation.
        metadata_dir = site / 'mypy/typeshed/stdlib/importlib/metadata'
        metadata_dir.mkdir(parents=True)
        self.put(site / 'unrelated/METADATA', 'not distribution metadata')
        original_rglob = Path.rglob

        def rglob(path, pattern, **kwargs):
            yield from original_rglob(path, pattern, **kwargs)
            if path == site and pattern == 'METADATA':
                yield metadata_dir

        with patch.object(Path, 'rglob', rglob):
            self.assertEqual(first, release._python(python))
            metadata_dir.rmdir()
            metadata_dir.symlink_to(site / 'example-1.0.dist-info', target_is_directory=True)
            with self.assertRaises(release.ReleaseError):
                release._python(python)
            metadata_dir.unlink()
        self.put(site / 'example.py', '# changed source')
        self.assertNotEqual(first, release._python(python))
        self.put(venv / 'pyvenv.cfg', 'version = 3.11.9\n')
        with self.assertRaises(release.ReleaseError):
            release._python(python)

    def test_inventory_matches_actual_local_module_imports(self):
        project = Path(release.__file__).resolve().parent
        self.assertEqual(set(release.CLI_FILES), set(PROJECT_FILES))
        for name in PROJECT_FILES:
            self.assertTrue((project / name).is_file(), name)
            if not name.endswith('.py'):
                continue
            tree = ast.parse((project / name).read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                         else [node.module] if isinstance(node, ast.ImportFrom) and node.module
                         else [])
                for module in names:
                    local = module.split('.')[0] + '.py'
                    if (project / local).is_file():
                        self.assertIn(local, PROJECT_FILES, (name, local))

    def test_paging_contracts_and_seller_entrypoint_are_required(self):
        for parent, name in ((self.source, 'paging.py'), (self.source, 'contracts.json'),
                             (self.source, 'lineage.json'), (self.source, 'lineage.py'),
                             (self.seller, 'ozon.py')):
            path = parent / name
            content = path.read_bytes()
            path.unlink()
            with self.subTest(name=name), self.assertRaises(release.ReleaseError):
                self.install()
            path.write_bytes(content)
        directory = self.install()
        for name in ('paging.py', 'contracts.json', 'lineage.json', 'lineage.py', 'preflight.py', 'deps/seller/ozon.py'):
            path = directory / name
            content = path.read_bytes()
            path.unlink()
            with self.subTest(installed=name), self.assertRaises(release.ReleaseError):
                release.verify_runtime(directory)
            path.write_bytes(content)

    def test_seller_assets_required_verified_and_symlinks_rejected(self):
        assets = ('tasks/keywords.json', 'tasks/what_to_sell_queries.json',
                  'profiles/markers_seller_ru.json', 'profiles/frontend_ozon_ru.json',
                  'profiles/identity_ozon_ru.json')
        for name in assets:
            path = self.seller / name
            content = path.read_bytes()
            path.unlink()
            with self.subTest(missing_source=name), self.assertRaises(release.ReleaseError):
                self.install()
            path.symlink_to(self.seller / 'ozon.py')
            with self.subTest(link_source=name), self.assertRaises(release.ReleaseError):
                self.install()
            path.unlink()
            path.write_bytes(content)
        directory = self.install()
        for name in assets:
            path = directory / 'deps/seller' / name
            content = path.read_bytes()
            self.assertEqual(content, (self.seller / name).read_bytes())
            path.write_bytes(b'changed')
            with self.subTest(tampered=name), self.assertRaises(release.ReleaseError):
                release.verify_runtime(directory)
            path.unlink()
            # Required even when an altered manifest also omits the entry.
            manifest_path = directory / 'release.json'
            original = manifest_path.read_bytes()
            manifest = json.loads(original)
            del manifest['files']['deps/seller/' + name]
            self.put(manifest_path, json.dumps(manifest))
            with self.subTest(missing_installed=name), self.assertRaises(release.ReleaseError):
                release.verify_runtime(directory)
            manifest_path.write_bytes(original)
            path.write_bytes(content)
        self.assertEqual(release.verify_runtime(directory)['version'], 'v1')

    def test_unapproved_profiles_rejected_even_when_manifest_lists_them(self):
        directory = self.install()
        manifest_path = directory / 'release.json'
        original = manifest_path.read_bytes()
        for name in ('profiles/private.json', 'profiles/nested/markers_seller_ru.json',
                     'profiles/markers_seller_ru.json.bak', 'profiles/other.py'):
            relative = 'deps/seller/' + name
            self.assertFalse(release._allowed(relative))
            path = directory / relative
            self.put(path, '{}')
            manifest = json.loads(original)
            manifest['files'][relative] = release._fingerprint(path)
            self.put(manifest_path, json.dumps(manifest))
            with self.subTest(extra=name), self.assertRaises(release.ReleaseError):
                release.verify_runtime(directory)
            path.unlink()
            manifest_path.write_bytes(original)
        self.assertEqual(release.verify_runtime(directory)['version'], 'v1')

    def test_uv_short_versions_fixed_editable_target_and_version_cross_checks(self):
        with patch.object(release.Path, 'home', return_value=self.base), patch.object(
                release.subprocess, 'run') as run:
            for relative, minor, patch_version in (
                    ('work/ozon-mcp/.venv', '3.14', '3.14.7'),
                    ('.ozon-seller/venv', '3.12', '3.12.9')):
                venv = self.base / relative
                python = venv / 'bin/python'
                self.put(python, 'synthetic executable')
                python.chmod(0o755)
                config = venv / 'pyvenv.cfg'
                self.put(config, 'version_info = ' + minor + '\n')
                site = venv / ('lib/python' + minor + '/site-packages')
                self.put(site / 'example-1.0.dist-info/METADATA',
                         'Metadata-Version: 2.1\nName: example\nVersion: 1.0\n')
                pth = site / '_editable_impl_ozon_mcp.pth'
                self.put(pth, str(self.base / 'work/ozon-mcp/src') + '\n')
                run.return_value = subprocess.CompletedProcess(
                    [], 0, stdout=('Python ' + patch_version + '\n').encode(), stderr=b'')
                with self.subTest(venv=relative):
                    result = release._python(python)
                    self.assertEqual(result['version'], patch_version)
                    self.assertEqual(result['sources']['count'], 2)
                    for text in ('version_info = 3.11\n',
                                 'version_info = ' + minor + '\nversion = 3.12.1\n',
                                 'version_info = bad\n', '',
                                 'version_info = ' + minor + '\nversion_info = ' + minor):
                        self.put(config, text)
                        with self.assertRaises(release.ReleaseError):
                            release._python(python)
                    self.put(config, 'version_info = ' + minor + '\n')
                    if relative.startswith('work/'):
                        for target in ('/elsewhere/src\n',
                                       str(self.base / 'work/ozon-mcp/src') + '\nimport unsafe\n'):
                            self.put(pth, target)
                            with self.assertRaises(release.ReleaseError):
                                release._python(python)
                        pth.unlink()
                        with self.assertRaises(release.ReleaseError):
                            release._python(python)
            run.reset_mock()
            with self.assertRaises(release.ReleaseError):
                release._python(self.base / 'untrusted/bin/python')
            run.assert_not_called()

    def test_aggregate_is_stable_compact_and_path_sensitive(self):
        one = {'size': 3, 'sha256': 'fixture', 'executable': False}
        self.assertEqual(release._aggregate({'b': one, 'a': one}),
                         release._aggregate({'a': one, 'b': one}))
        self.assertNotEqual(release._aggregate({'a': one}),
                            release._aggregate({'b': one}))
        self.assertLess(len(json.dumps(release._aggregate(
            {str(i): one for i in range(2000)}))), 120)

    def test_cli_failure_has_only_fixed_phase_no_private_details(self):
        directory = self.install()
        error = io.StringIO()
        with patch.object(release, '_runtime', side_effect=OSError('/private/secret')), \
                patch('sys.stderr', error):
            code = release.main(['verify', '--directory', str(directory)])
        self.assertEqual(code, 1)
        self.assertEqual(error.getvalue(),
                         'Local release verification failed. Stage: runtime.\n')
        with self.assertRaisesRegex(release.ReleaseError, 'Stage: mcp-python'):
            with release._phase('mcp-python'):
                raise subprocess.TimeoutExpired('/private/secret', 10)


if __name__ == '__main__':
    unittest.main()
