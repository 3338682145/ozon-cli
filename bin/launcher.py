"""Thin, offline launcher additions around the core command registry."""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS_COMMANDS = frozenset({
    'order list', 'order export', 'finance transactions',
    'finance accruals', 'finance export', 'ops daily',
})
EXTRA_HELP = """
ozon 入口附加能力（不自动联网，无生产写入入口）:
  ozon fbo list|show|export ...  → order 对应动作 --scheme fbo
  order/fbo list|export、finance transactions|accruals|export、ops daily:
    --days N 含目标时区当日，默认 Europe/Moscow；可指定 --tz / --as-of。
    不可与 --from/--to、重复参数或输入行时间覆盖混用。
  ozon doctor [--contracts] [--mcp-root PATH]：离线依赖与 pin 检查。
  ozon doctor --tools --store S：显式单店 tools/list，仅列工具名。
  真实 Seller 查询仍须显式 --live seller；其他命令原样交 core。
"""


def _values(argv, name):
    result = []
    flag = '--' + name
    for index, token in enumerate(argv[2:], 2):
        if token == flag:
            if index + 1 >= len(argv) or argv[index + 1].startswith('--'):
                raise ValueError('launcher_option_value_required')
            result.append(argv[index + 1])
        elif token.startswith(flag + '='):
            result.append(token[len(flag) + 1:])
    return result


def _one(argv, name, default=None):
    values = _values(argv, name)
    if len(values) > 1:
        raise ValueError('launcher_duplicate_option')
    return values[0] if values else default


def _remove(argv, name):
    result, index = [], 0
    while index < len(argv):
        token = argv[index]
        if token == '--' + name:
            index += 2
        elif token.startswith('--' + name + '='):
            index += 1
        else:
            result.append(token)
            index += 1
    return result


def _check_input(argv, forbidden):
    filename = _one(argv, 'input')
    if filename is None:
        return
    from core.cli import read_rows
    for row in read_rows(filename):
        if {key.replace('-', '_') for key in row} & forbidden:
            raise ValueError('launcher_input_scope_override')


def expand(argv, *, now=None):
    """Only aliases and explicit --days alter argv; no implicit date defaults."""
    args = list(argv)
    if not args:
        return args
    fbo = args[0] == 'fbo'
    if fbo:
        if args == ['fbo', '--help']:
            return ['order', '--help']
        if len(args) < 2 or args[1] not in {'list', 'show', 'export'}:
            raise ValueError('launcher_unsupported_fbo_action')
        scheme = _one(args, 'scheme')
        if scheme is not None and scheme != 'fbo':
            raise ValueError('launcher_fbo_scheme_conflict')
        _check_input(args, {'scheme'})
        args[0] = 'order'
        if scheme is None:
            args.extend(['--scheme', 'fbo'])
    days = _one(args, 'days')
    if days is None:
        return args
    if ' '.join(args[:2]) not in DAYS_COMMANDS:
        raise ValueError('launcher_days_not_supported')
    if not re.fullmatch(r'[0-9]+', days) or len(days) > 7 or int(days) < 1:
        raise ValueError('launcher_days_positive_integer_required')
    if _values(args, 'from') or _values(args, 'to'):
        raise ValueError('launcher_days_explicit_window_conflict')
    tz_name = _one(args, 'tz', 'Europe/Moscow')
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError('launcher_invalid_timezone') from None
    current = datetime.now(timezone.utc) if now is None else now
    cutoff = _one(args, 'as-of')
    if cutoff is not None:
        try:
            if 'T' not in cutoff:
                raise ValueError()
            reference = datetime.fromisoformat(cutoff.replace('Z', '+00:00'))
            if reference.tzinfo is None or reference > current:
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError('launcher_invalid_or_future_as_of') from None
    else:
        reference = current
    last = reference.astimezone(zone).date()
    try:
        first = last - timedelta(days=int(days) - 1)
    except OverflowError:
        raise ValueError('launcher_days_out_of_range') from None
    _check_input(args, {'days', 'from', 'to', 'tz', 'as_of'})
    args = _remove(args, 'days')
    if not _values(args, 'tz'):
        args.extend(['--tz', tz_name])
    return args + ['--from', first.isoformat(), '--to', last.isoformat()]


def _hash_matches(path, expected):
    try:
        with path.open('rb') as stream:
            content = stream.read(16 * 1024 * 1024 + 1)
        return (len(content) <= 16 * 1024 * 1024
                and hashlib.sha256(content).hexdigest() == expected)
    except OSError:
        return False


def _path_check(value, *, directory=False):
    if not value:
        return {'configured': False, 'exists': False}
    path = Path(value)
    valid = path.is_absolute() and not path.is_symlink()
    try:
        exists = valid and (path.is_dir() if directory else path.is_file())
    except OSError:
        exists = False
    return {'configured': True, 'exists': bool(exists)}


def _contract_summary(result):
    # External audit detail may contain local locators. Expose counts, not prose.
    if (not isinstance(result, dict)
            or result.get('status') not in ('ok', 'partial', 'blocked')
            or not isinstance(result.get('checked'), (list, dict, int))
            or isinstance(result.get('checked'), bool)
            or not isinstance(result.get('issues'), list)):
        return {'status': 'blocked', 'checked': 0, 'issues': ['audit_invalid_result']}
    checked = result['checked']
    count = checked if isinstance(checked, int) else len(checked)
    if count < 0:
        return {'status': 'blocked', 'checked': 0, 'issues': ['audit_invalid_result']}
    issues = ['contract_issue'] * len(result['issues'])
    status = result['status']
    if issues and status == 'ok':
        status = 'partial'
    summary = {'status': status, 'checked': count, 'issues': issues}
    from .doctor_reports import details
    projected = details(result)
    if projected is not None:
        summary.update(projected)
        if any(check['status'] != 'ok' for check in projected['checks']) and status == 'ok':
            summary['status'] = 'partial'
    return summary


def _tools_doctor(argv):
    store, tools = None, False
    index = 1
    while index < len(argv):
        token = argv[index]
        if token == '--tools' and not tools:
            tools = True
        elif token == '--store' or token.startswith('--store='):
            if store is not None:
                raise ValueError('launcher_duplicate_option')
            if token == '--store':
                index += 1
                if index >= len(argv) or argv[index].startswith('--'):
                    raise ValueError('launcher_option_value_required')
                store = argv[index]
            else:
                store = token.split('=', 1)[1]
            if (not store.strip() or store.startswith('--')
                    or any(ord(c) < 32 or ord(c) == 127 for c in store)):
                raise ValueError('launcher_invalid_store')
        else:
            raise ValueError('launcher_doctor_unknown_option')
        index += 1
    if not tools or store is None:
        raise ValueError('launcher_tools_store_required')
    try:
        from readonly_mcp.tools_catalog import inventory
        result = inventory(store)
        if not isinstance(result, dict) or result.get('status') not in ('ok', 'partial', 'blocked'):
            raise ValueError('invalid_inventory')
        return result
    except Exception:
        return {'status': 'blocked', 'tools': [], 'count': 0, 'pages': 0,
                'missing_reasons': ['tools_inventory_unavailable_or_failed'],
                'source': 'mcp_tools_list'}


def doctor(argv):
    if any(token == '--tools' or token.startswith('--tools=') for token in argv[1:]):
        return _tools_doctor(argv)
    contracts, root_override = False, None
    index = 1
    while index < len(argv):
        token = argv[index]
        if token == '--contracts' and not contracts:
            contracts = True
        elif token == '--mcp-root' or token.startswith('--mcp-root='):
            if root_override is not None:
                raise ValueError('launcher_duplicate_option')
            if token == '--mcp-root':
                index += 1
                if index >= len(argv) or argv[index].startswith('--'):
                    raise ValueError('launcher_option_value_required')
                root_override = argv[index]
            else:
                root_override = token.split('=', 1)[1]
            if not root_override or '\x00' in root_override:
                raise ValueError('launcher_invalid_mcp_root')
        else:
            raise ValueError('launcher_doctor_unknown_option')
        index += 1
    if root_override is not None and not contracts:
        raise ValueError('launcher_mcp_root_requires_contracts')
    try:
        from ozon_runtime import get_path
    except ImportError:
        return {'status': 'partial', 'dependencies': {},
                'missing_reasons': ['runtime_unavailable'], 'network_requests': 0}
    dependencies = {}
    for name in ('core', 'ozon_runtime', 'readonly_mcp', 'history_reads',
                 'catalog_reads', 'trade_reads', 'order_reads', 'finance_reads', 'ad_reads'):
        try:
            dependencies[name] = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError, AttributeError):
            dependencies[name] = False
    checks = {}
    try:
        history = importlib.import_module('history_reads.reader')
    except ImportError:
        history = None
    script = get_path('OZON_DATA_SCRIPT', default=str(history.SCRIPT) if history else None)
    checks['data_script'] = _path_check(script)
    checks['data_script']['pin_compatible'] = bool(
        history and checks['data_script']['exists']
        and _hash_matches(Path(script), history.SCRIPT_SHA256))
    checks['data_home'] = _path_check(get_path('OZON_DATA_HOME'), directory=True)
    checks['mcp_binary'] = _path_check(get_path('OZON_CLI_MCP_BIN'))
    profit_file = get_path('OZON_FINANCE_PROFIT_FILE')
    checks['profit_engine'] = _path_check(profit_file)
    agent_root = get_path('OZON_AGENT_ROOT')
    checks['quote_engine'] = _path_check(agent_root, directory=True)
    for label, module_name in (('profit_engine', 'finance.local_profit'),
                               ('quote_engine', 'finance.local_quote')):
        check = checks[label]
        check['pin_compatible'] = False
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        if check['exists']:
            if label == 'profit_engine':
                check['pin_compatible'] = _hash_matches(Path(profit_file), module.ENGINE_SHA256)
            else:
                check['pin_compatible'] = all(
                    _hash_matches(Path(agent_root) / relative, expected)
                    for relative, expected in module.PINS.items())
    credentials = {'seller_configured': bool(os.environ.get('OZON_CLIENT_ID'))
                   and bool(os.environ.get('OZON_API_KEY')),
                   'store_binding_configured': bool(os.environ.get('OZON_CLI_STORE')),
                   'performance_configured': bool(os.environ.get('OZON_PERFORMANCE_CLIENT_ID'))
                   and bool(os.environ.get('OZON_PERFORMANCE_CLIENT_SECRET'))}
    complete = (all(dependencies.values()) and credentials['seller_configured']
                and all(check['exists'] and check.get('pin_compatible', True)
                        for check in checks.values()))
    result = {'status': 'ok' if complete else 'partial', 'dependencies': dependencies,
              'checks': checks, 'credentials': credentials,
              'network_requests': 0, 'engines_executed': False,
              'platform_verified': False}
    if contracts:
        root = root_override if root_override is not None else get_path(
            'OZON_CLI_MCP_ROOT', default=str(Path.home() / 'work' / 'ozon-mcp'))
        if not isinstance(root, str) or not root or '\x00' in root:
            raise ValueError('launcher_invalid_mcp_root')
        try:
            audit = importlib.import_module('readonly_mcp.contract').audit
            result['contracts'] = _contract_summary(audit(root))
        except Exception:
            result['contracts'] = {'status': 'blocked', 'checked': 0,
                                   'issues': ['audit_unavailable_or_failed']}
        if result['contracts']['status'] != 'ok':
            result['status'] = 'partial'
    return result


def main(argv=None, *, stdout=None, stderr=None):
    sys.dont_write_bytecode = True
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args and args[0] == 'doctor':
            if args == ['doctor', '--help']:
                stdout.write(EXTRA_HELP)
                return 0
            result = doctor(args)
            stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + '\n')
            if '--tools' in args:
                return {'ok': 0, 'partial': 4, 'blocked': 3}[result['status']]
            return 0 if result['status'] == 'ok' else 4
        rewritten = expand(args)
        from core.cli import main as core_main
        code = core_main(rewritten, stdout=stdout, stderr=stderr)
        if '--help' in args or args in ([], ['help']):
            stdout.write(EXTRA_HELP)
        return code
    except (ValueError, OSError, UnicodeError):
        stderr.write('入口参数或离线配置无效；未执行业务。\n')
        stdout.write(json.dumps({'status': 'failed', 'error_type': 'parameter_error',
                                 'items': []}, ensure_ascii=False) + '\n')
        return 2
