"""Synthetic adapter regressions; not evidence of a live engine/platform run."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from finance import COMMANDS, handle
from finance import local_quote as quote


class QuoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.form = {
            'store': 'demo', 'sku': '001', 'source': 'synthetic',
            'form': dict({k: '0' for k in quote.NUMBERS}, **quote.ENUMS)}
        self.form['form'].update(seller_price='1000', buyer_ratio='0.9')
        self.path = self.root / 'form.json'
        self.options = {'store': 'demo', 'sku': '001', 'engine': 'ozon-agent',
                        'form': str(self.path)}
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.form), encoding='utf-8')

    def run_quote(self):
        return handle('price simulate', {}, self.options, {})

    def fake_engine(self, body=None):
        """Only synthetic test pins are replaced; production pins stay immutable."""
        files = {
            'engine/base.py': 'class BaseEngine:\n    def load_config(self):\n        raise AssertionError("unpatched")\n',
            'engine/profit_breakdown.py': 'from .base import BaseEngine\nCONFIG = BaseEngine().load_config()\n',
            'config/profit-breakdown.json': '{"synthetic": true}',
            'engine/profit_calculator.py': body or (
                'from engine.profit_breakdown import CONFIG\n'
                'def quote(form):\n'
                '    assert CONFIG == {"synthetic": True}\n'
                '    assert form["seller_price"] == "1000"\n'
                '    return {"profit": 1.25, "margin": 0.125, "payout": 8.0,\n'
                '            "seller_price": form["seller_price"], "breakdown": {},\n'
                '            "scenarios": [1, 2, 3, 4, 5]}\n')}
        pins = {}
        for rel, text in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
            pins[rel] = hashlib.sha256(text.encode()).hexdigest()
        return pins

    def test_registration(self):
        self.assertEqual(COMMANDS['price simulate']['mode'], 'R')
        self.assertIn('engine', COMMANDS['price simulate']['options'])
        self.assertIn('form', COMMANDS['price simulate']['options'])

    def test_requires_explicit_combination(self):
        for key in ('engine', 'form', 'sku'):
            with self.subTest(key=key), patch.dict(self.options):
                self.options.pop(key)
                with self.assertRaises(ValueError):
                    self.run_quote()
        for engine in ('other', True, ['ozon-agent', 'ozon-agent']):
            with self.subTest(engine=engine), patch.dict(self.options, engine=engine):
                with self.assertRaises(ValueError):
                    self.run_quote()

    def test_rejects_mixed_old_parameters(self):
        for key in ('scenarios', 'rates', 'costs', 'scheme', 'currency', 'ad_spend',
                    'return_rate', 'as_of', 'offer_id'):
            with self.subTest(key=key), patch.dict(self.options, {key: 'x'}):
                with self.assertRaises(ValueError):
                    self.run_quote()

    def test_rejects_scope_numeric_and_schema_errors(self):
        original = json.loads(json.dumps(self.form))
        for key, value in (('seller_price', 'NaN'), ('seller_price', 1000),
                           ('seller_price', '-1'), ('commission_pct', '101'),
                           ('buyer_ratio', '1.1'), ('scheme', 'fbo'),
                           ('seller_price', '1e1000')):
            with self.subTest(key=key, value=value):
                self.form = json.loads(json.dumps(original))
                self.form['form'][key] = value
                self.save()
                with self.assertRaises(ValueError):
                    self.run_quote()
        self.form = original
        self.form['sku'] = '1'
        self.save()
        with self.assertRaises(ValueError):
            self.run_quote()

    def test_missing_relative_and_tampered_root(self):
        for root, expected in (('', 'engine_path_unavailable'),
                               ('relative', 'engine_path_not_absolute'),
                               (str(self.root), 'engine_file_unavailable')):
            with self.subTest(root=root), patch.dict(os.environ, OZON_AGENT_ROOT=root):
                result = self.run_quote()
                self.assertEqual(result['status'], 'partial')
                self.assertIn(expected, result['missing_reasons'])
        pins = self.fake_engine()
        (self.root / 'engine/base.py').write_text('raise AssertionError("must not execute")')
        with patch.object(quote, 'PINS', pins), patch.dict(os.environ, OZON_AGENT_ROOT=str(self.root)):
            self.assertEqual(self.run_quote()['missing_reasons'], ['engine_sha256_mismatch'])

    def test_isolated_worker_normalizes_and_never_loads_init(self):
        pins = self.fake_engine()
        (self.root / 'engine/__init__.py').write_text('raise AssertionError("not namespace")')
        with patch.object(quote, 'PINS', pins), patch.dict(os.environ, OZON_AGENT_ROOT=str(self.root)):
            result = self.run_quote()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['profit'], '1.25')
        self.assertEqual(result['payout'], '8.0')
        self.assertEqual(result['maturity'], 'estimate')
        self.assertEqual(len(result['scenarios']), 5)
        self.assertFalse(result['source']['platform_verified'])
        self.assertEqual(result['writes_performed'], 0)
        self.assertFalse(list(self.root.rglob('*.pyc')))

    def test_worker_blocks_write_network_and_unpinned_import(self):
        target = self.root / 'forbidden.txt'
        bodies = [
            'def quote(form):\n    open(' + repr(str(target)) + ', "w").write("bad")\n',
            'import socket\ndef quote(form):\n    socket.socket()\n',
            'import engine.unreviewed\ndef quote(form):\n    return {}\n']
        for body in bodies:
            with self.subTest(body=body):
                pins = self.fake_engine(body)
                with patch.object(quote, 'PINS', pins), patch.dict(os.environ, OZON_AGENT_ROOT=str(self.root)):
                    self.assertEqual(self.run_quote()['status'], 'partial')
                self.assertFalse(target.exists())

    def test_worker_timeout_and_flags(self):
        with patch.dict(os.environ, OZON_AGENT_ROOT=str(self.root)), patch.object(
                quote.subprocess, 'run', side_effect=subprocess.TimeoutExpired('worker', 15)) as run:
            self.assertEqual(self.run_quote()['missing_reasons'], ['engine_timeout'])
            args, kwargs = run.call_args
            self.assertEqual(args[0][:3], [sys.executable, '-IB', '-c'])
            self.assertEqual(kwargs['env'], {})
            self.assertEqual(kwargs['cwd'], '/')

    def test_apply_rejected_before_worker(self):
        with patch.dict(self.options, apply=True), patch.object(quote.subprocess, 'run') as run:
            with self.assertRaises(ValueError):
                self.run_quote()
            run.assert_not_called()

    def test_real_cli_missing_root(self):
        # Real CLI route, synthetic form and absent engine; no production access.
        env = dict(os.environ)
        env.pop('OZON_AGENT_ROOT', None)
        result = subprocess.run([
            sys.executable, '-B', '-m', 'core', 'price', 'simulate',
            '--engine', 'ozon-agent', '--store', 'demo', '--sku', '001',
            '--form', str(self.path)], cwd=Path(__file__).resolve().parent.parent,
            env=env, capture_output=True, text=True, timeout=20)
        payload = json.loads(result.stdout)
        self.assertIn(result.returncode, (0, 4))
        item = payload['items'][0]
        self.assertEqual(item['status'], 'partial')
        self.assertIn('engine_path_unavailable', item['missing_reasons'])


if __name__ == '__main__':
    unittest.main()
