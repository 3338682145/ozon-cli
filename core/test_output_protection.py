"""Synthetic output collision regressions; no business adapters or credentials."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.cli import UsageError, _output_target, main


class OutputProtectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.source = self.root / "source.json"
        self.source.write_text('{"synthetic":true}', encoding="utf-8")
        self.original = self.source.read_bytes()
        environment = patch.dict(os.environ, {"OZON_CLI_CONFIG": str(self.root / "config.json")})
        environment.start()
        self.addCleanup(environment.stop)

    def test_all_known_input_options_protect_direct_and_hardlink_targets(self):
        alias = self.root / "hardlink.json"
        os.link(self.source, alias)
        keys = ("input", "fixture", "plan", "patch", "snapshot", "draft",
                "base_snapshot", "baseline", "expected", "mapping", "manifest",
                "evidence", "assets", "costs", "rates", "rules", "statement",
                "scenarios", "actual", "file", "files", "inbound_plan", "refs",
                "facts", "params_file", "basis", "form", "fx_source", "custom_file")
        for key in keys:
            for target in (self.source, alias):
                with self.subTest(key=key, target=target.name):
                    with self.assertRaises(UsageError):
                        _output_target({key: str(self.source), "out": str(target)}, self.state)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_row_files_share_normalization_lists_and_suffix_protection(self):
        alias = self.root / "row-hardlink.json"
        os.link(self.source, alias)
        rows = self.root / "rows.json"
        for key in ("basis", "form", "fx-source", "fx_source", "params-file",
                    "custom-file", "files", "snapshot", "costs"):
            for value in (str(self.source), [str(self.root / "other.json"), str(self.source)]):
                rows.write_text(json.dumps([{key: value}]), encoding="utf-8")
                for target in (self.source, alias):
                    with self.subTest(key=key, value=value, target=target.name):
                        with self.assertRaises(UsageError):
                            _output_target({"input": str(rows), "out": str(target)}, self.state)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_cli_repeated_file_values_are_all_protected(self):
        for key in ("basis", "form", "fx_source", "custom_file"):
            with self.subTest(key=key):
                with self.assertRaises(UsageError):
                    _output_target({key: [str(self.root / "unused"), str(self.source)],
                                    "out": str(self.source)}, self.state)

    def test_config_path_aliases_and_missing_config_are_protected(self):
        hardlink = self.root / "config-hardlink.json"
        symlink = self.root / "config-symlink.json"
        os.link(self.source, hardlink)
        symlink.symlink_to(self.source)
        with patch.dict(os.environ, {"OZON_CLI_CONFIG": str(self.source)}):
            for target in (self.source, hardlink, symlink):
                with self.subTest(target=target.name):
                    with self.assertRaises(UsageError):
                        _output_target({"out": str(target)}, self.state)
        missing = self.root / "missing-config.json"
        with patch.dict(os.environ, {"OZON_CLI_CONFIG": str(missing)}):
            with self.assertRaises(UsageError):
                _output_target({"out": str(missing)}, self.state)
        self.assertFalse(missing.exists())
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_finance_collisions_fail_before_handler_or_safety(self):
        for command, option in (("finance reconcile", "basis"),
                                ("price simulate", "form"),
                                ("finance profit", "fx-source")):
            for row_level in (False, True):
                with self.subTest(command=command, row_level=row_level):
                    handler = Mock(return_value={"status": "ok"})
                    registry = {command: {"id": "SYNTHETIC", "mode": "R", "help": "合成测试",
                                          "options": [option], "handle": handler}}
                    args = [*command.split(), "--out", str(self.source)]
                    if row_level:
                        rows = self.root / "rows.json"
                        rows.write_text(json.dumps([{option: str(self.source)}]), encoding="utf-8")
                        args += ["--input", str(rows)]
                    else:
                        args += ["--" + option, str(self.source)]
                    out, err = io.StringIO(), io.StringIO()
                    with patch("core.cli.execute") as execute:
                        code = main(args, registry=registry, stdout=out, stderr=err)
                    self.assertEqual(code, 2)
                    self.assertEqual(json.loads(out.getvalue())["error_type"], "parameter_error")
                    execute.assert_not_called()
                    handler.assert_not_called()
                    self.assertEqual(self.source.read_bytes(), self.original)

    def test_unrelated_output_and_nonfile_options_remain_allowed(self):
        target = self.root / "output.json"
        self.assertEqual(_output_target({"basis": str(self.source), "out": str(target)}, self.state), target)
        self.assertEqual(_output_target({"engine": str(self.source), "out": str(self.source)}, self.state), self.source)
        self.assertIsNone(_output_target({"basis": str(self.source)}, self.state))
        with self.assertRaises(UsageError):
            _output_target({"out": str(self.state / "record.json")}, self.state)
        with self.assertRaises(UsageError):
            _output_target({"out": str(self.root)}, self.state)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
