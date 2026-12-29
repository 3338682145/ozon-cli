"""Collect validated snapshots once. Only committed OzonData receipts prove ingestion."""
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory

import runtime_config
import windows
from . import synthetic

AS_OF = datetime.fromisoformat('2026-01-02T00:15:00+03:00')
KINDS = ('stock', 'price', 'fbs', 'fbo')


def require(ok):
    if not ok:
        raise ValueError('Offline collection or receipt validation failed')


def save(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, allow_nan=False, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def check_scope(obj):
    require(obj.get('projected', False) is False and not obj.get('next_cursor')
            and not obj.get('has_next') and not obj.get('has_more')
            and not obj.get('next_params') and not obj.get('partial'))


def decode(code, result):
    check_scope(result)
    require(type(code) is int and code == 0 and type(result['version']) is int
            and result['version'] == 1 and type(result['exit_code']) is int
            and result['exit_code'] == 0 and result['ok'] is True
            and result['complete'] is True and result['errors'] == [])
    return result['data']


def validate(doc, kind, store, period, products):
    rows, meta = doc['items'], doc['meta']
    require(doc['complete'] is True and doc['errors'] == [] and type(rows) is list)
    check_scope(doc)
    check_scope(meta)
    if kind == 'products':
        require(doc.get('store', store) == store and meta['operation_id'] == synthetic.LIST
                and type(meta['total']) is int and meta['total'] == len(rows) > 0
                and meta['resumable'] is False and meta['pages'] >= 1)
        for key in ('product_id', 'sku', 'offer_id'):
            require(len({r[key] for r in rows}) == len(rows))
        for r in rows:
            require(type(r['product_id']) is int and r['product_id'] > 0
                    and type(r['sku']) is int and r['sku'] > 0
                    and isinstance(r['offer_id'], str) and r['offer_id'].startswith(store + '-'))
        return
    require(doc['store'] == store and bool(doc['capturedAt']))
    expected = {(p['sku'], p['offer_id']): p['product_id'] for p in products}
    if kind in ('stock', 'price'):
        require(doc['command'] == kind + ' get' and len(rows) == len(expected)
                and {(r['sku'], r['offer_id']): r['id'] for r in rows} == expected)
        for r in rows:
            detail = r[kind]
            require(detail['product_id'] == r['id'] and detail['offer_id'] == r['offer_id'])
            if kind == 'stock':
                require(detail['stocks'] and all(s['sku'] == r['sku'] for s in detail['stocks']))
            else:
                require(type(detail['price']['price']) in (int, float))
    else:
        require(doc['command'] == 'order list' and meta['scheme'] == kind
                and meta['range'] == period and meta['pages'] >= 1)
        for r in rows:
            require(r['products'] and all((p['sku'], p['offer_id']) in expected for p in r['products']))


def arguments(kind, products, day):
    if kind == 'products':
        return ['api', 'call', synthetic.LIST, '--filter', '{"visibility":"ALL"}',
                '--limit', '1', '--all']
    if kind in ('stock', 'price'):
        args = [kind, 'get']
        for product in products:
            args.extend(['--product-id', str(product['product_id'])])
        return args
    return ['order', 'list', '--scheme', kind, '--from', day, '--to', day,
            '--tz', 'Europe/Moscow', '--all']


def collect(home, ready, store, period):
    day = period['from']
    collected = 0
    folder = ready.parent / f'{store}-{day}'
    snapshots = folder / 'snapshots'
    snapshots.mkdir(parents=True, exist_ok=True)
    batch = folder / 'batch.json'
    products, hashes, counts = [], {}, {}
    for kind in ('products', *KINDS):
        path = (folder if kind == 'products' else snapshots) / (kind + '.json')
        cached = path.exists()
        if cached:
            doc = json.loads(path.read_bytes())
        else:
            require(not batch.exists() and not ready.exists())
            args = arguments(kind, products, day)
            doc = decode(*synthetic.invoke(home, store, day, args))
            collected += 1
        validate(doc, kind, store, period, products)
        if not cached:
            save(path, doc)
        hashes[kind] = digest(path)
        counts[kind] = len(doc['items'])
        if kind == 'products':
            products = doc['items']
        elif kind == 'stock':
            counts[kind] = sum(len(r['stock']['stocks']) for r in doc['items'])
        elif kind in ('fbs', 'fbo'):
            counts[kind] = sum(len(r['products']) for r in doc['items'])
    require({p.stem for p in snapshots.glob('*.json')} == set(KINDS))
    # Bind even empty order snapshots to the receipt via the batch digest.
    payload = {'store': {'name': store, 'currency': 'RUB'}, 'createdAt': day,
               'products': products, 'pilot_sources': hashes}
    if batch.exists():
        require(json.loads(batch.read_bytes()) == payload)
    else:
        save(batch, payload)
    return batch, counts, hashes, collected


def ingest(command, home, batch, snapshots, lock_fd):
    # If the collector exits mid-import, keep the lock through child exit.
    result = subprocess.run([*command, 'ingest', '--batch', batch, '--cli-snapshots', snapshots],
                            cwd=home, env={'HOME': str(home), 'OZON_DATA_HOME': str(home),
                                           'TMPDIR': str(home)}, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=20, pass_fds=(lock_fd,))
    require(result.returncode == 0)
    return json.loads(result.stdout)


def receipt(db, store, batch, expected, hashes):
    if not db.exists():
        return None
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
        # A crash may leave an empty file before the first schema transaction.
        if not conn.execute("select 1 from sqlite_master where type='table'").fetchone():
            return None
        runs = conn.execute('select run_id, batch_sha256, finished_at, summary_json '
                            'from ingest_runs where store=? and batch_path=?',
                            (store, batch.parent.name + '/' + batch.name)).fetchall()
        if not runs:
            return None
        require(len(runs) == 1)
        run, fingerprint, finished, raw = runs[0]
        require(finished and digest(batch) == fingerprint)
        summary = json.loads(raw)
        bindings = conn.execute('select count(*) from binding_history where store=? '
                                'and run_id=? and batch_sha256=?', (store, run, fingerprint)).fetchone()[0]
        rows = conn.execute('select kind, scheme, source_sha256 from cli_observations '
                            'where store=? and run_id=? and batch_sha256=?', (store, run, fingerprint))
        actual = Counter((scheme if kind == 'order' else kind, source) for kind, scheme, source in rows)
        count = bindings + actual.total()
        require(bindings == expected['products'])
        require(actual == Counter({(k, hashes[k]): expected[k] for k in KINDS}))
        require(summary == {'run_id': run, 'inserted': count, 'confirmed': count,
                            'errors': 0, 'warnings': 0})
        return summary


@dataclass(frozen=True)
class _Pilot:
    home: Path
    importer: tuple[str, ...]

    @property
    def db(self):
        return self.home / 'db/ozon.sqlite3'

    def run(self, as_of=AS_OF):
        period = windows.window({'complete_days': 1}, now=as_of)
        day = period['from']
        result = {'day': day, 'collected': 0, 'ingested': 0, 'stores': {}}
        with (self.home / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ready = self.home / day / 'ready.json'
            for store in synthetic.STORES:
                batch, counts, hashes, collected = collect(self.home, ready, store, period)
                result['collected'] += collected
                confirmed = receipt(self.db, store, batch, counts, hashes)
                if confirmed is None:
                    require(not ready.exists())
                    summary = ingest(self.importer, self.home, batch, batch.parent / 'snapshots', lock.fileno())
                    confirmed = receipt(self.db, store, batch, counts, hashes)
                    require(confirmed is not None and confirmed == summary)
                    result['ingested'] += 1
                result['stores'][store] = dict(counts, run_id=confirmed['run_id'])
            result['new_ready'] = not ready.exists()
            if result['new_ready']:
                save(ready, result['stores'])
            else:
                require(json.loads(ready.read_bytes()) == result['stores'])
            return result


@contextmanager
def rehearsal(*, importer=None):
    if importer is None:
        binary = runtime_config.data_bin()
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise FileNotFoundError('Set OZON_DATA_BIN to an executable ozondata path')
        importer = (str(binary),)
    require(type(importer) is tuple and importer and Path(importer[0]).is_absolute())
    with TemporaryDirectory(prefix='ozon-offline-') as tmp:
        yield _Pilot(Path(tmp).resolve(), importer)
