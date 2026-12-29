"""Exercise the CLI over real pipes to a synthetic, offline MCP child."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import cli
import gateway


_INIT = """
import os, sys
sys.stdin.readline()
os.write(2, b'PRIVATE Authorization: Bearer PRIVATE API-Key: PRIVATE\\xff\\n')
"""
_INITIALIZED = """
print('{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05"}}', flush=True)
sys.stdin.readline()
"""
_READY = _INITIALIZED + "sys.stdin.readline()\n"
_SUCCESS = """
print('{"jsonrpc":"2.0","id":2,"result":{"structuredContent":{"methods":[]}}}', flush=True)
"""


class MCPDiagnostics(unittest.TestCase):
    def run_child(self, program, timeout=3, *, seller=False):
        spawn = subprocess.Popen
        children = []
        binding = {'OZON_API_KEY': 'PRIVATE'}
        args = ['api', 'search', 'demo']
        if seller:
            binding.update(OZON_CLI_STORE='demo', OZON_CLIENT_ID='synthetic')
            args = ['product', 'get', '--store', 'demo', '--sku', '101']

        def launch(argv, **kwargs):
            self.assertEqual(argv, ['/synthetic/mcp executable'])
            self.assertEqual(kwargs['env'], binding)
            self.assertTrue(kwargs['start_new_session'])
            self.assertFalse(kwargs.get('shell'))
            child = spawn([sys.executable, '-I', '-B', '-c', _INIT + program], **kwargs)
            children.append(child)
            return child

        out, err = io.StringIO(), io.StringIO()
        env = {**binding, 'OTHER_SECRET': 'PRIVATE'}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(gateway, '_TIMEOUT', timeout),
            patch('runtime_config.mcp_bin', return_value=Path('/synthetic/mcp executable')),
            patch('gateway.subprocess.Popen', side_effect=launch),
        ):
            code = cli.main(['--machine', *args], stdout=out, stderr=err)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)
        self.assertNotIn('PRIVATE', out.getvalue())
        self.assertEqual(err.getvalue(), '')
        result = json.loads(out.getvalue())
        self.assertEqual(code, result['exit_code'])
        self.assertEqual(result['complete'], code == 0)
        return [error['code'] for error in result['errors']]

    def test_failed_child_reports_only_fixed_categories(self):
        for text, code in [
            ('ModuleNotFoundError: No module named PRIVATE', 'mcp_launch_failed'),
            ('ssl.SSLCertVerificationError: CERTIFICATE_VERIFY_FAILED', 'mcp_certificate_error'),
            ('HTTP 401 Unauthorized', 'authentication_failed'),
            ('HTTP/1.1 403 Forbidden', 'permission_denied'),
            ('httpx.ReadTimeout: timed out', 'mcp_timeout'),
            ('unknown PRIVATE', 'mcp_disconnected'),
        ]:
            with self.subTest(code=code):
                self.assertEqual(self.run_child(f'os.write(2, {text.encode()!r})'), [code])

    def test_large_stderr_retains_only_last_4kib(self):
        noisy = _READY + "os.write(2, b'PRIVATE' * 500000)\n"
        self.assertEqual(self.run_child(noisy + "os.write(2, b'HTTP 401 Unauthorized')"),
                         ['authentication_failed'])
        self.assertEqual(self.run_child(noisy + "os.write(2, b'Unauthorized ' + b'x' * 4096)"),
                         ['mcp_disconnected'])
        self.assertEqual(self.run_child(noisy + _SUCCESS), [])

    def test_stderr_only_refines_generic_tool_errors(self):
        program = _READY + """
os.write(2, b'CERTIFICATE_VERIFY_FAILED PRIVATE')
print('{"jsonrpc":"2.0","id":2,"result":{"isError":true,"structuredContent":CONTENT}}', flush=True)
"""
        self.assertEqual(self.run_child(program.replace('CONTENT', '{}')), ['mcp_certificate_error'])
        self.assertEqual(self.run_child(program.replace('CONTENT', '{"status":403}')), ['permission_denied'])

    def test_successful_initialize_does_not_classify_next_failure(self):
        noisy = "os.write(2, b'PRIVATE' * 500000 + b' HTTP 401 Unauthorized')\n"
        self.assertEqual(self.run_child(noisy + _READY), ['mcp_disconnected'])

    def test_continuous_stderr_cannot_extend_deadline(self):
        program = """
import time
stop = time.monotonic() + 2
while time.monotonic() < stop:
    os.write(2, b'PRIVATE' * 4096)
"""
        self.assertEqual(self.run_child(program, timeout=0.3), ['mcp_timeout'])

    def test_seller_rejection_without_mcp_error_flag(self):
        contracts = json.loads(Path(__file__).with_name('contracts.json').read_bytes())
        description = contracts['methods']['ProductAPI_GetProductInfoList']
        program = _INITIALIZED + """
import json
for line in sys.stdin:
    request = json.loads(line)
    name = request['params']['name']
    if name == 'ozon_describe_method':
        body = DESCRIPTION
    else:
        assert name == 'ozon_call_method'
        os.write(2, b'CERTIFICATE_VERIFY_FAILED PRIVATE')
        body = {'ok': False, 'response': BODY}
    print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':{'structuredContent':body}}), flush=True)
"""
        for body, expected in [({}, 'mcp_certificate_error'), ({'status_code': 401}, 'authentication_failed')]:
            with self.subTest(body=body):
                script = program.replace('BODY', repr(body)).replace('DESCRIPTION', repr(description))
                self.assertEqual(self.run_child(script, seller=True), [expected])
