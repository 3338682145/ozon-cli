"""Explicit local releases. No downloads, dependency installation or data migration.

Layout: ROOT/releases/VERSION/{cli.py,release.json,deps/...}, ROOT/current.
Only current is replaced; rollback selects an existing, fully verified version.
Manifests detect drift, not malicious replacement by a writer of the release root.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

import runtime_config

CLI_FILES = (
    'ozon', 'cli.py', 'business.py', 'gateway.py', 'contracts.py',
    'permissions.json', 'guard.py', 'windows.py', 'stores.py', 'trade.py',
    'ads.py', 'listing.py', 'supply.py', 'records.py', 'history.py',
    'opstasks.py', 'seller.py', 'diagnostics.py', 'machine.py', 'release.py',
    'paging.py', 'contracts.json', 'lineage.py', 'lineage.json', 'preflight.py', 'read_status.py', 'runtime_config.py',
    'cli_args.py', 'cli_dispatch.py', 'text_rules.py',
)
OPS_FILES = ('engine.py', 'operations/sku.md')
SELLER_TASK_FILES = ('tasks/keywords.json', 'tasks/what_to_sell_queries.json')
SELLER_PROFILE_FILES = (
    'profiles/markers_seller_ru.json',
    'profiles/frontend_ozon_ru.json',
    'profiles/identity_ozon_ru.json',
)
SELLER_ASSET_FILES = SELLER_TASK_FILES + SELLER_PROFILE_FILES
_VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
MAX_FILE = 64 * 1024 * 1024
MAX_FILES = 2048


class ReleaseError(ValueError):
    """Safe local failure; does not expose file contents or child output."""


def _fail(stage='validation'):
    message = 'Local release verification failed.'
    if stage:
        message += ' Stage: ' + stage + '.'
    raise ReleaseError(message) from None


@contextmanager
def _phase(name):
    # Names are fixed internal labels, never paths, child output or exception text.
    try:
        yield
    except (OSError, ValueError, KeyError, TypeError, UnicodeError, subprocess.SubprocessError):
        _fail(name)


def _aggregate(files):
    digest = hashlib.sha256()
    for name, fingerprint in sorted(files.items()):
        digest.update(json.dumps([name, fingerprint], sort_keys=True,
                                 separators=(',', ':')).encode('utf-8') + b'\n')
    return {'count': len(files), 'sha256': digest.hexdigest()}


def _version(value):
    if not isinstance(value, str) or not _VERSION.fullmatch(value) or value in {'.', '..'}:
        _fail()
    return value


def _directory(value):
    path = Path(value).absolute()
    if '..' in path.parts or any(p.is_symlink() for p in (path, *path.parents)):
        _fail()
    if not path.is_dir():
        _fail()
    return path


def _read(path, limit=MAX_FILE):
    """Never follow source symlinks, including intermediate components."""
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        _fail()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                _fail()
            data = stream.read(limit + 1)
        if len(data) > limit:
            _fail()
        return data
    except OSError:
        _fail()


def _fingerprint(path):
    data = _read(path)
    return {'sha256': hashlib.sha256(data).hexdigest(),
            'size': len(data), 'executable': bool(Path(path).stat().st_mode & 0o111)}


def _python(path):
    # Only these fixed HOME launchers may run, isolated and without site imports.
    path = Path(path)
    if path not in {runtime_config.mcp_root() / '.venv/bin/python',
                    runtime_config.seller_python()}:
        _fail()
    if not path.is_file() or not os.access(path, os.X_OK):
        _fail()
    binary = _fingerprint(path.resolve(strict=True))
    venv = _directory(path.parent.parent)
    config = _read(venv / 'pyvenv.cfg', 65536).decode('utf-8')
    fields = {}
    for line in config.splitlines():
        key, sep, value = line.partition('=')
        key = key.strip()
        if sep and key in {'version', 'version_info'}:
            if key in fields or not re.fullmatch(r'[0-9]+\.[0-9]+(?:\.[0-9]+)?', value.strip()):
                _fail()
            fields[key] = tuple(map(int, value.strip().split('.')))
    if not fields:
        _fail()
    completed = subprocess.run([str(path), '-IBS', '--version'],
                               capture_output=True, timeout=10, check=True,
                               env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, cwd='/')
    match = re.fullmatch(rb'Python ([0-9]+\.[0-9]+\.[0-9]+)\s*', completed.stdout)
    if not match:
        _fail()
    version = match[1].decode('ascii')
    actual = tuple(map(int, version.split('.')))
    if actual[:2] < (3, 12) or any(actual[:len(v)] != v for v in fields.values()):
        _fail()
    sites = sorted((venv / 'lib').glob('python*/site-packages'))
    if len(sites) != 1:
        _fail()
    site = _directory(sites[0])
    if site.parent.name != 'python' + '.'.join(map(str, actual[:2])):
        _fail()
    if path == runtime_config.mcp_root() / '.venv/bin/python':
        target = _read(site / '_editable_impl_ozon_mcp.pth', 65536).decode('utf-8')
        if target.strip() != str(runtime_config.mcp_root() / 'src'):
            _fail()
    distributions = {}
    files = {}
    # Metadata and installed Python/native dependency sources are fingerprinted.
    # Do not recurse into caches, user configuration or data directories.
    for dist in importlib.metadata.distributions(path=[str(site)]):
        name = re.sub(r'[-_.]+', '-', dist.metadata.get('Name', '')).lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', name) or name in distributions:
            _fail()
        distributions[name] = dist.version
    for pattern in ('*.py', '*.so', '*.pyd', '*.dylib', '*.pth', 'METADATA', 'RECORD', 'entry_points.txt'):
        for item in site.rglob(pattern):
            # Case-insensitive filesystems can match importlib/metadata as
            # METADATA. Reject links before skipping ordinary directories.
            if item.is_symlink():
                _fail()
            if item.is_dir():
                continue
            relative = item.relative_to(site)
            if '__pycache__' in relative.parts:
                continue
            if pattern in {'METADATA', 'RECORD', 'entry_points.txt'} and (
                    not item.parent.name.endswith('.dist-info') or item.name != pattern):
                continue
            if len(files) >= 10000:
                _fail()
            files[relative.as_posix()] = _fingerprint(item)
    if not distributions:
        _fail()
    return {'version': version, 'binary': binary,
            'config': hashlib.sha256(config.encode()).hexdigest(),
            'dependencies': dict(sorted(distributions.items())),
            'sources': _aggregate(files)}


def _mcp_sources(root):
    # Never enumerate the MCP root: sandbox grants only src and .venv.
    src = _directory(Path(root) / 'src')
    paths = list(src.rglob('*.py'))
    paths.extend((src / 'ozon_mcp/data').glob('*.json'))
    result = {}
    for path in sorted(paths):
        relative = path.relative_to(src)
        if any(part.startswith('.') or part == '__pycache__' for part in relative.parts):
            _fail()
        if len(result) >= MAX_FILES:
            _fail()
        result[relative.as_posix()] = _fingerprint(path)
    return _aggregate(result)


def _runtime():
    """Fixed actual-HOME integrations only; no Workspace source dependency."""
    home = Path.home()
    go = runtime_config.managed_data_bin()
    with _phase('go-runtime'):
        binary = _read(go)
        if not os.access(go, os.X_OK):
            _fail()
        # Go build identity is read locally, never invoked.
        versions = sorted(set(m.decode('ascii') for m in re.findall(
            rb'go1\.[0-9]+(?:\.[0-9]+)?', binary)))
        if not versions:
            _fail()
        go_build = _fingerprint(go)
    mcp = runtime_config.mcp_root() / '.venv/bin'
    with _phase('mcp-python'):
        python_mcp = _python(mcp / 'python')
    with _phase('mcp-sources'):
        launcher = _fingerprint(mcp / 'ozon-mcp')
        sources = _mcp_sources(runtime_config.mcp_root())
    with _phase('seller-python'):
        python_seller = _python(runtime_config.seller_python())
    return {'home': str(home), 'go': {'build': go_build, 'toolchains': versions},
            'python_mcp': python_mcp, 'mcp_launcher': launcher,
            'mcp_sources': sources, 'python_seller': python_seller}


def _pins(requirements, runtime):
    pins = {}
    for raw in _read(requirements, 65536).decode('utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_.-]*)==([A-Za-z0-9_.+!-]+)', line)
        if not match:
            _fail()
        name = re.sub(r'[-_.]+', '-', match[1]).lower()
        if name in pins:
            _fail()
        pins[name] = match[2]
    installed = runtime['python_seller']['dependencies']
    if not pins or any(installed.get(name) != version for name, version in pins.items()):
        _fail()


def _allowed(name):
    if name in CLI_FILES or name in {'deps/ops/' + p for p in OPS_FILES}:
        return True
    prefix = 'deps/seller/'
    if not name.startswith(prefix):
        return False
    leaf = name[len(prefix):]
    return leaf in {'requirements.txt', 'scripts/run.sh', *SELLER_ASSET_FILES} or bool(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*\.py', leaf))


def _inventory(directory):
    result = {}
    for item in directory.rglob('*'):
        if item.is_symlink():
            _fail()
        if item.is_dir():
            continue
        name = item.relative_to(directory).as_posix()
        if name == 'release.json':
            continue
        if not _allowed(name) or len(result) >= MAX_FILES:
            _fail()
        result[name] = _fingerprint(item)
    required = set(CLI_FILES) | {'deps/ops/' + p for p in OPS_FILES} | {
        'deps/seller/requirements.txt', 'deps/seller/scripts/run.sh', 'deps/seller/ozon.py'} | {
        'deps/seller/' + name for name in SELLER_ASSET_FILES}
    if not required <= result.keys():
        _fail()
    if not result['ozon']['executable'] or not result['deps/seller/scripts/run.sh']['executable']:
        _fail()
    return dict(sorted(result.items()))


def _manifest(directory):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _fail()
            result[key] = value
        return result
    try:
        data = json.loads(_read(directory / 'release.json', 8 * 1024 * 1024), object_pairs_hook=unique)
        if (not isinstance(data, dict) or set(data) != {'schema', 'version', 'files', 'runtime'}
                or type(data['schema']) is not int or data['schema'] != 1):
            _fail()
        _version(data['version'])
        if not isinstance(data['files'], dict) or not isinstance(data['runtime'], dict):
            _fail()
        return data
    except (ValueError, UnicodeError, RecursionError):
        _fail()


def verify_runtime(directory=None):
    """Return manifest on success; raise ReleaseError on any drift/missing file.

    With no argument, development imports return a development marker. Installed
    imports (releases parent OR a sibling manifest) fail closed, never fallback.
    Explicit directories always require a release manifest.
    """
    try:
        if directory is None:
            directory = Path(__file__).resolve().parent
            if directory.parent.name != 'releases' and not (directory / 'release.json').exists():
                return {'status': 'development'}
        with _phase('manifest'):
            directory = _directory(directory)
            manifest = _manifest(directory)
        if directory.parent.name == 'releases' and directory.name != manifest['version']:
            _fail()
        with _phase('inventory'):
            if _inventory(directory) != manifest['files']:
                _fail()
        runtime = _runtime()
        with _phase('runtime-drift'):
            if runtime != manifest['runtime']:
                _fail()
        with _phase('seller-pins'):
            _pins(directory / 'deps/seller/requirements.txt', runtime)
        return manifest
    except ReleaseError:
        raise
    except (OSError, ValueError, KeyError, TypeError, UnicodeError, subprocess.SubprocessError):
        _fail('runtime')


def _layout(root):
    root = _directory(root)
    releases = root / 'releases'
    if releases.is_symlink():
        _fail()
    releases.mkdir(exist_ok=True)
    _directory(releases)
    current = root / 'current'
    if current.exists() and not current.is_symlink():
        _fail()
    if current.is_symlink():
        target = os.readlink(current)
        parts = Path(target).parts
        if len(parts) != 2 or parts[0] != 'releases' or Path(target).is_absolute():
            _fail()
        _version(parts[1])
    return root, releases, current


def _switch(root, version):
    root, releases, current = _layout(root)
    version = _version(version)
    verify_runtime(releases / version)
    # Unique sibling link followed by one atomic rename. Never unlink current.
    with tempfile.TemporaryDirectory(prefix='.switch-', dir=root) as temporary:
        link = Path(temporary) / 'current'
        link.symlink_to('releases/' + version)
        os.replace(link, current)
    return releases / version


def install(root, version, source, ops, seller, *, activate=True):
    """Copy only explicitly allowlisted code; root must already exist.

    Sources are explicit directories, never discovered. Existing versions are
    immutable; failed staging is removed and never changes current.
    """
    stage = None
    try:
        version = _version(version)
        root, releases, _ = _layout(root)
        source, ops, seller = map(_directory, (source, ops, seller))
        destination = releases / version
        if destination.exists() or destination.is_symlink():
            _fail()
        stage = Path(tempfile.mkdtemp(prefix='.staging-', dir=releases))
        files = [(source / name, name) for name in CLI_FILES]
        files += [(ops / name, 'deps/ops/' + name) for name in OPS_FILES]
        seller_files = sorted(p.name for p in seller.glob('*.py') if re.fullmatch(
            r'[A-Za-z0-9_][A-Za-z0-9_.-]*\.py', p.name))
        files += [(seller / name, 'deps/seller/' + name) for name in
                  seller_files + ['requirements.txt', 'scripts/run.sh', *SELLER_ASSET_FILES]]
        with _phase('copy-files'):
            for original, relative in files:
                content = _read(original)
                target = stage / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                target.chmod(0o755 if original.stat().st_mode & 0o111 else 0o644)
        runtime = _runtime()
        with _phase('seller-pins'):
            _pins(stage / 'deps/seller/requirements.txt', runtime)
        manifest = {'schema': 1, 'version': version, 'files': _inventory(stage), 'runtime': runtime}
        (stage / 'release.json').write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n', encoding='utf-8')
        # Verify staging without interpreting its temporary directory as version.
        if _manifest(stage) != manifest or _inventory(stage) != manifest['files']:
            _fail()
        # Exclusive publication lock also prevents replacement of a concurrent
        # install of this version. A stale lock requires explicit operator review.
        lock = releases / ('.' + version + '.lock')
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.close(fd)
            if destination.exists() or destination.is_symlink():
                _fail()
            os.rename(stage, destination)
            stage = None
        finally:
            lock.unlink()
        if activate:
            _switch(root, version)
        return destination
    except ReleaseError:
        raise
    except (OSError, ValueError, KeyError, TypeError, UnicodeError, subprocess.SubprocessError):
        _fail('install')
    finally:
        if stage is not None:
            shutil.rmtree(stage)


def rollback(root, version):
    """Explicitly select a previous version, rechecking code and runtime first."""
    try:
        return _switch(root, version)
    except ReleaseError:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        _fail('rollback')


def list_releases(root):
    """Manifest summaries only; this is not a runtime readiness assertion."""
    try:
        _, releases, current = _layout(root)
        selected = Path(os.readlink(current)).name if current.is_symlink() else None
        result = []
        for directory in sorted(releases.iterdir()):
            if directory.name.startswith('.'):
                continue
            _version(directory.name)
            _directory(directory)
            manifest = _manifest(directory)
            if manifest['version'] != directory.name:
                _fail()
            result.append({'version': directory.name, 'current': directory.name == selected})
        return result
    except (OSError, ValueError, KeyError, TypeError):
        _fail()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('install')
    for name in ('root', 'version', 'source', 'ops', 'seller'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--no-activate', action='store_true')
    p = commands.add_parser('rollback')
    p.add_argument('--root', required=True)
    p.add_argument('--version', required=True)
    p = commands.add_parser('verify')
    p.add_argument('--directory', required=True)
    p = commands.add_parser('list')
    p.add_argument('--root', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'install':
            result = str(install(args.root, args.version, args.source, args.ops, args.seller,
                                 activate=not args.no_activate))
        elif args.command == 'rollback':
            result = str(rollback(args.root, args.version))
        elif args.command == 'verify':
            manifest = verify_runtime(args.directory)
            result = {'version': manifest['version'], 'status': 'ok'}
        else:
            result = list_releases(args.root)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except ReleaseError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
