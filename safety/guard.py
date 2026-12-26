"""Private local journal and a sealed synthetic transport; no production sender."""
from __future__ import annotations
import contextlib
import datetime as dt
import fcntl
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys
import time

from .identity import target_scope as _target_scope

VERSION = 1
TTL_SECONDS = 1800
WRITE_COMMANDS = frozenset('''report create|listing create|listing borrow|listing update|listing archive|listing restore|listing relist|variant merge|variant split|media upload|media main|media reorder|media replace|media restore|media video|media rich|price set|promo join|promo update|promo leave|promo disable-auto|promo remove-pending|promo leave-except|discount approve|stock set|ads create|ads add|ads remove|ads bid|ads budget|ads activate|ads deactivate|erp upload|erp create|erp submit|erp reject|erp edit|erp resubmit|erp inbound-draft'''.split('|'))
CONTROL_KEYS = frozenset('''apply plan confirm_stdin simulate simulate_fault simulate_enabled state_dir out format input fixture yes confirm_fd'''.split())
FAULTS = frozenset(('ok', '429', '5xx', 'timeout', 'disconnect', 'response_lost', 'after_intent', 'before_receipt', 'accepted', 'reviewing', 'rejected', 'normalized', 'pending', 'difference', 'unknown'))
SECRET_KEYS = frozenset(('authorization', 'access_token', 'refresh_token', 'token', 'api_key', 'client_secret', 'password', 'buyer', 'buyer_text', 'buyer_name', 'buyer_email', 'buyer_phone'))

class Busy(Exception):
    pass

class InjectedCrash(RuntimeError):
    """Synthetic crash leaves durable state for recovery."""


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError('安全计划必须是有限 JSON 数据') from exc


def _digest(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def _utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _blocked(reason, items=None, **extra):
    return dict(status='blocked', items=items or [], reason=reason, source='offline_safety', production_verified=False, **extra)


def _flag(options, key):
    value = options.get(key, False)
    if value is not True and value is not False and value is not None:
        raise ValueError(f'--{key.replace("_", "-")} 必须是开关')
    return value is True


def _private_dir(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('状态目录不能是符号链接')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('状态目录必须为当前用户的私有 0700 目录；不修改已有权限')
    return path


def _open_private(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('安全状态文件不能是符号链接')
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    except OSError as exc:
        raise ValueError('无法安全打开状态文件') from exc
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
        os.close(fd)
        raise ValueError('安全状态必须为当前用户的单链接 0600 普通文件；不修改已有权限')
    return fd


@contextlib.contextmanager
def _state(state_dir):
    root = _private_dir(state_dir)
    fd = _open_private(root / 'executor.lock')
    db = None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy from exc
        dbfd = _open_private(root / 'safety.sqlite3')
        os.close(dbfd)
        db = sqlite3.connect(root / 'safety.sqlite3', timeout=0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript('''
        CREATE TABLE IF NOT EXISTS plans (digest TEXT PRIMARY KEY, manifest TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS approvals (token_hash TEXT PRIMARY KEY, plan_digest TEXT NOT NULL REFERENCES plans(digest), issued REAL NOT NULL, expires REAL NOT NULL, consumed REAL, reviewer_ref TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, plan_digest TEXT NOT NULL REFERENCES plans(digest), created REAL NOT NULL, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS requests (batch_id TEXT NOT NULL REFERENCES batches(id), request_id TEXT NOT NULL, ordinal INTEGER NOT NULL, state TEXT NOT NULL, sends INTEGER NOT NULL DEFAULT 0 CHECK(sends IN (0,1)), outcome TEXT, evidence TEXT, PRIMARY KEY(batch_id,request_id));
        CREATE TABLE IF NOT EXISTS members (batch_id TEXT NOT NULL, request_id TEXT NOT NULL, ordinal INTEGER NOT NULL, object_ref TEXT NOT NULL, PRIMARY KEY(batch_id,ordinal), FOREIGN KEY(batch_id,request_id) REFERENCES requests(batch_id,request_id));
        CREATE TABLE IF NOT EXISTS simulator (batch_id TEXT NOT NULL, request_id TEXT NOT NULL, outcome TEXT NOT NULL, observed_at TEXT NOT NULL, PRIMARY KEY(batch_id,request_id));
        CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY, observed_at TEXT NOT NULL, event TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL);
        ''')
        yield db, root
    finally:
        if db is not None:
            db.close()
        os.close(fd)


@contextlib.contextmanager
def _transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise


def _audit(db, event, digest, result):
    db.execute('INSERT INTO audit(observed_at,event,digest,result) VALUES(?,?,?,?)', (_utc(), event, digest, result))


def _no_secrets(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError('JSON 对象键必须是字符串')
            if key.lower().replace('-', '_') in SECRET_KEYS:
                raise ValueError('安全计划不得含凭证或买家原文')
            _no_secrets(child)
    elif isinstance(value, list):
        for child in value:
            _no_secrets(child)


def _manifest(command, options, rows, plans):
    if not isinstance(rows, list) or not isinstance(plans, list) or not rows or len(rows) != len(plans):
        raise ValueError('rows 与 plans 必须为非空等长列表')
    stores, entries, targets, groups = set(), [], [], {}
    for index, (row, plan) in enumerate(zip(rows, plans)):
        if not isinstance(row, dict) or not isinstance(plan, dict):
            raise ValueError('每行和预览必须是对象')
        store = row.get('store', options.get('store'))
        if not isinstance(store, str) or not store.strip():
            raise ValueError('写入必须有单个非空 --store')
        stores.add(store)
        if plan.get('status') != 'preview':
            raise ValueError('只允许完整成功的 W 预览')
        if not all(key in plan for key in ('before', 'after', 'impact', 'request')):
            raise ValueError('预览缺少 before/after/impact/request')
        if not isinstance(plan['impact'], (dict, list)) or not plan['impact']:
            raise ValueError('缺少明确影响清单')
        request = plan['request']
        if not isinstance(request, dict) or not request:
            raise ValueError('每个预览必须恰有一个非空请求对象')
        if 'store' in request and request['store'] != store:
            raise ValueError('请求店铺与行店铺不一致')
        if 'command' in request and request['command'] != command:
            raise ValueError('不同动作必须分别确认')
        if plan['before'] == plan['after']:
            raise ValueError('无变化应 skipped，不得申请写入确认')
        for name in ('dependencies', 'preflight'):
            check = plan.get(name)
            if isinstance(check, dict) and (check.get('status') in ('blocked', 'failed', 'pending', 'partial') or check.get('ok') is False):
                raise ValueError('依赖或预检未通过')
        clean_row = {k: v for k, v in row.items() if k not in CONTROL_KEYS and k != 'row_id'}
        # Normalize the fallback store so options-only and row-level stores bind equally.
        clean_row['store'] = store
        _no_secrets(clean_row)
        _no_secrets(plan)
        request_id = _digest(request)
        object_ref = _digest({'store': store, 'row': clean_row})
        identities, scope = _target_scope(command, row, plan)
        targets.append((store, scope, identities, request_id))
        entries.append({'ordinal': index, 'object_ref': object_ref, 'row_digest': _digest(clean_row), 'preview_digest': _digest(plan), 'request_id': request_id})
        groups.setdefault(request_id, []).append(index)
    # Resolve alias bridges over the whole batch, not merely adjacent input rows.
    for i, (store, scope, identities, request_id) in enumerate(targets):
        reachable = set(identities)
        changed = True
        while changed:
            changed = False
            for other_store, other_scope, aliases, _ in targets:
                if other_store == store and other_scope == scope and reachable & aliases:
                    expanded = reachable | aliases
                    changed = changed or expanded != reachable
                    reachable = expanded
        for other_store, other_scope, aliases, other_request in targets[i + 1:]:
            if (other_store == store and other_scope == scope and reachable & aliases
                    and other_request != request_id):
                raise ValueError('同一对象及操作范围的请求冲突，整个批次不得签发')
    if len(stores) != 1:
        raise ValueError('写入一次限一店')
    return {'version': VERSION, 'command': command, 'store_ref': _digest(next(iter(stores))), 'simulation_only': True, 'members': entries, 'groups': [{'request_id': key, 'members': indexes} for key, indexes in groups.items()]}


def _save_plan(db, root, manifest):
    digest = _digest(manifest)
    db.execute('INSERT OR IGNORE INTO plans VALUES(?,?,?)', (digest, _json(manifest), time.time()))
    directory = _private_dir(root / 'plans')
    path = directory / (digest + '.json')
    content = _json({'safety_plan': manifest, 'plan_digest': digest}) + '\n'
    temp = directory / ('.' + secrets.token_hex(12))
    fd = _open_private(temp)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Publish without replacing or truncating any existing inode.
        if path.exists() or path.is_symlink():
            existing = _open_private(path)
            with os.fdopen(existing, 'r', encoding='utf-8') as stream:
                if stream.read() != content:
                    raise ValueError('已有计划内容不一致')
        else:
            os.link(temp, path)
        dirfd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if temp.exists():
            temp.unlink()
    return digest, path


def _load_plan(path):
    path = Path(path)
    if (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
            or path.stat().st_size > 16 * 1024 * 1024):
        raise ValueError('--plan 必须是至多 16 MiB 的本地普通 JSON 文件')
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError('计划不是有效 UTF-8 JSON') from exc
    if not isinstance(value, dict):
        raise ValueError('计划必须是对象')
    manifest = value.get('safety_plan')
    if not isinstance(manifest, dict) or manifest.get('version') != VERSION or manifest.get('simulation_only') is not True:
        raise ValueError('不是 safety 签发的离线计划；请重新预览')
    digest = _digest(manifest)
    if value.get('plan_digest', digest) != digest:
        raise ValueError('计划摘要不一致')
    return manifest, digest


def _known_plan(db, manifest, digest):
    found = db.execute('SELECT manifest FROM plans WHERE digest=?', (digest,)).fetchone()
    return found is not None and hmac.compare_digest(found['manifest'].encode('utf-8'), _json(manifest).encode('utf-8'))


def review_plan(plan_path, state_dir):
    manifest, digest = _load_plan(plan_path)
    try:
        with _state(state_dir) as (db, _):
            if not _known_plan(db, manifest, digest):
                return _blocked('unknown_plan')
            return {'status': 'ok', 'plan_digest': digest, 'safety_plan': manifest, 'source': 'local_approval_manifest', 'production_verified': False, 'next_step': '人工复核原始业务预览及摘要，再经私有管道签发单次凭证'}
    except Busy:
        return _blocked('executor_busy')


def _credential_stream_check(stream):
    if stream is sys.stdout or stream is sys.stderr:
        raise ValueError('凭证不得写入 stdout/stderr')
    # Memory streams are for isolated synthetic clients/tests. OS destinations must
    # be private pipe/socket descriptors, never token files or regular output logs.
    if isinstance(stream, io.StringIO):
        return
    try:
        fd = stream.fileno()
        mode = os.fstat(fd).st_mode
    except (AttributeError, OSError, ValueError) as exc:
        raise ValueError('凭证必须经私有管道传递') from exc
    if fd < 3 or not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        raise ValueError('凭证必须经非标准流私有管道/socket 传递')


def issue_confirmation(plan_path, state_dir, *, reviewed_digest, reviewer, credential_stream):
    """Explicit human review; issue a 30-minute token to a private stream ONLY."""
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValueError('必须明确人工复核人（仅保存摘要）')
    _credential_stream_check(credential_stream)
    manifest, digest = _load_plan(plan_path)
    if not isinstance(reviewed_digest, str) or not hmac.compare_digest(digest, reviewed_digest):
        return _blocked('review_digest_mismatch')
    try:
        with _state(state_dir) as (db, _):
            if not _known_plan(db, manifest, digest):
                return _blocked('unknown_plan')
            if db.execute('SELECT 1 FROM batches WHERE plan_digest=?', (digest,)).fetchone():
                return _blocked('plan_already_started_use_recover')
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode('ascii')).hexdigest()
            now = time.time()
            with _transaction(db):
                db.execute('UPDATE approvals SET consumed=? WHERE plan_digest=? AND consumed IS NULL', (now, digest))
                db.execute('INSERT INTO approvals VALUES(?,?,?,?,NULL,?)', (token_hash, digest, now, now + TTL_SECONDS, _digest(reviewer)))
                _audit(db, 'approval_issued', digest, 'simulation_only')
            try:
                credential_stream.write(token + '\n')
                credential_stream.flush()
            except BaseException:
                db.execute('UPDATE approvals SET consumed=? WHERE token_hash=?', (time.time(), token_hash))
                raise
            return {'status': 'ok', 'plan_digest': digest, 'expires_in_seconds': TTL_SECONDS, 'credential_delivery': 'private_stream', 'simulation_only': True}
    except Busy:
        return _blocked('executor_busy')


def _read_confirmation():
    value = sys.stdin.readline(256)
    if not value.endswith('\n'):
        return None
    token = value[:-1]
    if len(token) != 43 or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in token):
        return None
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def _faults(options, count):
    value = options.get('simulate_fault', 'ok')
    if isinstance(value, str):
        values = value.split(',')
    elif isinstance(value, list) and all(isinstance(x, str) for x in value):
        values = value
    else:
        raise ValueError('--simulate-fault 必须是故障名或按请求顺序的列表')
    if len(values) == 1:
        values *= count
    if len(values) != count or any(x not in FAULTS for x in values):
        raise ValueError('未知故障或故障数量不匹配（按去重后的请求组）')
    return values


def _simulate_send(db, batch_id, request_id, fault):
    """Only transport boundary. No body, URL, auth, callback or real I/O accepted."""
    if fault in ('429', '5xx', 'rejected'):
        outcome = 'rejected'
    elif fault in ('timeout', 'disconnect', 'unknown'):
        outcome = 'unknown'
    elif fault in ('accepted', 'reviewing', 'normalized', 'pending', 'difference'):
        outcome = fault
    else:
        outcome = 'effective'
    with _transaction(db):
        row = db.execute('SELECT sends,state FROM requests WHERE batch_id=? AND request_id=?', (batch_id, request_id)).fetchone()
        if row is None or row['sends'] != 0 or row['state'] != 'intent':
            raise RuntimeError('单发不变量被阻断')
        db.execute('UPDATE requests SET sends=1 WHERE batch_id=? AND request_id=?', (batch_id, request_id))
        db.execute('INSERT INTO simulator VALUES(?,?,?,?)', (batch_id, request_id, outcome, _utc()))
        _audit(db, 'simulated_send', request_id, outcome)
    return outcome


def _receipt(db, batch_id, request_id, outcome):
    state = {'effective': 'effective', 'rejected': 'failed'}.get(outcome, 'pending')
    evidence = {'source': 'closed_simulator_readback', 'observed_at': _utc(), 'result': outcome, 'simulation_only': True}
    with _transaction(db):
        db.execute('UPDATE requests SET state=?,outcome=?,evidence=? WHERE batch_id=? AND request_id=?', (state, outcome, _json(evidence), batch_id, request_id))
        _audit(db, 'receipt', request_id, outcome)


def _batch_result(db, batch_id):
    batch = db.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone()
    if batch is None:
        raise ValueError('未知 batch_id')
    found = db.execute('''SELECT m.ordinal AS member_ordinal,m.object_ref,r.* FROM members m JOIN requests r ON m.batch_id=r.batch_id AND m.request_id=r.request_id WHERE m.batch_id=? ORDER BY m.ordinal''', (batch_id,)).fetchall()
    items = []
    for row in found:
        state = row['state']
        status = {'effective': 'ok', 'failed': 'failed', 'unsent': 'blocked'}.get(state, 'pending')
        items.append({'status': status, 'row_index': row['member_ordinal'], 'object_ref': row['object_ref'], 'request_id': row['request_id'], 'state': state, 'outcome': row['outcome'] or ('not_sent' if state == 'unsent' else 'unknown'), 'send_count': row['sends'], 'evidence': json.loads(row['evidence']) if row['evidence'] else None, 'next_step': 'none' if state == 'effective' else ('new_preview_and_new_confirmation' if state == 'unsent' else 'read_only_verification_no_automatic_resend'), 'source': 'closed_simulator', 'production_verified': False})
    states = {x['state'] for x in items}
    status = 'blocked' if 'unsent' in states else 'pending' if states & {'intent', 'pending'} else 'failed' if 'failed' in states else 'ok'
    sends = db.execute('SELECT COALESCE(SUM(sends),0) FROM requests WHERE batch_id=?', (batch_id,)).fetchone()[0]
    return {'status': status, 'batch_id': batch_id, 'plan_digest': batch['plan_digest'], 'items': items, 'send_count': sends, 'simulation_only': True, 'source': 'offline_safety', 'production_verified': False}


def _recover_batch(db, batch_id):
    for row in db.execute('SELECT * FROM requests WHERE batch_id=?', (batch_id,)).fetchall():
        if row['state'] in ('effective', 'failed', 'unsent'):
            continue
        receipt = db.execute('SELECT outcome FROM simulator WHERE batch_id=? AND request_id=?', (batch_id, row['request_id'])).fetchone()
        _receipt(db, batch_id, row['request_id'], receipt['outcome'] if receipt else 'unknown')
    return _batch_result(db, batch_id)


def recover(state_dir, batch_id=None):
    """One local readback snapshot, NEVER sends; recovery.py adds bounded polling."""
    try:
        with _state(state_dir) as (db, _):
            if batch_id is not None:
                return _recover_batch(db, batch_id)
            batches = [_recover_batch(db, row['id']) for row in db.execute('SELECT id FROM batches ORDER BY created').fetchall()]
            states = {x['status'] for x in batches}
            return {'status': next((x for x in ('blocked', 'pending', 'failed') if x in states), 'ok'), 'items': batches, 'send_count': sum(x['send_count'] for x in batches), 'simulation_only': True}
    except Busy:
        return _blocked('executor_busy')


def inspect_state(state_dir):
    """Redacted durable state. No token, approval hash or business body returned."""
    try:
        with _state(state_dir) as (db, _):
            batches = [_batch_result(db, row['id']) for row in db.execute('SELECT id FROM batches ORDER BY created').fetchall()]
            return {'status': 'ok', 'items': batches, 'send_count': sum(x['send_count'] for x in batches), 'audit': [dict(row) for row in db.execute('SELECT * FROM audit ORDER BY seq')], 'source': 'local_synthetic_journal', 'production_verified': False}
    except Busy:
        return _blocked('executor_busy')


def run(command, options, rows, plans, state_dir):
    if not isinstance(options, dict):
        raise ValueError('options 必须是字典')
    if command not in WRITE_COMMANDS:
        return _blocked('unknown_or_non_write_classification')
    apply = _flag(options, 'apply')
    simulate = _flag(options, 'simulate')
    confirm = _flag(options, 'confirm_stdin')
    if options.get('yes'):
        return _blocked('legacy_yes_is_not_authorization')
    if apply and not simulate:
        return _blocked('real_transport_always_disabled')
    if apply and (not confirm or not isinstance(options.get('plan'), (str, Path))):
        return _blocked('apply_requires_plan_and_confirm_stdin')
    if 'simulate_enabled' in options and not _flag(options, 'simulate_enabled'):
        return _blocked('simulation_switch_disabled')
    manifest = _manifest(command, options, rows, plans)
    digest = _digest(manifest)
    faults = _faults(options, len(manifest['groups'])) if apply else []
    if apply:
        approved, approved_digest = _load_plan(options['plan'])
        if approved_digest != digest or approved != manifest:
            return _blocked('plan_drift_repreview_required')
        token_hash = _read_confirmation()
        if token_hash is None:
            return _blocked('invalid_confirmation')
    try:
        with _state(state_dir) as (db, root):
            if not apply:
                saved_digest, path = _save_plan(db, root, manifest)
                _audit(db, 'preview', saved_digest, 'no_send')
                return {'status': 'preview', 'items': plans, 'safety_plan': manifest, 'plan_digest': saved_digest, 'plan_file': str(path), 'send_count': 0, 'simulation_only': True, 'source': 'offline_safety', 'production_verified': False, 'next_step': 'review_plan_then_issue_confirmation_via_private_stream'}
            if not _known_plan(db, manifest, digest):
                return _blocked('unknown_plan')
            now = time.time()
            approval = db.execute('SELECT * FROM approvals WHERE token_hash=?', (token_hash,)).fetchone()
            if approval is None or approval['plan_digest'] != digest:
                return _blocked('invalid_confirmation')
            if approval['consumed'] is not None:
                return _blocked('confirmation_already_consumed_use_recover')
            if now < approval['issued'] or now >= approval['expires']:
                return _blocked('confirmation_expired')
            prior = db.execute('SELECT id FROM batches WHERE plan_digest=? LIMIT 1', (digest,)).fetchone()
            if prior:
                return _blocked('plan_already_started_use_recover', batch_id=prior['id'])
            batch_id = secrets.token_hex(16)
            with _transaction(db):
                changed = db.execute('UPDATE approvals SET consumed=? WHERE token_hash=? AND consumed IS NULL', (now, token_hash)).rowcount
                if changed != 1:
                    raise RuntimeError('确认排他消费失败')
                db.execute('INSERT INTO batches VALUES(?,?,?,?)', (batch_id, digest, now, 'started'))
                for ordinal, group in enumerate(manifest['groups']):
                    db.execute('INSERT INTO requests(batch_id,request_id,ordinal,state) VALUES(?,?,?,?)', (batch_id, group['request_id'], ordinal, 'unsent'))
                for member in manifest['members']:
                    db.execute('INSERT INTO members VALUES(?,?,?,?)', (batch_id, member['request_id'], member['ordinal'], member['object_ref']))
                _audit(db, 'confirmation_consumed', digest, 'intent_batch_recorded')
            monotonic_deadline = time.monotonic() + min(TTL_SECONDS, approval['expires'] - now)
            def still_authorized():
                current = time.time()
                return approval['issued'] <= current < approval['expires'] and time.monotonic() < monotonic_deadline
            for group, fault in zip(manifest['groups'], faults):
                request_id = group['request_id']
                if not still_authorized():
                    _audit(db, 'remaining_authorization', digest, 'expired_unsent')
                    break
                with _transaction(db):
                    db.execute('UPDATE requests SET state=? WHERE batch_id=? AND request_id=? AND state=?', ('intent', batch_id, request_id, 'unsent'))
                    _audit(db, 'intent', request_id, 'durable_before_send')
                if fault == 'after_intent':
                    raise InjectedCrash('offline crash after durable intent; use recover')
                # Recheck after the durable intent as fsync/process scheduling can stall.
                if not still_authorized():
                    db.execute('UPDATE requests SET state=? WHERE batch_id=? AND request_id=?', ('unsent', batch_id, request_id))
                    _audit(db, 'remaining_authorization', digest, 'expired_unsent')
                    break
                outcome = _simulate_send(db, batch_id, request_id, fault)
                if fault == 'before_receipt':
                    raise InjectedCrash('offline crash after synthetic acceptance; use recover')
                _receipt(db, batch_id, request_id, 'unknown' if fault == 'response_lost' else outcome)
            db.execute('UPDATE batches SET status=? WHERE id=?', ('finished', batch_id))
            return _batch_result(db, batch_id)
    except Busy:
        return _blocked('executor_busy')
