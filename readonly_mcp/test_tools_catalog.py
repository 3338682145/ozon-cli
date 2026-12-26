"""Offline inventory regressions: no MCP process, network or real credentials."""
import copy
import json
import unittest
from unittest.mock import patch

import readonly_mcp as adapter
from readonly_mcp import tools_catalog as catalog


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.entered = False
        self.closed = False
        self.enter_error = None
        self.exit_error = None

    def __enter__(self):
        if self.enter_error:
            raise self.enter_error
        self.entered = True
        return self

    def __exit__(self, *args):
        self.closed = True
        if self.exit_error:
            raise self.exit_error

    def rpc(self, method, params):
        if not self.entered:
            raise AssertionError('session not initialized')
        if method != 'tools/list':
            raise AssertionError('non-list RPC forbidden')
        self.calls.append((method, copy.deepcopy(params)))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return copy.deepcopy(response)

    def tool(self, *args):
        raise AssertionError('tools/call forbidden')


class InventoryTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict('os.environ', {'OZON_CLI_STORE': 'demo',
                         'OZON_CLIENT_ID': 'synthetic', 'OZON_API_KEY': 'synthetic'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.session = FakeSession([])
        self.factory = patch.object(adapter, '_TRANSPORT_FACTORY', return_value=self.session).start()
        self.addCleanup(patch.stopall)

    def run_pages(self, pages):
        self.session.responses = pages
        result = catalog.inventory('demo')
        self.assertEqual(set(result), {'status', 'tools', 'count', 'pages',
                                       'missing_reasons', 'source'})
        self.assertEqual(result['source'], 'mcp_tools_list')
        self.assertEqual(result['count'], len(result['tools']))
        self.assertTrue(self.session.closed)
        return result

    def test_sorted_names_only_and_opaque_pagination(self):
        result = self.run_pages([
            {'tools': [{'name': 'ozon_z', 'description': 'SECRET_DESCRIPTION',
                        'inputSchema': {'secret': 'SECRET_SCHEMA'}}],
             'nextCursor': 'SECRET_CURSOR', 'account': 'SECRET_ACCOUNT'},
            {'tools': [{'name': 'ozon_A2_x'}], 'nextCursor': None}])
        self.assertEqual(result, {'status': 'ok', 'tools': ['ozon_A2_x', 'ozon_z'],
                         'count': 2, 'pages': 2, 'missing_reasons': [],
                         'source': 'mcp_tools_list'})
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertEqual(self.session.calls, [('tools/list', {}),
                          ('tools/list', {'cursor': 'SECRET_CURSOR'})])
        self.factory.assert_called_once_with()

    def test_empty_catalog_is_success(self):
        result = self.run_pages([{'tools': []}])
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['pages'], 1)
        self.assertEqual(result['tools'], [])

    def test_invalid_names_explicitly_missing_never_echoed(self):
        bad = ['', 'ozon_', 'other_tool', 'ozon_a-b', 'ozon_é',
               'ozon_a\n', 'ozon_a.b', 'ozon_' + 'a' * 124, None, 12]
        result = self.run_pages([{'tools': [{'name': name} for name in bad]
                                  + [None, {}, {'name': 'ozon_ok'}]}])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['tools'], ['ozon_ok'])
        self.assertEqual(result['missing_reasons'], ['invalid_tool_name'])

    def test_name_length_boundary(self):
        name = 'ozon_' + 'a' * 123
        result = self.run_pages([{'tools': [{'name': name}]}])
        self.assertEqual(result['tools'], [name])
        self.assertEqual(result['status'], 'ok')

    def test_duplicate_names_are_partial_and_unique(self):
        result = self.run_pages([
            {'tools': [{'name': 'ozon_a'}, {'name': 'ozon_a'}], 'nextCursor': 'a'},
            {'tools': [{'name': 'ozon_a'}]}])
        self.assertEqual(result['tools'], ['ozon_a'])
        self.assertEqual(result['missing_reasons'], ['duplicate_tool_name'])
        self.assertEqual(result['status'], 'partial')

    def test_cursor_cycle_stops_without_retry(self):
        result = self.run_pages([
            {'tools': [], 'nextCursor': 'a'}, {'tools': [], 'nextCursor': 'b'},
            {'tools': [], 'nextCursor': 'a'}])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['missing_reasons'], ['repeated_next_cursor'])
        self.assertEqual(len(self.session.calls), 3)

    def test_invalid_cursor_stops(self):
        for cursor in ('', True, 1, [], {}, 'x\n', 'x\x7f', 'x' * 1025):
            with self.subTest(cursor=repr(cursor)):
                self.session = FakeSession([])
                self.factory.return_value = self.session
                result = self.run_pages([{'tools': [], 'nextCursor': cursor}])
                self.assertEqual(result['status'], 'partial')
                self.assertEqual(result['missing_reasons'], ['invalid_next_cursor'])
                self.assertEqual(len(self.session.calls), 1)

    def test_page_bound(self):
        pages = [{'tools': [], 'nextCursor': str(i)} for i in range(catalog._MAX_PAGES)]
        result = self.run_pages(pages)
        self.assertEqual(result['pages'], catalog._MAX_PAGES)
        self.assertEqual(len(self.session.calls), catalog._MAX_PAGES)
        self.assertEqual(result['missing_reasons'], ['tools_page_limit_exceeded'])
        self.assertEqual(result['status'], 'partial')

    def test_oversized_page_is_blocked(self):
        result = self.run_pages([{'tools': [{}] * (catalog._MAX_PAGE_TOOLS + 1)}])
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['pages'], 0)
        self.assertEqual(result['missing_reasons'], ['tools_page_limit_exceeded'])

    def test_malformed_page_and_transport_failure_no_retry(self):
        for page, reason in [(None, 'invalid_tools_page'), ({}, 'invalid_tools_page'),
                             ({'tools': {}}, 'invalid_tools_page'),
                             (adapter.AdapterError('SECRET'), 'mcp_tools_list_failed'),
                             (RuntimeError('SECRET'), 'mcp_tools_list_failed')]:
            for preceding in ([], [{'tools': [{'name': 'ozon_kept'}], 'nextCursor': 'a'}]):
                with self.subTest(page=repr(page), preceding=bool(preceding)):
                    self.session = FakeSession([])
                    self.factory.return_value = self.session
                    result = self.run_pages(preceding + [page])
                    self.assertEqual(result['status'], 'partial' if preceding else 'blocked')
                    self.assertEqual(result['missing_reasons'], [reason])
                    self.assertEqual(len(self.session.calls), len(preceding) + 1)
                    self.assertNotIn('SECRET', json.dumps(result))

    def test_identity_rejected_before_session(self):
        for store in ('other', '', ['demo'], None):
            with self.subTest(store=store):
                result = catalog.inventory(store)
                self.assertEqual(result['status'], 'blocked')
                self.assertEqual(result['missing_reasons'], ['store_mismatch'])
        with patch.dict('os.environ', {'OZON_API_KEY': ''}):
            result = catalog.inventory('demo')
        self.assertEqual(result['missing_reasons'], ['credentials_missing'])
        self.factory.assert_not_called()

    def test_initialization_and_cleanup_failures_are_sanitized(self):
        self.session.enter_error = RuntimeError('SECRET')
        result = catalog.inventory('demo')
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['missing_reasons'], ['mcp_tools_list_failed'])
        self.assertEqual(self.session.calls, [])
        self.session.enter_error = None
        self.session.exit_error = RuntimeError('SECRET')
        result = self.run_pages([{'tools': [{'name': 'ozon_kept'}]}])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['tools'], ['ozon_kept'])
        self.assertEqual(result['missing_reasons'], ['mcp_tools_list_failed'])


if __name__ == '__main__':
    unittest.main()
