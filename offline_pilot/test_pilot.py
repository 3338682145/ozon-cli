"""Exercise the real CLI, OzonData and restart from another Python process."""
from contextlib import closing
from datetime import datetime
import fcntl
import subprocess
import sys
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from offline_pilot import pilot, synthetic


def lose_reply(job):
    ingest = pilot.ingest

    def interrupt(*args):
        ingest(*args)
        os._exit(75)

    with patch.object(pilot, 'ingest', interrupt):
        job.run()


class PilotTest(unittest.TestCase):
    def setUp(self):
        # Integration mode deliberately fails if the real dependency is unavailable.
        fixture = Path(__file__).resolve().with_name('fixture_importer.py')
        command = (sys.executable, '-IBS', str(fixture))
        integration = os.environ.get('OZON_PILOT_INTEGRATION') == '1'
        self.job = self.enterContext(pilot.rehearsal(importer=None if integration else command))
        self.home = self.job.home

    def test_missing_real_binary_never_falls_back_to_fixture(self):
        with patch.dict(os.environ, {'OZON_DATA_BIN': str(self.home / 'missing')}):
            with self.assertRaisesRegex(FileNotFoundError, 'OZON_DATA_BIN'), pilot.rehearsal():
                self.fail('must require a real importer')

    def test_empty_database_after_interruption_can_resume(self):
        self.job.db.parent.mkdir()
        self.job.db.touch()
        self.assertEqual(self.job.run()['ingested'], 2)

    def test_inflight_import_keeps_lock_when_collector_exits(self):
        # Simulate a live importer outlasting the parent's lock handle.
        children = []
        def detached(args, **kwargs):
            child = subprocess.Popen([sys.executable, '-B', '-c', 'import sys; sys.stdin.read()'],
                                     stdin=subprocess.PIPE, pass_fds=kwargs.get('pass_fds', ()))
            children.append(child)
            raise InterruptedError
        try:
            with patch.object(pilot.subprocess, 'run', detached), self.assertRaises(InterruptedError):
                self.job.run()
            with (self.home / 'lock').open('a') as handle:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            for child in children:
                child.communicate(timeout=10)
        self.assertEqual(self.job.run()['ingested'], 2)

    def test_commit_reply_lost_then_restart_and_repeat(self):
        child = multiprocessing.get_context('spawn').Process(target=lose_reply, args=(self.job,))
        child.start()
        child.join(30)
        self.assertEqual(child.exitcode, 75)
        self.assertFalse(list(self.home.rglob('ready.json')))
        with closing(sqlite3.connect(self.job.db.as_uri() + '?mode=ro', uri=True)) as db:
            self.assertEqual(db.execute('select count(*) from ingest_runs').fetchone(), (1,))
            result = self.job.run()
            self.assertTrue(result['new_ready'])
            self.assertEqual(result['collected'], 5)
            self.assertEqual(result['ingested'], 1)
            self.assertEqual(result['stores']['pilot-b']['fbo'], 0)
            with patch.object(synthetic, 'read', side_effect=AssertionError):
                repeat = self.job.run()
            self.assertFalse(repeat['new_ready'])
            self.assertEqual((repeat['collected'], repeat['ingested']), (0, 0))
            self.assertEqual(len(list(self.home.rglob('ready.json'))), 1)
            self.assertEqual(db.execute('select count(*) from ingest_runs').fetchone(), (2,))
            self.assertEqual(db.execute('select count(*) from binding_history').fetchone(), (4,))
            self.assertEqual(db.execute('select count(*) from cli_observations').fetchone(), (13,))
            rows = db.execute("select store, scheme, count(*) from cli_observations "
                              "where kind='order' group by store, scheme order by 1,2").fetchall()
            self.assertEqual(rows, [('pilot-a', 'fbo', 1), ('pilot-a', 'fbs', 2), ('pilot-b', 'fbs', 2)])

    def test_missing_page_or_repeated_cursor_never_creates_batch(self):
        original = synthetic.read
        for failure in ('missing', 'repeated', 'partial'):
            def fail(store, day, op, params):
                response = original(store, day, op, params)
                if op == synthetic.LIST:
                    if failure == 'partial':
                        response['result']['partial'] = True
                    else:
                        response['result']['total'] = 3
                    if failure == 'repeated':
                        response['result']['last_id'] = 'second'
                return response

            with self.subTest(failure=failure), patch.object(synthetic, 'read', fail):
                with self.assertRaises(ValueError):
                    self.job.run()
                self.assertFalse(self.job.db.exists())
                self.assertFalse(list(self.home.rglob('products.json')))
        self.assertEqual(self.job.run()['collected'], 10)

    def test_failed_second_store_retries_only_missing_command(self):
        original = synthetic.read

        def fail(store, day, op, params):
            if store == 'pilot-b' and op == 'PostingFboList':
                raise RuntimeError('synthetic-only')
            return original(store, day, op, params)

        with patch.object(synthetic, 'read', fail), self.assertRaises(ValueError):
            self.job.run()
        self.assertFalse(list(self.home.rglob('ready.json')))
        with patch.object(synthetic, 'read', wraps=original) as reads:
            result = self.job.run()
            self.assertEqual([call.args[2] for call in reads.call_args_list], ['PostingFboList'])
        self.assertEqual((result['collected'], result['ingested']), (1, 1))
        self.assertTrue(result['new_ready'])

    def test_wrong_store_and_projected_order_rejected(self):
        original = synthetic.invoke
        for fault in ('wrong_store', 'projection', 'wrong_window', 'wrong_scheme', 'incomplete'):
            def change(home, store, day, args):
                if args[:2] != ['order', 'list']:
                    return original(home, store, day, args)
                if fault == 'projection':
                    args += ['--status', 'delivered']
                code, result = original(home, store, day, args)
                self.assertEqual(code, 0)
                doc = result['data']
                if fault == 'wrong_store':
                    doc['store'] = 'pilot-b'
                elif fault == 'wrong_window':
                    doc['meta']['range']['to'] = '2026-01-02'
                elif fault == 'wrong_scheme':
                    doc['meta']['scheme'] = 'fbo'
                elif fault == 'incomplete':
                    doc['meta']['has_next'] = True
                return code, result

            with self.subTest(fault=fault), patch.object(synthetic, 'invoke', change):
                with self.assertRaises(ValueError):
                    self.job.run()
                self.assertFalse(self.job.db.exists())
                self.assertFalse(list(self.home.rglob('fbs.json')))
        self.assertEqual(self.job.run()['collected'], 7)

    def test_v1_requires_complete_success(self):
        original = synthetic.invoke
        for change in ({'version': True}, {'version': 2}, {'complete': False}, {'exit_code': 1},
                       {'ok': False}, {'errors': ['failed']}, {'projected': True}):
            def corrupt(*args):
                code, result = original(*args)
                return code, dict(result, **change)

            with self.subTest(change=change), patch.object(synthetic, 'invoke', corrupt):
                with self.assertRaises(ValueError):
                    self.job.run()
                self.assertFalse(self.job.db.exists())

    def test_readback_rejects_missing_observation(self):
        self.job.run()
        with closing(sqlite3.connect(self.job.db)) as db:
            db.execute("delete from cli_observations where store='pilot-a' and kind='price'")
            db.commit()
        with self.assertRaises(ValueError):
            self.job.run()

    def test_per_day_isolation_uses_moscow_yesterday(self):
        first = self.job.run(datetime.fromisoformat('2026-01-02T20:59:59+00:00'))
        second = self.job.run(datetime.fromisoformat('2026-01-02T21:00:00+00:00'))
        self.assertEqual(first['day'], '2026-01-01')
        self.assertEqual(second['day'], '2026-01-02')
        self.assertEqual(second['collected'], 10)
        self.assertEqual(second['ingested'], 2)
        self.assertEqual(self.job.run()['stores'], first['stores'])
        self.assertEqual(len(list(self.home.rglob('ready.json'))), 2)

    def test_two_processes_create_one_ready_and_one_pair_of_receipts(self):
        with multiprocessing.get_context('spawn').Pool(2) as pool:
            results = pool.map(self.job.run, [pilot.AS_OF, pilot.AS_OF])
        self.assertEqual(sorted((r['collected'], r['ingested'], r['new_ready']) for r in results),
                         [(0, 0, False), (10, 2, True)])
        self.assertEqual(results[0]['stores'], results[1]['stores'])
        with closing(sqlite3.connect(self.job.db.as_uri() + '?mode=ro', uri=True)) as db:
            self.assertEqual(db.execute('select count(*) from ingest_runs').fetchone(), (2,))

    def test_empty_order_evidence_is_bound_to_batch(self):
        self.job.run()
        path, = self.home.glob('*/pilot-b-*/snapshots/fbo.json')
        self.assertEqual(json.loads(path.read_bytes())['items'], [])
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaises(ValueError):
            self.job.run()
