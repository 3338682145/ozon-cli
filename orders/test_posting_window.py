"""Synthetic posting-window regressions; no network or production data."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from . import COMMANDS, handle
from .posting_archive import _read
from .posting_window import handle as window_handle


class PostingWindowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.o = dict(store='S', archive_store='S', archive_kind='posting-window',
            snapshot=self.save('fbo.json', []), basis=self.save('fbs.json', []),
            **{'from': '2026-01-02', 'to': '2026-01-03', 'tz': 'UTC', 'pad_days': '2'})

    def save(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def posting(self, number='P1', when='2026-01-02T00:00:00Z', quantity=3, sku=11):
        return dict(posting_number=number, in_process_at=when, status='delivered',
            products=[dict(sku=sku, quantity=quantity, offer_id='PRIVATE_PRODUCT', title='PRIVATE_TITLE')],
            customer={'name': 'PRIVATE_CUSTOMER'})

    def run_export(self, **kwargs):
        return handle('order export', {**self.o, **kwargs}, {}, {})

    def test_fbs_without_created_at_dedup_and_no_raw_text(self):
        p = self.posting()
        self.save('fbo.json', [p])
        self.save('fbs.json', [copy.deepcopy(p), self.posting('P2', quantity=2)])
        out = self.run_export()
        self.assertEqual(out['total_units'], 5)
        self.assertEqual(out['by_day']['2026-01-02']['units'], 5)
        self.assertEqual(out['by_sku']['11']['by_status']['delivered']['units'], 5)
        self.assertEqual(out['status'], 'partial')
        self.assertFalse(out['required_collection_window']['collection_completed'])
        self.assertNotIn('PRIVATE_', json.dumps(out))

    def test_conflicting_posting_excluded_not_first_wins(self):
        self.save('fbo.json', [self.posting()])
        self.save('fbs.json', [self.posting(quantity=4)])
        out = self.run_export()
        self.assertIsNone(out['total_units'])
        self.assertEqual(out['observed']['conflicting_postings'], 1)
        self.assertIn('conflicting_duplicate', out['missing_reasons'])

    def test_typed_duplicate_conflicts_in_both_orders(self):
        for invalid in (True, '1'):
            for reverse in (False, True):
                for same_archive in (False, True):
                    with self.subTest(invalid=invalid, reverse=reverse, same_archive=same_archive):
                        pair = [self.posting(quantity=1), self.posting(quantity=invalid)]
                        if reverse:
                            pair.reverse()
                        stable = self.posting('P2', quantity=2)
                        self.save('fbo.json', pair + [stable] if same_archive else [pair[0], stable])
                        self.save('fbs.json', [] if same_archive else [pair[1]])
                        out = self.run_export()
                        self.assertEqual(out['observed']['conflicting_postings'], 1)
                        self.assertEqual(out['observed']['target_postings'], 1)
                        self.assertEqual(out['known_units'], 2)
                        self.assertIsNone(out['total_units'])
                        self.assertIsNone(out['expanded_observation']['units'])
                        for bucket in (out['expanded_observation'],
                                       *out['by_day'].values(), *out['by_sku'].values()):
                            self.assertEqual(bucket['known_units'], 2)
                            self.assertIsNone(bucket['units'])
                            self.assertIsNone(bucket['by_status']['delivered']['units'])
                        self.assertIsNone(out['by_status']['delivered']['units'])
                        self.assertIn('conflicting_duplicate', out['missing_reasons'])

    def test_duplicate_object_key_order_is_irrelevant(self):
        p = self.posting(quantity=1)
        reordered = dict(reversed(list(p.items())))
        reordered['products'] = [dict(reversed(list(p['products'][0].items())))]
        for first, second in ((p, reordered), (reordered, p)):
            with self.subTest(first_keys=list(first)):
                self.save('fbo.json', [first])
                self.save('fbs.json', [second])
                out = self.run_export()
                self.assertEqual(out['observed']['conflicting_postings'], 0)
                self.assertEqual(out['observed']['target_postings'], 1)
                self.assertEqual(out['total_units'], 1)
                self.assertNotIn('conflicting_duplicate', out['missing_reasons'])

    def test_direct_call_protects_all_source_paths(self):
        statement = self.save('statement.json', {})
        options = {**self.o, 'statement': statement}
        for key in ('snapshot', 'basis', 'statement'):
            source = Path(options[key])
            before = source.read_bytes()
            hardlink = self.root / (key + '-hardlink.json')
            hardlink.hardlink_to(source)
            symlink = self.root / (key + '-symlink.json')
            symlink.symlink_to(source)
            for target in (source, hardlink, symlink):
                with self.subTest(key=key, target=target.name):
                    with self.assertRaisesRegex(ValueError, 'out 不得覆盖'):
                        window_handle('order export', {**options, 'out': str(target)}, {}, {})
                    self.assertEqual(source.read_bytes(), before)

    def test_window_boundaries_expanded_observation(self):
        self.save('fbs.json', [self.posting('A', '2025-12-31T00:00:00Z'),
            self.posting('B', '2026-01-03T23:59:59Z', 2),
            self.posting('C', '2026-01-05T23:59:59Z', 4),
            self.posting('D', '2026-01-06T00:00:00Z', 9)])
        out = self.run_export()
        self.assertEqual(out['total_units'], 2)
        self.assertEqual(out['expanded_observation']['units'], 9)
        self.assertEqual(out['observed']['outside_expanded_postings'], 1)
        self.assertEqual(out['required_collection_window']['from'], '2025-12-31')
        self.assertEqual(out['required_collection_window']['to'], '2026-01-05')

    def test_unknowns_never_imputed(self):
        for field in ('quantity', 'sku', 'in_process_at'):
            with self.subTest(field=field):
                p = self.posting()
                if field == 'in_process_at':
                    del p[field]
                else:
                    del p['products'][0][field]
                self.save('fbs.json', [p])
                out = self.run_export()
                self.assertIsNone(out['total_units'])
                self.assertNotEqual(out['missing_reasons'], [])

    def test_statement_bound_observed_residual(self):
        self.save('fbs.json', [self.posting()])
        statement = dict(store='S', **{'from': self.o['from'], 'to': self.o['to']},
                         records=[dict(sku=11, ordered_units=5)])
        path = self.save('analytics.json', statement)
        out = self.run_export(statement=path)['statement_comparison']
        self.assertEqual(out['residual'], -2)
        self.assertEqual(out['by_sku']['11']['residual'], -2)
        self.assertFalse(out['complete'])
        statement['store'] = 'OTHER'
        self.save('analytics.json', statement)
        with self.assertRaises(ValueError):
            self.run_export(statement=path)

    def test_reject_mixed_and_inapplicable_options(self):
        for key, value in (('fixture', ''), ('live', 'seller'), ('input', ''),
                           ('scheme', 'fbs'), ('sku', '11'), ('limit', '10'),
                           ('apply', False), ('as_of', '2026-01-03T00:00:00Z'),
                           ('archive_store', 'OTHER'), ('tz', 'Europe/Moscow')):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.run_export(**{key: value})
        with self.assertRaises(ValueError):
            handle('order export', self.o, {}, {'orders': {}})
        with self.assertRaises(ValueError):
            handle('order list', self.o, {}, {})
        with self.assertRaises(ValueError):
            handle('order export', self.o, {'basis': 'other.json'}, {})

    def test_reader_legacy_dict_contract_and_arrays(self):
        with self.assertRaises(ValueError):
            _read(self.o['snapshot'])
        self.assertEqual(_read(self.o['snapshot'], allow_array=True)[0], [])
        self.save('fbo.json', {})
        with self.assertRaises(ValueError):
            self.run_export()

    def test_out_cannot_clobber_basis_or_hardlink(self):
        with self.assertRaises(ValueError):
            self.run_export(out=self.o['basis'])
        alias = self.root / 'alias.json'
        alias.hardlink_to(self.o['basis'])
        with self.assertRaises(ValueError):
            self.run_export(out=str(alias))

    def test_symlinks_and_duplicate_json_keys_rejected(self):
        alias = self.root / 'link.json'
        alias.symlink_to(self.o['basis'])
        with self.assertRaises(ValueError):
            self.run_export(basis=str(alias))
        Path(self.o['basis']).write_text('[{"posting_number":"P","posting_number":"Q"}]')
        with self.assertRaises(ValueError):
            self.run_export()

    def test_registration_no_extra_command(self):
        self.assertNotIn('order posting-window', COMMANDS)
        for name in ('archive-store', 'basis', 'pad-days', 'statement'):
            self.assertIn(name, COMMANDS['order export']['options'])


if __name__ == '__main__':
    unittest.main()
