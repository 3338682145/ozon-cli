"""Opt-in, bounded JSON presentation adapter. No transport or write permissions.

CLI calls run(main, argv_without_machine, stdin, stdout, stderr, environ).
Version 1 uses exit 0 only for complete results, 1 for incomplete/runtime
failures and 2 for usage errors. Raw data (including FBO pages) stays nested.
"""
from __future__ import annotations

from contextvars import ContextVar
import io
import json
import re
import time
import uuid

VERSION = 1
ACTIVE = ContextVar('machine.ACTIVE', default=False)
_FAILURE = ContextVar('machine.failure', default=None)


def report_failure(code):
    """Keep the first classification unless the write outcome is unknown."""
    if ACTIVE.get() and code == 'write_unknown':
        _FAILURE.set(code)
        return
    if ACTIVE.get() and _FAILURE.get() is None and code in {
            'mcp_launch_failed', 'mcp_timeout', 'mcp_disconnected', 'mcp_protocol_error',
            'mcp_certificate_error',
            'authentication_failed', 'permission_denied', 'contract_mismatch',
            'upstream_failed', 'pagination_incomplete', 'store_mismatch'}:
        _FAILURE.set(code)


MAX_OUTPUT = 16 * 1024 * 1024
_SWITCHES = {'--json', '--apply', '--all', '--full', '--allow-network',
             '--allow-browser', '--confirm-report-access', '--collect',
             '--contracts', '--text', '--candidate', '--help', '-h'}
_SECRET = re.compile(r'authorization|credential|password|secret|token|confirmation|apikey|clientid', re.I)
_APPLY = re.compile(r'\bAPPLY\s+\S+\s+\S+')


class _Capture(io.StringIO):
    def __init__(self):
        super().__init__()
        self.byte_count = 0
        self.history_codes = []

    def record_history_error(self, code):
        self.history_codes.append(code)

    def write(self, text):
        size = len(text.encode('utf-8'))
        if self.byte_count + size > MAX_OUTPUT:
            raise ValueError('Machine output limit')
        result = super().write(text)
        self.byte_count += size
        return result


def _arguments(argv):
    """Normalize only actual output controls, never option values or commands."""
    result, words = [], []
    seen = set()
    i = 0
    while i < len(argv):
        arg = argv[i]
        flag, sep, value = arg.partition('=')
        if flag in {'--machine', '--json', '--format'}:
            if flag in seen or flag == '--machine':
                raise ValueError()
            seen.add(flag)
            if flag == '--json':
                if sep:
                    raise ValueError()
            else:
                if not sep:
                    i += 1
                    if i >= len(argv):
                        raise ValueError()
                    value = argv[i]
                if value != 'json':
                    raise ValueError()
        else:
            result.append(arg)
            if arg.startswith('-'):
                if not sep and flag not in _SWITCHES:
                    i += 1
                    if i < len(argv):
                        result.append(argv[i])
            else:
                words.append(arg)
        i += 1
    # Most adapters already emit JSON to non-TTY streams, but doctor and help
    # have an explicit text default. Do not add unsupported flags to adapters.
    if (words[:1] in (['doctor'], ['help']) or not result
            or '--help' in result or '-h' in result):
        result.append('--json')
    return result


def _parse(text):
    def pairs(entries):
        out = {}
        for key, value in entries:
            if key in out:
                raise ValueError()
            out[key] = value
        return out

    def constant(_):
        raise ValueError()

    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


def _redact(data):
    # Collect sensitive field values first, so a repeated value in a message
    # cannot bypass key-based redaction. Never return captured stderr verbatim.
    secrets = set()

    def collect(value, depth=0):
        if depth > 48:
            raise ValueError()
        if isinstance(value, dict):
            for key, child in value.items():
                if _SECRET.search(re.sub('[^a-zA-Z]', '', key)):
                    if isinstance(child, str) and child:
                        secrets.add(child)
                collect(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                collect(child, depth + 1)

    collect(data)

    def clean(value):
        if isinstance(value, dict):
            return {clean(key): '[REDACTED]' if _SECRET.search(re.sub('[^a-zA-Z]', '', key))
                    else clean(child) for key, child in value.items()}
        if isinstance(value, list):
            return [clean(child) for child in value]
        if isinstance(value, str):
            value = _APPLY.sub('[REDACTED]', value)
            for secret in sorted(secrets, key=len, reverse=True):
                value = value.replace(secret, '[REDACTED]')
            return value
        return value

    return clean(data)


def _complete(data):
    if not isinstance(data, dict):
        return isinstance(data, list)
    if 'complete' in data and data['complete'] is not True:
        return False
    local_resolution = (data.get('complete') is True
                        and data.get('status') in {'resolved_not_applied', 'resolved_applied'})
    if (isinstance(data.get('status'), str) and data['status'].startswith('resolved_')
            and not local_resolution):
        return False
    if ((data.get('executed') is False and not local_resolution) or data.get('errors') or data.get('error')
            or data.get('isError') or data.get('partial') is True
            or data.get('ok') is False or data.get('success') is False):
        return False
    if (data.get('next_cursor') or data.get('has_next') is True
            or data.get('has_more') is True):
        return False
    if data.get('gap') or data.get('gaps') or data.get('missing_permissions'):
        return False
    status = data.get('status')
    if isinstance(status, str) and status.lower() in {
        'preview', 'partial', 'pending', 'unknown', 'rejected', 'blocked',
        'failed', 'error', 'uninitialized', 'not_collected', 'not_executed',
        'upstream_failed', 'incomplete', 'unavailable', 'dry_run', 'skipped', 'not_run',
        'no_data', 'sending',
    }:
        return False
    # Seller process completion alone does not prove coverage.
    if status == 'upstream_returned' and data.get('complete') is not True:
        return False
    # Raw API pagination/completion flags commonly live under result or meta.
    for key in ('result', 'meta', 'pagination', 'data', 'structuredContent'):
        child = data.get(key)
        if isinstance(child, dict) and not _complete(child):
            return False
    return True


def _raw_operation(args):
    words, switches = [], set()
    i = 0
    while i < len(args):
        arg = args[i]
        flag, sep, _ = arg.partition('=')
        if arg.startswith('-'):
            switches.add(flag)
            if not sep and flag not in _SWITCHES:
                i += 1
        else:
            words.append(arg)
        i += 1
    if words[:2] != ['api', 'call'] or len(words) != 3 or '--all' in switches:
        return None
    return words[2]


def _request_complete(args, data):
    """Keep raw FBS index rows intact, including the original errors key."""
    op = _raw_operation(args)
    if op is None:
        return _complete(data)
    import gateway
    if op == gateway.FBS_INDEX:
        return gateway.rating_page(data) and _complete({k: v for k, v in data.items() if k != 'errors'})
    if not _complete(data):
        return False
    import paging
    if op == 'ActionsAutoAddProductsListV2':
        # Offset lists have no next cursor. A total is required even for zero.
        return (isinstance(data, dict) and type(data.get('total')) is int
                and isinstance(data.get('products'), list)
                and len(data['products']) == data['total'])
    spec = paging._SPECS.get(op)
    if spec is None:
        return True
    position, collection = spec
    try:
        items, fields = paging._page(data, collection)
        total = paging._total(fields)
        if total is not None:
            # A raw page is not the whole collection if its count disagrees,
            # even when the server omitted or exhausted the continuation.
            return len(items) == total
        has_next = fields.get('has_next')
        if has_next is not None and type(has_next) is not bool:
            return False
        if has_next is False:
            return True
        if position != 'page':
            return fields.get(position) in (None, '')
        return True
    except (ValueError, TypeError):
        return False


def run(main, argv, stdin, stdout, stderr, environ):
    """Call the existing entry exactly once; emit one versioned JSON object.

    Captures are non-TTY. stdin and environment are passed unchanged: this
    adapter never reads confirmations, retries writes, or grants permission.
    stderr is intentionally not replayed, as it can contain confirmation text.
    """
    start = time.monotonic()
    request_id = uuid.uuid4().hex
    output, diagnostic = _Capture(), _Capture()
    data, errors, diagnostics = None, [], []
    code = 1
    try:
        try:
            args = _arguments(list(argv))
        except (ValueError, TypeError):
            code = 2
            errors = [{'code': 'usage_error', 'message': 'Machine mode requires non-conflicting JSON output options.'}]
        else:
            active_token = ACTIVE.set(True)
            token = _FAILURE.set(None)
            try:
                raw_code = main(args, stdin=stdin, stdout=output, stderr=diagnostic, environ=environ)
            finally:
                failure = _FAILURE.get()
                _FAILURE.reset(token)
                ACTIVE.reset(active_token)
            if type(raw_code) is not int or raw_code not in {0, 1, 2, 3, 4}:
                raise ValueError()
            code = 0 if raw_code == 0 else 2 if raw_code == 2 else 1
            if output.getvalue().strip():
                data = _parse(output.getvalue())
                if not isinstance(data, (dict, list)):
                    raise ValueError()
            elif code == 0:
                raise ValueError()
            if code == 0 and not _request_complete(args, data):
                code = 1
            history_error = next((item for item in diagnostic.history_codes if item != 'usage_error'), None)
            if history_error:
                code = 1
            if code:
                if failure and failure != 'store_mismatch':
                    code = 1
                reason = history_error or failure or ('usage_error' if code == 2 else 'incomplete_result')
                errors = [{'code': reason,
                           'message': 'Request rejected.' if code == 2 else 'No complete verified result is available.'}]
            if diagnostic.getvalue():
                diagnostics = [{'code': 'cli_diagnostic', 'message': 'CLI diagnostics withheld for safety.'}]
            data = _redact(data)
    except (Exception, KeyboardInterrupt):
        code, data = 1, None
        errors = [{'code': 'runtime_error', 'message': 'Request failed safely; no complete result is available.'}]
    envelope = {'version': VERSION, 'request_id': request_id,
                'duration_ms': max(0, round((time.monotonic() - start) * 1000)),
                'ok': code == 0, 'complete': code == 0,
                'exit_code': code, 'data': data, 'errors': errors,
                'diagnostics': diagnostics}
    try:
        stdout.write(json.dumps(envelope, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n')
        stdout.flush()
    except (OSError, ValueError):
        return 1
    return code
