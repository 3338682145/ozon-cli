"""Single production write gate; local durable intents, never automatic retries."""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time

from text_rules import has_control

TTL = 30 * 60
_DIRECTORY = '.ozon-cli-lite'
_DATABASE = 'guard.sqlite3'
_CONNECT_LOCK = threading.Lock()
_ID = re.compile(r'[0-9a-f]{32}\Z')
_STORE = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
_PAIRS = {
    'seller': ('OZON_CLIENT_ID', 'OZON_API_KEY'),
    'performance': ('OZON_PERFORMANCE_CLIENT_ID', 'OZON_PERFORMANCE_CLIENT_SECRET'),
}
_SECRET_KEYS = {'authorization', 'apikey', 'clientid', 'clientsecret', 'password',
                'secret', 'token', 'accesstoken', 'refreshtoken', 'ozonapikey',
                'ozonclientid', 'ozonperformanceclientid', 'ozonperformanceclientsecret'}


def _reject():
    raise ValueError('Write request rejected')


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def _binding(g, store, api=None):
    # Inspect the actual transport snapshot, not a subsequently changed environment.
    env = getattr(g, '_env', None)
    if (not isinstance(store, str) or not _STORE.fullmatch(store)
            or getattr(g, 'store', None) != store or type(env) is not dict
            or env.get('OZON_CLI_STORE') != store):
        _reject()
    valid = []
    for kind, keys in _PAIRS.items():
        if all(type(env.get(key)) is str and env[key].strip()
               and not any(ord(c) < 32 for c in env[key]) for key in keys):
            valid.append(kind)
    if not valid or api is not None and api not in valid:
        _reject()
    # Include all configured accounts AND secrets: rotation invalidates old approval.
    return _digest({key: env.get(key) for keys in _PAIRS.values() for key in keys})


def _identity(g, api):
    # Stable across store aliases, secret rotation and unrelated credentials.
    # _binding has already validated this API's actual transport credentials.
    return _digest({'api': api, 'client_id': g._env[_PAIRS[api][0]]})


def _safe_plan(value, env, depth=0, path=()):
    if depth > 24:
        _reject()
    if type(value) is dict:
        for key, item in value.items():
            if (type(key) is not str or len(key) > 256
                    or re.sub('[^a-z0-9]', '', key.lower()) in _SECRET_KEYS):
                _reject()
            _safe_plan(key, env, depth + 1)
            _safe_plan(item, env, depth + 1, path + (key,))
    elif type(value) is list:
        if len(value) > 10000:
            _reject()
        for item in value:
            attr = item.get('id') if path and path[-1] == 'attributes' and type(item) is dict else None
            _safe_plan(item, env, depth + 1, path + (attr if type(attr) is int else 0,))
    elif type(value) is str:
        multiline = (path[:-4] in (('params', 'items', 0, 'attributes'),
                                    ('expected', 'attributes'), ('before', 'attributes'))
                     and path[-4:] == (4191, 'values', 0, 'value'))
        if len(value) > 65536 or has_control(value, allow_lf=multiline):
            _reject()
        for key in ('OZON_API_KEY', 'OZON_PERFORMANCE_CLIENT_SECRET'):
            secret = env.get(key)
            if secret and secret in value:
                _reject()
    elif value is not None and type(value) not in (bool, int, float):
        _reject()


def _prepare(g, module, command, opts, store):
    fingerprint = _binding(g, store)
    if command not in module.WRITES or type(opts) is not dict:
        _reject()
    # A module cannot mutate caller options or silently alter a retained plan.
    plan = module.prepare(g, command, json.loads(_json(opts)))
    if (type(plan) is not dict or not {'op', 'params', 'target', 'before'} <= plan.keys()
            or type(plan['op']) is not str or not plan['op']
            or type(plan['params']) is not dict or type(plan['target']) is not str
            or not plan['target'].strip() or len(plan['target']) > 4096):
        _reject()
    _safe_plan(plan, g._env, path=() if plan['op'] == 'ProductAPI_ImportProductsV3' else ('strict',))
    encoded = _json(plan)
    if len(encoded.encode('utf-8')) > 256 * 1024:
        _reject()
    plan = json.loads(encoded)
    description = g.describe(plan['op'])
    from contracts import require
    require(plan['op'], description)
    if (type(description) is not dict or description.get('api') not in _PAIRS
            or description.get('operation_id') != plan['op']
            or description.get('safety') not in ('write', 'destructive')):
        _reject()
    if _binding(g, store, description['api']) != fingerprint:
        _reject()
    return plan, fingerprint, _identity(g, description['api'])


def _private(st, directory=False):
    if (st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077
            or not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode))
            or not directory and st.st_nlink != 1):
        _reject()


class _Connection(sqlite3.Connection):
    _lock_fd = None

    def close(self):
        try:
            super().close()
        finally:
            if self._lock_fd is not None:
                os.close(self._lock_fd)
                self._lock_fd = None


def _connect(*, readonly=False, nonblocking=False):
    # Serialize initialization before mkdir/open, not business preparation or I/O.
    # flock still protects each connection until close across processes.
    if not _CONNECT_LOCK.acquire(blocking=not nonblocking):
        raise BlockingIOError('Write gate busy')
    try:
        return _connect_locked(readonly=readonly, nonblocking=nonblocking)
    finally:
        _CONNECT_LOCK.release()


def _connect_locked(*, readonly=False, nonblocking=False):
    home = Path.home()
    # Refuse symlink HOME and an unsafe writable parent of the private directory.
    hs = home.lstat()
    if not stat.S_ISDIR(hs.st_mode) or hs.st_uid != os.getuid() or hs.st_mode & 0o022:
        _reject()
    root = home / _DIRECTORY
    if not readonly:
        try:
            root.mkdir(mode=0o700)
        except FileExistsError:
            pass
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    lockfd = None
    db = None
    try:
        _private(os.fstat(fd), True)
        # Hold an inter-process lock through connection close: SQLite may remove
        # a journal between stat and validation, even after initial creation.
        flags = os.O_RDONLY if readonly else os.O_CREAT | os.O_RDWR
        lockfd = os.open('guard.lock', flags | os.O_NOFOLLOW | os.O_NONBLOCK,
                         0o600, dir_fd=fd)
        _private(os.fstat(lockfd))
        fcntl.flock(lockfd, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        if not readonly:
            dbfd = os.open(_DATABASE, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                           0o600, dir_fd=fd)
            try:
                _private(os.fstat(dbfd))
            finally:
                os.close(dbfd)
        for name in (_DATABASE, _DATABASE + '-journal', _DATABASE + '-wal', _DATABASE + '-shm'):
            try:
                _private(os.stat(name, dir_fd=fd, follow_symlinks=False))
            except FileNotFoundError:
                if name == _DATABASE:
                    raise
        # Parent directory is private, owned, not a symlink. No other user can
        # substitute files between validation and SQLite opening its sidecars.
        db = sqlite3.connect((root / _DATABASE).as_uri() + ('?mode=ro' if readonly else '?mode=rw'),
                             uri=True, timeout=5, isolation_level=None,
                             factory=_Connection)
        db._lock_fd = lockfd
        lockfd = None
    finally:
        if lockfd is not None:
            os.close(lockfd)
        os.close(fd)
    db.row_factory = sqlite3.Row
    try:
        if not readonly:
            db.execute('PRAGMA journal_mode=DELETE')
            db.execute('PRAGMA synchronous=FULL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS intents (
                    id TEXT PRIMARY KEY, store TEXT NOT NULL, account TEXT NOT NULL,
                    command TEXT NOT NULL, op TEXT NOT NULL, target TEXT NOT NULL,
                    plan TEXT NOT NULL, token_hash TEXT NOT NULL, created REAL NOT NULL,
                    expires REAL NOT NULL, state TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS target_state ON intents(store,target,state);
                CREATE TABLE IF NOT EXISTS intent_accounts (
                    intent_id TEXT PRIMARY KEY, identity TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS account_identity ON intent_accounts(identity);
                CREATE TABLE IF NOT EXISTS audit (
                    sequence INTEGER PRIMARY KEY, intent_id TEXT NOT NULL,
                    state TEXT NOT NULL, at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts (
                    intent_id TEXT PRIMARY KEY, task_id TEXT, campaign_id TEXT);
            ''')
        return db
    except BaseException:
        db.close()
        raise


def _event(db, ident, state, now):
    db.execute('UPDATE intents SET state=? WHERE id=?', (state, ident))
    _audit(db, ident, state, now)


def _audit(db, ident, state, now):
    db.execute('INSERT INTO audit(intent_id,state,at) VALUES (?,?,?)', (ident, state, now))


def _expire(db, now):
    for row in db.execute("SELECT id FROM intents WHERE state='pending' AND expires<=?", (now,)).fetchall():
        _event(db, row['id'], 'rejected', now)


def _blocked(db, store, target, identity, exclude=''):
    # Keep the original per-store exclusion as well as stable account exclusion.
    # Legacy active intents have no recoverable stable identity: fail closed for
    # that target across aliases rather than discard their uncertainty on upgrade.
    return db.execute('''
        SELECT i.id,i.state FROM intents AS i
        LEFT JOIN intent_accounts AS a ON a.intent_id=i.id
        WHERE i.target=? AND i.id!=? AND i.state IN ('pending','sending','unknown')
          AND (i.store=? OR a.identity=? OR a.intent_id IS NULL)
        LIMIT 1
    ''', (target, exclude, store, identity)).fetchone()


def _result(state, ident=None):
    result = {'status': state}
    if ident:
        result['intent_id'] = ident
    if state == 'unknown':
        result['message'] = 'Do not retry. Check the platform read-only and reconcile manually.'
    return result


def _number(value):
    if type(value) is int and value > 0:
        return value
    if type(value) is str and re.fullmatch(r'[1-9][0-9]{0,63}', value):
        return int(value)
    return None


def _receipt_ids(receipt, plan):
    # Only allowlisted numeric identifiers, never the raw response.
    result = receipt.get('result') if type(receipt) is dict else None
    sources = [result, receipt, plan.get('params', {})]
    ids = {}
    for key in ('task_id', 'campaignId'):
        for source in sources[:2] if key == 'task_id' else sources:
            value = _number(source.get(key)) if type(source) is dict else None
            if value is not None:
                ids[key] = value
                break
    return ids


def _save_receipt(ident, ids, db=None):
    owned = db is None
    if owned:
        db = _connect()
    try:
        db.execute('INSERT OR REPLACE INTO receipts VALUES (?,?,?)',
                   (ident, str(ids['task_id']) if 'task_id' in ids else None,
                    str(ids['campaignId']) if 'campaignId' in ids else None))
    finally:
        if owned:
            db.close()


def _finish(ident, state, db=None):
    owned = db is None
    if owned:
        db = _connect()
    try:
        db.execute('BEGIN IMMEDIATE')
        _event(db, ident, state, time.time())
        db.commit()
    finally:
        if owned:
            db.close()


def execute(g, module, command, opts, *, store, apply=False, stdin=None,
            preview_only=False):
    """Preview returns confirmation once; apply accepts precisely that stdin line.

    preview_only returns redacted digests without opening storage or authorizing.
    Persisted plans/targets/accounts are digests, not raw business data. A sending
    intent is irrevocably consumed; even process death cannot enable a resend.
    """
    ident = None
    db = None
    sending = False
    ids = {}
    try:
        if (type(apply) is not bool or type(preview_only) is not bool
                or apply and preview_only
                or apply and os.environ.get('OZON_LITE_ENABLE_WRITES') != '1'):
            _reject()
        _binding(g, store)
        if apply:
            if stdin is None:
                _reject()
            line = stdin.readline(257)
            if (type(line) is not str or len(line) > 256
                    or not re.fullmatch(r'APPLY [0-9a-f]{32} [A-Za-z0-9_-]{43}\n?', line)):
                _reject()
            _, ident, token = line.rstrip('\n').split(' ')
            # Confirmation may block or execute caller code; recheck live binding.
            _binding(g, store)
            if os.environ.get('OZON_LITE_ENABLE_WRITES') != '1':
                _reject()
        plan, fingerprint, identity = _prepare(g, module, command, opts, store)
        plan_hash, target_hash = _digest(plan), _digest(plan['target'])
        if preview_only:
            # Machine inspection is deliberately non-authorizing: no local storage,
            # token, intent or reservation, and no raw target/business payload.
            return {'status': 'preview', 'preview_only': True,
                    'plan': {'op': plan['op'], 'plan_hash': plan_hash,
                             'target_hash': target_hash,
                             'params_hash': _digest(plan['params']),
                             'before_hash': _digest(plan['before'])}}
        db = _connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            now = time.time()
            _expire(db, now)
            if not apply:
                blocked = _blocked(db, store, target_hash, identity)
                if blocked:
                    db.commit()
                    return _result('pending' if blocked['state'] == 'pending' else 'unknown', blocked['id'])
                ident, token = secrets.token_hex(16), secrets.token_urlsafe(32)
                db.execute('INSERT INTO intents VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           (ident, store, fingerprint, command, plan['op'], target_hash,
                            plan_hash, _digest(token), now, now + TTL, 'pending'))
                db.execute('INSERT INTO intent_accounts VALUES (?,?)', (ident, identity))
                _event(db, ident, 'pending', now)
                db.commit()
                return {'status': 'preview', 'intent_id': ident, 'plan': plan,
                        'token': token, 'confirmation': f'APPLY {ident} {token}',
                        'expires_at': now + TTL}
            row = db.execute('''SELECT i.*,a.identity FROM intents AS i
                                LEFT JOIN intent_accounts AS a ON a.intent_id=i.id
                                WHERE i.id=?''', (ident,)).fetchone()
            if (row is None or row['store'] != store
                    or not hmac.compare_digest(row['token_hash'], _digest(token))):
                _reject()
            if row['state'] != 'pending':
                db.commit()
                return _result('unknown' if row['state'] in ('sending', 'unknown') else 'rejected', ident)
            expected = (store, fingerprint, command, plan['op'], target_hash, plan_hash)
            actual = tuple(row[k] for k in ('store', 'account', 'command', 'op', 'target', 'plan'))
            if (actual != expected or row['identity'] != identity
                    or not row['created'] <= now < row['expires']):
                _event(db, ident, 'rejected', now)
                db.commit()
                return _result('rejected', ident)
            blocked = _blocked(db, store, target_hash, identity, ident)
            if blocked:
                _reject()
            if (os.environ.get('OZON_LITE_ENABLE_WRITES') != '1'
                    or _binding(g, store) != fingerprint):
                _reject()
            # Commit before any transport call. This is also atomic token consumption.
            _event(db, ident, 'sending', now)
            db.commit()
            sending = True
        finally:
            if not sending:
                db.close()
                db = None
        # Verify binding and switch again immediately before the sole submission.
        if (os.environ.get('OZON_LITE_ENABLE_WRITES') != '1'
                or _binding(g, store) != fingerprint or not now <= time.time() < row['expires']):
            _reject()
        receipt = g.submit(plan['op'], json.loads(_json(plan['params'])))
        ids = _receipt_ids(receipt, plan)
        _save_receipt(ident, ids, db=db)
        options = {}
        if plan['op'] in ('ProductAPI_ImportProductsV3', 'ProductImportPicturesV2'):
            def wait(seconds):
                # Keep the consumed sending intent and the writer lock through read-back.
                _audit(db, ident, 'waiting', time.time())
                time.sleep(seconds)
                if _binding(g, store) != fingerprint:
                    _reject()
            options['wait'] = wait
        verified = module.verify(g, json.loads(_json(plan)), receipt, **options) is True
        if _binding(g, store) != fingerprint:
            verified = False
        state = 'verified' if verified else 'unknown'
        _finish(ident, state, db=db)
        return {**_result(state, ident), **ids}
    except Exception:
        if sending:
            try:
                _finish(ident, 'unknown', db=db)
            except Exception:
                pass
            return {**_result('unknown', ident), **ids}
        return _result('rejected', ident)
    finally:
        if db is not None:
            db.close()


def status(store, intent_id):
    """Local read-only inspection. Never clears an uncertain target or re-sends."""
    try:
        if (type(store) is not str or not _STORE.fullmatch(store)
                or type(intent_id) is not str or not _ID.fullmatch(intent_id)):
            _reject()
        db = _connect(readonly=True, nonblocking=True)
        try:
            row = db.execute('SELECT state,created,expires FROM intents WHERE id=? AND store=?',
                             (intent_id, store)).fetchone()
            ids = {}
            if row is not None:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipts'").fetchone()
                saved = db.execute('SELECT task_id,campaign_id FROM receipts WHERE intent_id=?',
                                   (intent_id,)).fetchone() if exists else None
                if saved is not None:
                    for key, column in (('task_id', 'task_id'), ('campaignId', 'campaign_id')):
                        value = _number(saved[column])
                        if value is not None:
                            ids[key] = value
        finally:
            db.close()
        if row is None:
            _reject()
        state = row['state']
        if state == 'sending':
            state = 'unknown'
        if state == 'pending' and not row['created'] <= time.time() < row['expires']:
            state = 'rejected'
        return {**_result(state, intent_id), **ids, 'created_at': row['created'],
                'expires_at': row['expires'],
                'manual_check': 'Use read-only business queries or platform UI; '
                                'local resolution is not platform verification. '
                                'No automatic retry; new operations need fresh confirmation.'}
    except Exception:
        return _result('rejected')


def _inspection(db, store, intent_id):
    if (type(store) is not str or not _STORE.fullmatch(store)
            or type(intent_id) is not str or not _ID.fullmatch(intent_id)):
        _reject()
    row = db.execute('SELECT state,created,expires FROM intents WHERE store=? AND id=?',
                     (store, intent_id)).fetchone()
    if row is None:
        _reject()
    tables = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    audit = []
    if 'audit' in tables:
        audit = [dict(r) for r in db.execute(
            'SELECT sequence,state,at FROM audit WHERE intent_id=? ORDER BY sequence',
            (intent_id,))]
    receipt = {}
    if 'receipts' in tables:
        saved = db.execute('SELECT task_id,campaign_id FROM receipts WHERE intent_id=?',
                           (intent_id,)).fetchone()
        if saved is not None:
            for key, column in (('task_id', 'task_id'), ('campaignId', 'campaign_id')):
                value = _number(saved[column])
                if value is not None:
                    receipt[key] = value
    resolution = None
    if 'resolutions' in tables:
        columns = {r[1] for r in db.execute('PRAGMA table_info(resolutions)')}
        saved = db.execute('SELECT conclusion,evidence_hash,at,'
                           + ('uid' if 'uid' in columns else 'NULL AS uid')
                           + ' FROM resolutions WHERE intent_id=?',
                           (intent_id,)).fetchone()
        if saved is not None:
            resolution = dict(saved)
    result = {'status': row['state'], 'intent_id': intent_id, 'store': store,
              'created_at': row['created'], 'expires_at': row['expires'],
              'audit': audit, 'receipts': receipt, 'resolution': resolution,
              'complete': (resolution is not None and row['state'] in
                           ('resolved_applied', 'resolved_not_applied')),
              'retry_allowed': False, 'platform_verified': False}
    result['evidence_snapshot'] = _digest(result)
    result['manual_check'] = (
        'No platform query was performed. Independently use the correct store platform UI '
        'or read-only business queries; correlate task_id/campaignId when available, '
        'operation time and intended target. Missing receipts or current state alone '
        'do not prove non-application. Record external evidence privately and hash it '
        'with SHA-256; never enter credentials or raw business data here. '
        'Resolution records a local human conclusion, not platform verification. '
        'The old token remains consumed; any new operation requires a fresh preview '
        'and confirmation. No automatic resend is performed.')
    result['confirmation_format'] = (
        f'RESOLVE {store} {intent_id} <applied|not_applied> '
        f'<evidence_sha256> {result["evidence_snapshot"]}')
    return result


def inspect_intent(store, intent_id):
    """Read only local, redacted evidence; active writers fail closed without waiting."""
    db = None
    try:
        db = _connect(readonly=True, nonblocking=True)
        return _inspection(db, store, intent_id)
    except Exception:
        return {'status': 'rejected', 'complete': False}
    finally:
        if db is not None:
            db.close()


def resolve_intent(store, intent_id, stdin):
    """TTY-bound local closure; old tokens stay consumed, no automatic resend."""
    db = None
    try:
        if (stdin is None or stdin.isatty() is not True
                or not os.isatty(stdin.fileno())):
            _reject()
        # Read-only open avoids creating or migrating storage on failed resolution.
        db = _connect(readonly=True, nonblocking=True)
        evidence = _inspection(db, store, intent_id)
        db.close()
        db = None
        if evidence['status'] not in ('unknown', 'sending') or evidence['complete']:
            _reject()
        line = stdin.readline(513)
        if type(line) is not str or len(line) > 512:
            _reject()
        match = re.fullmatch(
            r'RESOLVE ([A-Za-z0-9_-]{1,64}) ([0-9a-f]{32}) '
            r'(applied|not_applied) ([0-9a-f]{64}) ([0-9a-f]{64})\n?', line)
        if (match is None or match[1] != store or match[2] != intent_id
                or match[5] != evidence['evidence_snapshot']
                or stdin.isatty() is not True or not os.isatty(stdin.fileno())):
            _reject()
        db = _connect(nonblocking=True)
        db.execute('BEGIN IMMEDIATE')
        current = _inspection(db, store, intent_id)
        if current['evidence_snapshot'] != evidence['evidence_snapshot']:
            _reject()
        db.execute('CREATE TABLE IF NOT EXISTS resolutions ('
                   'intent_id TEXT PRIMARY KEY, conclusion TEXT NOT NULL, '
                   'evidence_hash TEXT NOT NULL, at REAL NOT NULL, uid INTEGER)')
        columns = {r[1] for r in db.execute('PRAGMA table_info(resolutions)')}
        if 'uid' not in columns:
            db.execute('ALTER TABLE resolutions ADD COLUMN uid INTEGER')
        now = time.time()
        # An old audit-only acknowledgment is not sufficient to release a target:
        # require this fresh TTY confirmation and retain its original audit event.
        db.execute('INSERT OR REPLACE INTO resolutions '
                   '(intent_id,conclusion,evidence_hash,at,uid) VALUES (?,?,?,?,?)',
                   (intent_id, match[3], match[4], now, os.getuid()))
        _event(db, intent_id, 'resolved_' + match[3], now)
        db.commit()
        return _inspection(db, store, intent_id)
    except Exception:
        return {'status': 'rejected', 'complete': False}
    finally:
        if db is not None:
            db.close()
