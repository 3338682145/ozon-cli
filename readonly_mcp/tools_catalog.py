"""Explicit single-store doctor inventory for legacy scripts 245/246.

Only tools/list is used, inside the adapter's initialized session. This module
registers no command and performs no work on import. Names are discovery data,
not permission to invoke tools. Tests are synthetic; live behavior is unverified.
"""
from __future__ import annotations

import re

import readonly_mcp as _adapter

_MAX_PAGES = 32
_MAX_PAGE_TOOLS = 1000
_MAX_CURSOR = 1024
_NAME = re.compile(r'ozon_[A-Za-z0-9_]+', re.ASCII)


def inventory(store: str) -> dict:
    """Enumerate names only; caller must explicitly select doctor --tools.

    pages counts structurally accepted tool-list pages, including empty pages.
    Any omission makes the result partial (or blocked before an accepted page).
    Transport and server text, cursors, schemas and descriptions never escape.
    """
    names = set()
    reasons = []
    pages = 0

    def missing(reason):
        if reason not in reasons:
            reasons.append(reason)

    def result():
        tools = sorted(names)
        return {'status': ('partial' if pages else 'blocked') if reasons else 'ok',
                'tools': tools, 'count': len(tools), 'pages': pages,
                'missing_reasons': reasons, 'source': 'mcp_tools_list'}

    try:
        _adapter._identity(store)
    except _adapter.AdapterError as exc:
        reason = str(exc)
        missing(reason if reason in {'store_mismatch', 'credentials_missing'}
                else 'identity_check_failed')
        return result()
    except Exception:
        missing('identity_check_failed')
        return result()

    try:
        with _adapter._TRANSPORT_FACTORY() as transport:
            params = {}
            cursors = set()
            for _ in range(_MAX_PAGES):
                page = transport.rpc('tools/list', params)
                if not isinstance(page, dict) or not isinstance(page.get('tools'), list):
                    missing('invalid_tools_page')
                    break
                entries = page['tools']
                if len(entries) > _MAX_PAGE_TOOLS:
                    missing('tools_page_limit_exceeded')
                    break
                pages += 1
                for entry in entries:
                    name = entry.get('name') if isinstance(entry, dict) else None
                    if (not isinstance(name, str) or len(name) > 128
                            or _NAME.fullmatch(name) is None):
                        missing('invalid_tool_name')
                        continue
                    if name in names:
                        missing('duplicate_tool_name')
                    names.add(name)
                cursor = page.get('nextCursor')
                if cursor is None:
                    break
                if (not isinstance(cursor, str) or not cursor
                        or len(cursor) > _MAX_CURSOR
                        or any(ord(c) < 32 or ord(c) == 127 for c in cursor)):
                    missing('invalid_next_cursor')
                    break
                if cursor in cursors:
                    missing('repeated_next_cursor')
                    break
                if pages == _MAX_PAGES:
                    missing('tools_page_limit_exceeded')
                    break
                cursors.add(cursor)
                params = {'cursor': cursor}
    except Exception:
        missing('mcp_tools_list_failed')
    return result()
