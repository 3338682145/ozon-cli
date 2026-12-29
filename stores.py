"""Small, non-secret store aliases; never reads files or authenticates sellers.

Names are case-sensitive ASCII identifiers (1..64 characters). Missing identity
fields are None; a supplied account/shop_id pair must be complete and one-to-one.
Limits: 64 stores, 256 aliases overall, 64 KiB JSON, positive signed-int64 IDs.
Neither function reads ambient os.environ or changes the supplied environment.
"""
from __future__ import annotations

import json
import re


_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
_ID = re.compile(r'[1-9][0-9]{0,18}\Z')
_FIELDS = frozenset({'aliases', 'account', 'shop_id', 'host'})


def _fail():
    raise ValueError('Invalid store selection or configuration') from None


def _name(value):
    if type(value) is not str or not _NAME.fullmatch(value):
        _fail()
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail()
        result[key] = value
    return result


def _constant(_):
    _fail()


def _mapping(environ):
    raw = environ.get('OZON_CLI_STORES')
    if raw is None and 'OZON_CLI_STORES' not in environ:
        return {}, {}
    if type(raw) is not str or len(raw) > 65536:
        _fail()
    try:
        if len(raw.encode('utf-8')) > 65536:
            _fail()
        config = json.loads(raw, object_pairs_hook=_unique,
                            parse_constant=_constant)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _fail()
    if type(config) is not dict or len(config) > 64:
        _fail()
    records = {}
    names = {}
    accounts = {}
    shops = {}
    alias_count = 0
    for canonical, entry in config.items():
        _name(canonical)
        if type(entry) is not dict or entry.keys() - _FIELDS:
            _fail()
        aliases = entry.get('aliases', [])
        if type(aliases) is not list:
            _fail()
        alias_count += len(aliases)
        if alias_count > 256:
            _fail()
        account = entry.get('account')
        shop_id = entry.get('shop_id')
        # Absence is allowed, but explicit null/empty identity is not.
        if ('account' in entry) != ('shop_id' in entry):
            _fail()
        if 'account' in entry:
            _name(account)
            if (type(shop_id) is not str or not _ID.fullmatch(shop_id)
                    or int(shop_id) > 2**63 - 1):
                _fail()
            if account in accounts or shop_id in shops:
                _fail()
            accounts[account] = canonical
            shops[shop_id] = canonical
        host = entry.get('host')
        if 'host' in entry and (type(host) is not str or host not in ('ru', 'lotmi')):
            _fail()
        records[canonical] = {'store': canonical, 'account': account,
                              'shop_id': shop_id, 'host': host}
        for name in [canonical] + aliases:
            _name(name)
            if name in names:
                _fail()
            names[name] = canonical
    return records, names


def resolve(store, environ):
    """Resolve a store string using only trusted OZON_CLI_STORES JSON.

    Unknown valid names pass through; numeric names are never inferred as IDs.
    Every configured entry is validated, including unrelated entries. Errors
    deliberately contain no store, account, configuration or environment data.
    """
    _name(store)
    records, names = _mapping(environ)
    canonical = names.get(store)
    if canonical is None:
        return {'store': store, 'account': None, 'shop_id': None, 'host': None}
    return dict(records[canonical])


def normalize(argv, environ):
    """Return a fresh argv, normalizing only one --store VALUE/--store=VALUE.

    A bare -- terminates option handling. Duplicate store options and missing
    values are rejected. Binding names (notably OZON_CLI_STORE) are untouched.
    With no store option, configuration is neither read nor validated.
    """
    result = list(argv)
    found = False
    index = 0
    while index < len(result):
        token = result[index]
        if token == '--':
            break
        if token == '--store' or token.startswith('--store='):
            if found:
                _fail()
            found = True
            if token == '--store':
                if index + 1 >= len(result):
                    _fail()
                index += 1
                if result[index].startswith('--'):
                    _fail()
                result[index] = resolve(result[index], environ)['store']
            else:
                result[index] = '--store=' + resolve(token[len('--store='):], environ)['store']
        index += 1
    return result
