"""Test double for the ingest CLI. Only writes under an isolated rehearsal HOME."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['ingest'])
    parser.add_argument('--batch', required=True, type=Path)
    parser.add_argument('--cli-snapshots', required=True, type=Path)
    args = parser.parse_args()
    home = Path.cwd().resolve()
    if (not home.name.startswith('ozon-offline-') or str(home) != os.environ['HOME']
            or str(home) != os.environ['OZON_DATA_HOME'] or not args.batch.resolve().is_relative_to(home)
            or args.cli_snapshots.resolve() != args.batch.parent / 'snapshots'):
        parser.error('isolated rehearsal required')
    batch = json.loads(args.batch.read_bytes())
    run = uuid.uuid4().hex
    key = (batch['store']['name'], run, digest(args.batch))
    bindings = [key for _ in batch['products']]
    rows = []
    for path in sorted(args.cli_snapshots.glob('*.json')):
        source = digest(path)
        if batch['pilot_sources'][path.stem] != source:
            parser.error('source changed')
        for item in json.loads(path.read_bytes())['items']:
            if path.stem in ('fbs', 'fbo'):
                rows.extend((*key, 'order', path.stem, source) for _ in item['products'])
            elif path.stem == 'stock':
                rows.extend((*key, 'stock', '', source) for _ in item['stock']['stocks'])
            elif path.stem == 'price':
                rows.append((*key, 'price', '', source))
            else:
                parser.error('unexpected snapshot')
    count = len(rows) + len(bindings)
    summary = json.dumps(dict(run_id=run, inserted=count, confirmed=count, errors=0, warnings=0))
    db = home / 'db/ozon.sqlite3'
    db.parent.mkdir(exist_ok=True)
    with sqlite3.connect(db) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS ingest_runs '
                     '(store,run_id,batch_sha256,batch_path,finished_at,summary_json)')
        conn.execute('CREATE TABLE IF NOT EXISTS binding_history (store,run_id,batch_sha256)')
        conn.execute('CREATE TABLE IF NOT EXISTS cli_observations '
                     '(store,run_id,batch_sha256,kind,scheme,source_sha256)')
        conn.executemany('INSERT INTO binding_history VALUES (?,?,?)', bindings)
        conn.executemany('INSERT INTO cli_observations VALUES (?,?,?,?,?,?)', rows)
        conn.execute('INSERT INTO ingest_runs VALUES (?,?,?,?,?,?)',
                     (*key, args.batch.parent.name + '/batch.json', 1, summary))
    conn.close()
    print(summary)


if __name__ == '__main__':
    main()
