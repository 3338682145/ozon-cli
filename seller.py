"""Allowlisted, opt-in adapter to the installed ozon-seller skill.

No import-time I/O, installation, authorization, or subprocess execution.
"""
from contextlib import closing
from datetime import datetime
import importlib.metadata
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import sqlite3
import stat

import windows

_WINDOW = '--days N | --complete-days N | --from DATE --to DATE [--as-of RFC3339]'
COMMANDS = {
    'market search': '--query Q [--pages N] [--allow-network]',
    'market detail': '--sku S [--allow-network]',
    'market offers': '--sku S [--allow-network]',
    'market reviews': '--sku S [--allow-network]',
    'market qa': '--sku S [--allow-network]',
    'market analysis': '--store STORE --category ID [--allow-network]',
    'market keywords': '--store STORE --query Q [--pages N] [--allow-network]',
    'market wts': '--store STORE --query Q [--pages N] [--allow-network --allow-browser]',
    'analytics funnel': '--store STORE --confirm-report-access [' + _WINDOW + '] [--allow-network] [--allow-browser (requires --allow-network) [--tab https://seller.ozon.ru/app/analytics/graphs]]',
    'analytics search': '--store STORE [' + _WINDOW + '] [--allow-network] [--allow-browser (requires --allow-network) [--tab https://seller.ozon.ru/app/analytics/graphs]]',
    'analytics keywords': '--store STORE --sku S (--collect | --snapshot FILE) [' + _WINDOW + '] [--allow-network] [--allow-browser (collect only; requires --allow-network) [--tab https://seller.ozon.ru/app/analytics/graphs]]',
}
_FLAGS = {'--allow-network', '--allow-browser', '--confirm-report-access', '--collect'}
_DATES = {'--days', '--complete-days', '--from', '--to', '--tz', '--as-of'}
_ALLOWED = {
    'market search': {'--query', '--pages'},
    'market detail': {'--sku'}, 'market offers': {'--sku'},
    'market reviews': {'--sku'}, 'market qa': {'--sku'},
    'market analysis': {'--store', '--category'},
    'market keywords': {'--store', '--query', '--pages'},
    'market wts': {'--store', '--query', '--pages', '--allow-browser'},
    'analytics funnel': {'--store', '--confirm-report-access'} | _DATES,
    'analytics search': {'--store'} | _DATES,
    'analytics keywords': {'--store', '--sku', '--collect', '--snapshot'} | _DATES,
}


_BRIDGE_TAB = 'https://seller.ozon.ru/app/analytics/graphs'


def _parse(command, argv):
    allowed = _ALLOWED[command] | {'--allow-network'}
    if command.startswith('analytics '):
        allowed |= {'--allow-browser', '--tab'}
    result = {}
    i = 0
    while i < len(argv):
        key = argv[i]
        if key not in allowed or key in result:
            raise ValueError('Invalid, duplicate, or inapplicable option')
        if key in _FLAGS:
            result[key] = True
            i += 1
        else:
            if i + 1 >= len(argv):
                raise ValueError('Missing option value')
            value = argv[i + 1]
            if (not isinstance(value, str) or not value or value.startswith('-')
                    or len(value) > 512 or any(ord(c) < 32 for c in value)):
                raise ValueError('Invalid option value')
            result[key] = value
            i += 2
    return result


def _required(opts, name):
    if name not in opts:
        raise ValueError('Missing required option: ' + name)
    return opts[name]


def _number(value, maximum=None):
    if not re.fullmatch(r'[1-9][0-9]{0,19}', str(value)):
        raise ValueError('Expected positive numeric identifier or bound')
    if maximum is not None and int(value) > maximum:
        raise ValueError('Page bound exceeds 20')
    return str(value)


def _identity(opts, environ):
    # Resolution is owned by the shared store module, never by caller account IDs.
    import stores
    store = _required(opts, '--store')
    if environ.get('OZON_CLI_STORE') != store:
        raise ValueError('Explicit store must match OZON_CLI_STORE')
    resolved = stores.resolve(store, environ)
    if not isinstance(resolved, dict):
        raise ValueError('Invalid store resolution')
    if resolved.get('store') != store or resolved.get('host') not in ('ru', 'lotmi'):
        raise ValueError('Invalid store binding or unsupported host')
    account = resolved.get('account')
    if not isinstance(account, str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}', account):
        raise ValueError('Invalid configured account')
    return account, _number(resolved.get('shop_id')), resolved['host']


def _plan(command, opts, environ):
    args = []
    span = None
    bridge = command.startswith('analytics ') and opts.get('--allow-browser')
    if '--tab' in opts and (not bridge or opts['--tab'] != _BRIDGE_TAB):
        raise ValueError('Invalid bridge tab')
    if bridge and '--snapshot' in opts:
        raise ValueError('Bridge cannot use snapshots')
    if command.startswith('analytics '):
        if '--as-of' in opts and not (command == 'analytics keywords' and '--snapshot' in opts
                                           and '--collect' not in opts):
            raise ValueError('Online reports cannot establish historical observation time')
        account, shop, host = _identity(opts, environ)
        if bridge and host != 'ru':
            raise ValueError('Bridge requires ru binding')
        kind = command.split()[1]
        dateopts = {key[2:].replace('-', '_'): value for key, value in opts.items() if key in _DATES}
        if kind in ('search', 'keywords'):
            if dateopts.get('tz', 'Asia/Shanghai') != 'Asia/Shanghai':
                raise ValueError('Search and keyword reports require Asia/Shanghai')
            dateopts['tz'] = 'Asia/Shanghai'
            if not any(key in dateopts for key in ('days', 'complete_days', 'from', 'to')):
                dateopts['complete_days'] = 7
        span = windows.window(dateopts)
        args = ['--account', account, '--host', host]
        if kind == 'funnel':
            if not opts.get('--confirm-report-access'):
                raise ValueError('Explicit --confirm-report-access required')
            args += ['seller-funnel', '--confirm-report-access']
        elif kind == 'search':
            args += ['seller-search']
        else:
            if bool(opts.get('--collect')) == bool(opts.get('--snapshot')):
                raise ValueError('Choose exactly one of --collect or --snapshot')
            args += ['sku-keywords', _number(_required(opts, '--sku'))]
            if opts.get('--collect'):
                args += ['--collect']
            else:
                snapshot = _snapshot(opts['--snapshot'])
                args += ['--snapshot', str(snapshot)]
        args += ['--shop-id', shop, '--from', span['from'], '--to', span['to']]
        if bridge:
            args += ['--via', 'bridge']
            if '--tab' in opts:
                args += ['--tab', _BRIDGE_TAB]
    else:
        kind = command.split()[1]
        pages = _number(opts.get('--pages', '1'), 20)
        if kind == 'search':
            args = ['search', _required(opts, '--query'), '--evidence', '--page', '1', '--pages', pages, '--via', 'http']
        elif kind in ('detail', 'offers'):
            args = ['detail', _number(_required(opts, '--sku')), '--evidence']
            if kind == 'offers':
                args += ['--offers']
            args += ['--via', 'http']
        elif kind in ('reviews', 'qa'):
            args = [kind, '--sku', _number(_required(opts, '--sku')), '--via', 'http']
        else:
            account, _, host = _identity(opts, environ)
            if kind == 'analysis':
                args = ['--account', account, '--host', host, 'market', '--category', _number(_required(opts, '--category')), '--period', '28d']
            elif kind == 'keywords':
                args = ['--account', account, '--host', host, 'task', 'keywords', '--text',
                        _required(opts, '--query'), '--pages', pages]
            else:
                args = ['wts', '--account', account, '--host', 'ozon' if host == 'ru' else host,
                        '--keyword', _required(opts, '--query'), '--pages', pages]
    return args, span


def _snapshot(value):
    path = Path(value).absolute()
    # No devices, symlinks, hidden authorization directories, or ambiguous paths.
    if '..' in path.parts or any(p.startswith('.') for p in path.parts):
        raise ValueError('Unsafe snapshot path')
    if path.suffix.lower() != '.json' or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('Unsafe snapshot path')
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_OUTPUT:
        raise ValueError('Snapshot file is unavailable')
    return path


def _paths():
    home = Path.home()
    package = Path(__file__).resolve().parent
    # Installed releases must never fall back to a mutable home skill, even
    # when bundled files are missing. Readiness checks reject that case.
    if package.parent.name == 'releases' or (package / 'release.json').exists():
        root = package / 'deps/seller'
    else:
        root = home / '.agents/skills/ozon-seller'
    return root / 'scripts/run.sh', home / '.ozon-seller/venv/bin/python', root / 'requirements.txt'


def _ready(python, requirements):
    """Inspect installed metadata without running Python, pip, or the launcher.

    Only simple exact pins are accepted. Unsupported requirement syntax fails
    closed; installing or resolving dependencies is deliberately not our job.
    """
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError('Skill environment is not ready; installation is prohibited')
    pins = {}
    for raw in requirements.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_.-]*)==([A-Za-z0-9_.+!-]+)', line)
        if not match:
            raise ValueError('Requirements must contain exact dependency pins only')
        name = re.sub(r'[-_.]+', '-', match[1]).lower()
        if name in pins:
            raise ValueError('Duplicate dependency pin')
        pins[name] = match[2]
    if not pins:
        raise ValueError('Missing exact dependency pins')
    venv = python.parent.parent
    locations = list((venv / 'lib').glob('python*/site-packages'))
    installed = {}
    for distribution in importlib.metadata.distributions(path=[str(p) for p in locations]):
        name = re.sub(r'[-_.]+', '-', distribution.metadata.get('Name', '')).lower()
        installed.setdefault(name, []).append(distribution.version)
    if any(installed.get(name) != [version] for name, version in pins.items()):
        raise ValueError('Exact skill dependencies are not ready; installation is prohibited')


def _emit(stream, value):
    stream.write(json.dumps(value, ensure_ascii=False) + '\n')


_MAX_OUTPUT = 1024 * 1024


_ENVELOPE = {
    'status', 'query', 'items', 'pages', 'sku', 'detail', 'offers', 'category',
    'periods', 'coverage', 'rows', 'totals', 'complete', 'partial',
    'page', 'total', 'total_pages', 'has_more', 'next_page', 'count',
    'keyword', 'searchSkus', 'observed_at',
    # Upstream report semantics are evidence, not locally inferred defaults.
    # Preserve their structure through the same recursive privacy filter as rows.
    'time_zone', 'time_zone_note', 'totals_scope', 'row_scope',
    'search_attribution', 'ranking',
}
_STATUS = {'complete', 'complete_empty', 'partial', 'ok', 'success',
           'error', 'failed', 'failure', 'incomplete'}


def _clean(value):
    """Preserve business rows, stripping private/diagnostic keys recursively."""
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            words = re.sub(r'([a-z])([A-Z])', r'\1_\2', key).lower()
            parts = set(re.split(r'[^a-z0-9]+', words))
            if parts & {'token', 'secret', 'password', 'passwd', 'authorization', 'auth',
                        'cookie', 'cookies', 'credential', 'credentials', 'session',
                        'stderr', 'stdout', 'log', 'logs', 'error', 'errors', 'traceback',
                        'debug', 'raw', 'author', 'email', 'phone', 'private',
                        'bearer', 'headers'}:
                continue
            compact = re.sub(r'[^a-z0-9]', '', words)
            if (words in {'headers', 'request', 'response', 'message'}
                    or any(term in compact for term in
                           ('apikey', 'clientid', 'clientsecret', 'accesstoken',
                            'refreshtoken', 'sessionid', 'authorization', 'password'))):
                continue
            result[key] = _clean(item)
        return result
    return value


def _bridge_clean(value, identities=()):
    """Filter exact identity fields; redact only untrusted narrative text."""
    private = {'account', 'accountid', 'accountname', 'shop', 'shopid', 'shopname',
               'store', 'storeid', 'storename', 'seller', 'sellerid', 'sellername',
               'session', 'sessionid', 'url', 'tab', 'tabid',
               'company', 'companyid', 'companyname'}
    text_fields = {'text', 'description', 'note', 'timenote', 'timezoneNote'.lower()}

    def visit(item, field=''):
        if isinstance(item, list):
            return [visit(row, field) for row in item]
        if isinstance(item, dict):
            return {key: visit(row, re.sub(r'[^a-z0-9]', '', key.lower()))
                    for key, row in item.items()
                    if re.sub(r'[^a-z0-9]', '', key.lower()) not in private}
        if isinstance(item, str) and field in text_fields:
            item = re.sub(r'https?://[^\s<>"\']+', '[redacted]', item)
            for identity in identities:
                if identity:
                    item = re.sub(r'(?<!\w)' + re.escape(str(identity)) + r'(?!\w)',
                                  '[redacted]', item)
            item = re.sub(r'(?i)(bearer\s+|(?:token|password|cookie|session|api[_-]?key)\s*[=:]\s*)\S+',
                          '[redacted]', item)
        return item

    result = visit(_clean(value))
    # Only the top-level, allowlisted category may survive diagnostic filtering.
    category = value.get('error_code') if isinstance(value, dict) else None
    if isinstance(category, str) and category in _SAFE_ERRORS:
        result['error_code'] = category
    return result


_SAFE_ERRORS = {'scope_mismatch', 'transport_unavailable', 'invalid_response',
                'authentication_required', 'permission_denied'}


def _managed_output(path, bridge=False):
    with path.open('rb') as stream:
        raw = stream.read(_MAX_OUTPUT + 1)
    if len(raw) > _MAX_OUTPUT:
        raise ValueError('Upstream output exceeds limit')
    value = json.loads(raw)
    if isinstance(value, list):
        return {'data': _clean(value)}
    if not isinstance(value, dict):
        raise ValueError('Upstream did not return a managed result')
    data = _clean({key: item for key, item in value.items() if key in _ENVELOPE})
    if 'status' in data and (not isinstance(data['status'], str) or data['status'] not in _STATUS):
        del data['status']
    failed = (bool(value.get('error') or value.get('errors')) or value.get('success') is False
              or value.get('ok') is False or value.get('status') in ('error', 'failed', 'failure'))
    category = value.get('error_code', value.get('error'))
    if isinstance(category, dict):
        category = category.get('code')
    category = category if isinstance(category, str) and category in _SAFE_ERRORS else None
    if bridge:
        for key in ('failure_status', 'status'):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate in _SAFE_ERRORS:
                category = category or candidate
                failed = True
    if not data and failed and not (bridge and category):
        raise ValueError('Upstream did not return business evidence')
    markers = {key: value[key] for key in ('complete', 'partial')
               if type(value.get(key)) is bool}
    coverage = value.get('coverage')
    if value.get('status') in ('complete', 'complete_empty') and isinstance(coverage, dict):
        if type(coverage.get('complete')) is bool:
            markers['complete'] = coverage['complete']
    if markers.get('complete') is True and markers.get('partial') is True:
        raise ValueError('Inconsistent upstream completion')
    if value.get('fetch_failed'):
        markers.update(complete=False, partial=True)
    if failed or value.get('status') in ('partial', 'incomplete'):
        markers.update(complete=False, partial=True)
    if markers.get('complete') is False or markers.get('partial') is True:
        markers.update(complete=False, partial=True, gap='upstream_incomplete')
    if value.get('fetch_failed'):
        markers['gap'] = 'upstream_missing_pages'
    if bridge and category:
        markers['error_code'] = category
    return {'data': data, **markers}


def _qa_rows(path, sku):
    # Only this invocation's disposable database, never the upstream default DB.
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as connection:
            connection.execute('PRAGMA query_only=ON')
            rows = connection.execute(
                'SELECT sku, date, text, answers_n FROM fe_qa WHERE CAST(sku AS TEXT) = ?',
                (sku,)).fetchall()
        return [dict(zip(('sku', 'date', 'text', 'answers_n'), row)) for row in rows]
    except sqlite3.Error:
        return None


def _execute(command, args, launcher, python, child_env):
    # Every invocation has a disposable working directory. Output-producing
    # commands must never fall back to application DB/output defaults.
    with tempfile.TemporaryDirectory(prefix='ozon-cli-seller-') as directory:
        root = Path(directory)
        output = root / 'result.json'
        actual = list(args)
        file_output = command in {'market analysis', 'market keywords', 'market wts',
                                  'market reviews', 'market qa'}
        if file_output:
            actual += ['--out', str(output)]
        if command in ('market reviews', 'market qa'):
            actual += ['--db', str(root / 'scratch.sqlite')]
            if command == 'market reviews':
                actual += ['--json']
        if command == 'market keywords':
            account = args[args.index('--account') + 1]
            source = Path(child_env['HOME']) / '.ozon-seller/sessions' / (account + '.json')
            if not source.is_file():
                raise ValueError('Mapped authorization snapshot unavailable')
            home = root / 'home'
            sessions = home / '.ozon-seller/sessions'
            sessions.mkdir(parents=True)
            # Link only the mapped account; never read or copy authentication.
            (sessions / (account + '.json')).symlink_to(source)
            child_env['HOME'] = str(home)
        # Keep log/error streams private and disposable. No pipe-sized output
        # allocation, and no upstream stderr is returned even on failure.
        with (root / 'stdout.json').open('wb') as captured:
            completed = subprocess.run([str(launcher)] + actual,
                                       stdin=subprocess.DEVNULL, stdout=captured,
                                       stderr=subprocess.DEVNULL, env=child_env,
                                       cwd=str(root), timeout=120, check=False)
        target = output if file_output else root / 'stdout.json'
        try:
            evidence = _managed_output(target, bridge=command in {
                'analytics search', 'analytics funnel', 'analytics keywords'} and
                '--via' in args and args[args.index('--via') + 1] == 'bridge')
        except (ValueError, OSError, RecursionError):
            if not completed.returncode and command != 'market qa':
                raise
            evidence = {}
        if command == 'market qa':
            rows = _qa_rows(root / 'scratch.sqlite', args[args.index('--sku') + 1])
            # Upstream's QA file is a summary, not question evidence.
            evidence['data'] = rows if rows is not None else []
            if not rows:
                evidence.update(complete=False, partial=True, gap='qa_rows_unavailable')
        code = completed.returncode
        if code:
            evidence.update(complete=False, partial=True, gap='upstream_nonzero')
        elif evidence.get('partial') or evidence.get('complete') is False:
            code = 1
        # CLI contract: 0 success, 1 partial/runtime failure, 2 usage rejection.
        return (1 if code else 0), evidence


def _timestamp(value):
    match = re.fullmatch(
        r'[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]'
        r'(?:\.(?P<fraction>[0-9]+))?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])',
        value) if isinstance(value, str) else None
    if match is None:
        raise ValueError('A timezone-aware observation timestamp is required')
    # fromisoformat silently truncates sub-microsecond digits; never round a
    # later observation down to the cutoff. Extra zeroes are lossless.
    if any(digit != '0' for digit in (match['fraction'] or '')[6:]):
        raise ValueError('Observation timestamp exceeds microsecond precision')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.utcoffset() is None:
        raise ValueError('A timezone-aware observation timestamp is required')
    return parsed


def run(command, argv, stdin, stdout, stderr, environ):
    if command not in COMMANDS:
        _emit(stderr, {'error': 'Unsupported seller command', 'executed': False})
        return 2
    if argv in (['--help'], ['-h']):
        _emit(stdout, {'command': command, 'arguments': COMMANDS[command], 'executed': False})
        return 0
    executed = False
    try:
        opts = _parse(command, argv)
        args, span = _plan(command, opts, environ)
        launcher, python, requirements = _paths()
        result = {'source': 'ozon-seller', 'command': command,
                  'argv': ['ozon-seller'] + command.split(), 'window': span,
                  'target': {key[2:]: opts[key] for key in
                             ('--query', '--sku', '--category', '--pages', '--store') if key in opts},
                  'complete': False, 'executed': False, 'status': 'preview'}
        offline_snapshot = command == 'analytics keywords' and '--snapshot' in opts
        required = ['--allow-network']
        if command == 'market wts':
            required.append('--allow-browser')
            result['required_permissions'] = required
        missing = [flag for flag in required if not opts.get(flag)]
        bridge = command.startswith('analytics ') and opts.get('--allow-browser')
        identities = ()
        if bridge:
            identities = (args[args.index('--account') + 1],
                          args[args.index('--shop-id') + 1], opts['--store'])
            result = _bridge_clean(result, identities)
        if missing and not offline_snapshot:
            result['missing_permissions'] = missing
            _emit(stdout, result)
            return 0
        _ready(python, requirements)
        if not launcher.is_file():
            raise ValueError('Skill launcher is unavailable')
        # Do not copy the invoking environment: no API keys, tokens, proxy or
        # browser-authorization switches are inherited.
        child_env = {'HOME': str(Path.home()), 'PATH': '/usr/bin:/bin',
                     'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
                     'PYTHONNOUSERSITE': '1', 'PIP_NO_INDEX': '1',
                     'PIP_DISABLE_PIP_VERSION_CHECK': '1',
                     'OZON_SELLER_VENV': str(Path(python).parent.parent)}
        executed = True
        code, markers = _execute(command, args, launcher, python, child_env)
        if offline_snapshot and '--as-of' in opts:
            data = markers.get('data')
            observed = data.get('observed_at') if isinstance(data, dict) else None
            if _timestamp(observed) > _timestamp(opts['--as-of']):
                raise ValueError('Snapshot observation is after the cutoff')
        result.update(executed=True, status='upstream_failed' if code else 'upstream_returned',
                      returncode=code)
        result.update(markers)
        if 'complete' not in markers and 'gap' not in markers:
            result['gap'] = 'upstream_coverage_unverified'
        # No assertion of complete pagination or business success is inferred.
        _emit(stdout, _bridge_clean(result, identities) if bridge else result)
        return code
    except (ValueError, OSError, ImportError, RecursionError, subprocess.SubprocessError):
        _emit(stderr, {'error': 'Seller request rejected or upstream unavailable; check options, store binding and preinstalled exact dependencies',
                       'executed': executed, 'complete': False})
        return 2 if not executed else 1
