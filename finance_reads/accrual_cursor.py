"""Versioned continuation state, not authorization. No secrets or persistence."""
import base64
import hashlib
import json
import re
from datetime import date


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


def digest(value):
    return hashlib.sha256(_json(value)).hexdigest()


def context(opts, store, limit, max_pages):
    # Presentation and invocation labels do not change the source query. All
    # business parameters (including future filters) do, by default.
    ignored = {'cursor', 'row_id', 'out', 'format', 'state_dir', 'input'}
    query = {k: v for k, v in opts.items() if k not in ignored}
    query.update(store=store, limit=str(limit), max_pages=str(max_pages),
                 tz=opts.get('tz') or 'Europe/Moscow')
    return digest(query)


def encode(binding, day, last_id='', offset=0, page_digest=None):
    state = {'v': 1, 'query': binding, 'date': day, 'last_id': last_id,
             'offset': offset, 'page': page_digest}
    body = _json(state)
    # Checksum detects damage only. Caller still validates identity, bounds,
    # approved read routing and the re-fetched page; token grants no access.
    return 'ac1.' + base64.urlsafe_b64encode(body).decode('ascii').rstrip('=') + '.' + hashlib.sha256(body).hexdigest()


def decode(token, binding, first, last):
    try:
        if not isinstance(token, str) or len(token) > 65536:
            raise ValueError()
        prefix, body, check = token.split('.')
        if prefix != 'ac1' or not re.fullmatch(r'[A-Za-z0-9_-]+', body):
            raise ValueError()
        raw = base64.b64decode(body + '=' * (-len(body) % 4), altchars=b'-_', validate=True)
        if hashlib.sha256(raw).hexdigest() != check:
            raise ValueError()
        state = json.loads(raw)
        if set(state) != {'v', 'query', 'date', 'last_id', 'offset', 'page'}:
            raise ValueError()
        if type(state['v']) is not int or state['v'] != 1 or state['query'] != binding:
            raise ValueError()
        day = date.fromisoformat(state['date'])
        if day.isoformat() != state['date'] or not first <= day <= last:
            raise ValueError()
        if not isinstance(state['last_id'], str) or len(state['last_id']) > 16384:
            raise ValueError()
        offset = state['offset']
        if type(offset) is not int or not 0 <= offset <= 100000:
            raise ValueError()
        page = state['page']
        if offset and (not isinstance(page, str) or not re.fullmatch(r'[0-9a-f]{64}', page)):
            raise ValueError()
        if not offset and page is not None:
            raise ValueError()
        if encode(binding, state['date'], state['last_id'], offset, page) != token:
            raise ValueError()
        return day, state['last_id'], offset, page
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError('invalid or query-mismatched accrual cursor') from None
