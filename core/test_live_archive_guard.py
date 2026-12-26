"""Synthetic routing regressions: forbidden local inputs never reach collectors."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.cli import main


LOCAL_OPTIONS = ('archive-kind', 'archive-store', 'basis', 'pad-days',
                 'fx-source', 'form', 'params-file', 'asset-dir', 'baseline')


class LiveArchiveGuardTests(unittest.TestCase):
    def invoke(self, command, extra, row=None):
        handler = Mock(return_value={'status': 'ok'})
        registry = {command: {'id': 'synthetic', 'mode': 'R', 'help': '合成',
                             'options': [*LOCAL_OPTIONS, 'scheme', 'source'], 'handle': handler}}
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            args = command.split() + ['--store', 'S', *extra]
            if row is not None:
                path = Path(directory) / 'rows.json'
                path.write_text(json.dumps([row]), encoding='utf-8')
                args += ['--input', str(path)]
            with patch('core.live_reads.collect') as live_collect, \
                    patch('core.cli.importlib.import_module') as importer:
                code = main(args, registry=registry, stdout=out, stderr=err)
            live_collect.assert_not_called()
            importer.assert_not_called()
        handler.assert_not_called()
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out.getvalue())['status'], 'blocked')

    def test_reported_fbo_export_without_snapshot(self):
        self.invoke('order export', [
            '--live', 'seller', '--scheme', 'fbo', '--from', '2026-01-02',
            '--to', '2026-01-03', '--tz', 'UTC',
            '--archive-kind', 'posting-window', '--basis', 'FBS.json'])

    def test_each_local_option_alone_blocks_all_live_providers(self):
        for provider in ('seller', 'ozondata', 'performance'):
            for name in LOCAL_OPTIONS:
                with self.subTest(provider=provider, name=name):
                    extra = ['--live', provider, '--' + name, 'local-value']
                    if provider == 'ozondata':
                        extra += ['--as-of', '2020-01-01T00:00:00Z']
                    self.invoke('order export', extra)

    def test_mcp_cli_and_row_local_options_block_before_import(self):
        for command in ('product show', 'product resolve', 'api call'):
            for name in LOCAL_OPTIONS:
                with self.subTest(command=command, name=name):
                    self.invoke(command, ['--source', 'mcp', '--' + name, 'local-value'])
                    for value in ('local-value', '', False, None):
                        self.invoke(command, ['--source', 'mcp'],
                                    {name: value})


if __name__ == '__main__':
    unittest.main()
