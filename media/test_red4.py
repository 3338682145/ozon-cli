"""Offline red-team regressions; reuse helpers without inheriting old tests."""
import copy
import unittest

from media import test_media as baseline


class Red4Tests(unittest.TestCase):
    setUp = baseline.MediaTests.setUp
    doc = baseline.MediaTests.doc
    bound = baseline.MediaTests.bound
    call = baseline.MediaTests.call
    preview = baseline.MediaTests.preview

    def test_audit_numeric_and_string_zero_have_identical_results(self):
        expected = self.doc('expected.json', self.bound(images=[self.a, self.b]))
        original = copy.deepcopy(self.data)
        numeric = self.call('audit', expected=expected, threshold=0)
        textual = self.call('audit', expected=expected, threshold='0')
        self.assertEqual(textual['threshold'], 0.0)
        self.assertEqual(numeric['threshold'], 0.0)
        self.assertEqual(numeric, textual)
        self.assertEqual(numeric['status'], 'ok')
        self.assertEqual(numeric['differences'], 0)
        self.assertEqual(self.data, original)

    def test_audit_omitted_threshold_defaults_to_point_nine(self):
        expected = self.doc('expected.json', self.bound(images=[self.a, self.b]))
        implicit = self.call('audit', expected=expected)
        explicit = self.call('audit', expected=expected, threshold='0.9')
        self.assertEqual(implicit['threshold'], 0.9)
        self.assertEqual(implicit, explicit)

    def test_rich_nested_undeclared_mixed_case_https_is_rejected(self):
        original = copy.deepcopy(self.data)
        for scheme in ('HTTPS', 'HtTpS'):
            for operation in ('set', 'restore'):
                with self.subTest(scheme=scheme, operation=operation):
                    url = scheme + '://example.invalid/undeclared.png'
                    rich = {
                        'references': [self.c],
                        'content': {'blocks': [{'image': {'src': url}}]},
                    }
                    manifest = self.doc('rich.json', self.bound(
                        rich=rich, current_version='v1'))
                    with self.assertRaises(ValueError):
                        self.call('rich', manifest=manifest, operation=operation)
                    self.assertEqual(self.data, original)

    def test_rich_declared_mixed_case_https_still_previews(self):
        for scheme in ('HTTPS', 'HtTpS'):
            for operation in ('set', 'restore'):
                with self.subTest(scheme=scheme, operation=operation):
                    url = scheme + '://example.invalid/declared.png'
                    rich = {
                        'references': [url],
                        'content': {'blocks': [{'image': {'src': url}}]},
                    }
                    manifest = self.doc('rich.json', self.bound(
                        rich=rich, current_version='v1'))
                    result = self.preview('rich', manifest=manifest, operation=operation)
                    self.assertEqual(result['after'], rich)
                    self.assertEqual(result['request']['field'], 'rich')
                    self.assertEqual(result['request']['value'], rich)

    def test_rich_lowercase_undeclared_https_remains_rejected(self):
        manifest = self.doc('rich.json', self.bound(rich={
            'references': [],
            'content': {'blocks': [{'image': self.c}]},
        }))
        with self.assertRaises(ValueError):
            self.call('rich', manifest=manifest, operation='set')


if __name__ == '__main__':
    unittest.main()
