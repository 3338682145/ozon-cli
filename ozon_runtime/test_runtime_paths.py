"""Synthetic runtime configuration regressions; no external actions."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ozon_runtime import PathConfigError, get_path


class RuntimePathsTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / "paths.json"

    def configure(self, content):
        self.config.write_text(content, encoding="utf-8")
        self.config.chmod(0o600)
        os.environ["OZON_CLI_CONFIG"] = str(self.config)

    def assert_invalid(self, call, reason="invalid"):
        with self.assertRaises(PathConfigError) as caught:
            call()
        self.assertIsInstance(caught.exception, ValueError)
        self.assertEqual(str(caught.exception), "Invalid runtime path configuration")
        self.assertEqual(caught.exception.reason, reason)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_missing_and_path_default(self):
        self.assertIsNone(get_path("OZON_DATA_HOME"))
        self.assertEqual(get_path("OZON_DATA_HOME", Path("/synthetic/data")),
                         "/synthetic/data")

    def test_all_allowed_keys(self):
        keys = ["OZON_CLI_MCP_BIN", "OZON_CLI_MCP_ROOT", "OZON_DATA_HOME",
                "OZON_DATA_SCRIPT", "OZON_FINANCE_PROFIT_FILE", "OZON_AGENT_ROOT"]
        self.configure(json.dumps({key: "/synthetic/" + key for key in keys}))
        for key in keys:
            self.assertEqual(get_path(key), "/synthetic/" + key)

    def test_environment_precedes_invalid_config(self):
        os.environ["OZON_DATA_HOME"] = "/synthetic/env"
        os.environ["OZON_CLI_CONFIG"] = "/missing/config.json"
        self.assertEqual(get_path("OZON_DATA_HOME"), "/synthetic/env")

    def test_environment_explicit_empty_never_falls_back(self):
        self.configure('{"OZON_DATA_HOME":"/synthetic/config"}')
        os.environ["OZON_DATA_HOME"] = ""
        self.assert_invalid(lambda: get_path("OZON_DATA_HOME", "/fallback"),
                            reason="empty")

    def test_config_missing_key_uses_default(self):
        self.configure("{}")
        self.assertEqual(get_path("OZON_DATA_HOME", Path("/fallback")), "/fallback")

    def test_invalid_config_never_uses_default(self):
        for content in [
            "[]", "null", "42", "{broken", "",
            '{"OZON_DATA_HOME":"/a","OZON_DATA_HOME":"/b"}',
            '{"TOKEN":"secret-canary"}',
            '{"OZON_DATA_HOME":"/a","unknown":"/b"}',
            '{"OZON_DATA_HOME":null}', '{"OZON_DATA_HOME":[]}',
            '{"OZON_DATA_HOME":NaN}',
            '{"OZON_DATA_HOME":"relative"}',
            '{"OZON_DATA_HOME":"/a","OZON_DATA_SCRIPT":""}',
            '{"OZON_DATA_HOME":"/$HOME/data"}',
            '{"OZON_DATA_HOME":"/a/~user"}',
            '{"OZON_DATA_HOME":"/a\\u0000b"}',
        ]:
            with self.subTest(content=content):
                self.configure(content)
                self.assert_invalid(lambda: get_path("OZON_DATA_HOME", "/fallback"))

    def test_environment_and_defaults_require_absolute_literal_paths(self):
        for value, reason in [("", "empty"), ("relative", "relative"),
                              ("~/data", "relative"), ("/$HOME/data", "invalid"),
                              ("/a\x00b", "invalid")]:
            with self.subTest(value=repr(value)):
                with patch("ozon_runtime.os.environ", {"OZON_DATA_HOME": value}):
                    self.assert_invalid(lambda: get_path("OZON_DATA_HOME"), reason)
                self.assert_invalid(lambda: get_path("OZON_DATA_HOME", value))
        self.assert_invalid(lambda: get_path("OZON_DATA_HOME", b"/bytes"))

    def test_environment_relative_never_falls_back(self):
        self.configure('{"OZON_DATA_HOME":"/synthetic/config"}')
        os.environ["OZON_DATA_HOME"] = "relative-secret-canary"
        self.assert_invalid(lambda: get_path("OZON_DATA_HOME", "/fallback"),
                            reason="relative")

    def test_config_path_errors_have_invalid_reason(self):
        for value in ["", "relative-secret-canary", "/a\x00b"]:
            with self.subTest(value=repr(value)):
                with patch("ozon_runtime.os.environ", {"OZON_CLI_CONFIG": value}):
                    self.assert_invalid(lambda: get_path("OZON_DATA_HOME", "/fallback"))

    def test_error_type_has_fixed_redacted_message(self):
        error = PathConfigError()
        self.assertIsInstance(error, ValueError)
        self.assertEqual(error.reason, "invalid")
        self.assertEqual(str(error), "Invalid runtime path configuration")

    def test_unknown_keys_are_rejected(self):
        for key in ["TOKEN", "OZON_CLI_CONFIG", "", None, []]:
            with self.subTest(key=key):
                self.assert_invalid(lambda: get_path(key))

    def test_config_path_must_be_explicit_absolute_file(self):
        for value in ["", "paths.json", "/missing/synthetic-paths.json", self.temp.name]:
            with self.subTest(value=value):
                os.environ["OZON_CLI_CONFIG"] = value
                self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))

    def test_symlink_config_rejected(self):
        self.configure("{}")
        link = Path(self.temp.name) / "link.json"
        link.symlink_to(self.config)
        os.environ["OZON_CLI_CONFIG"] = str(link)
        self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))

    def test_insecure_permissions_rejected(self):
        for mode in [0o620, 0o602, 0o666]:
            with self.subTest(mode=oct(mode)):
                self.configure("{}")
                self.config.chmod(mode)
                self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))

    def test_other_owner_rejected(self):
        self.configure("{}")
        with patch("ozon_runtime.os.getuid", return_value=os.getuid() + 1):
            self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))

    def test_oversized_and_bad_encoding_rejected(self):
        self.configure(" " * 16385)
        self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))
        self.config.write_bytes(b"\xff")
        self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))

    def test_not_cached(self):
        self.configure('{"OZON_DATA_HOME":"/first"}')
        self.assertEqual(get_path("OZON_DATA_HOME"), "/first")
        self.configure('{"OZON_DATA_HOME":"/second"}')
        self.assertEqual(get_path("OZON_DATA_HOME"), "/second")
        os.environ["OZON_DATA_HOME"] = "/third"
        self.assertEqual(get_path("OZON_DATA_HOME"), "/third")

    def test_unrelated_config_value_is_validated(self):
        self.configure('{"OZON_DATA_HOME":"/valid","OZON_AGENT_ROOT":"bad"}')
        self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))

    def test_replaced_file_identity_rejected(self):
        self.configure("{}")
        actual = os.fstat

        def different_inode(fd):
            info = actual(fd)
            fields = list(info)
            fields[1] += 1
            return os.stat_result(fields)

        with patch("ozon_runtime.os.fstat", side_effect=different_inode):
            self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))

    def test_fifo_rejected_without_open(self):
        fifo = Path(self.temp.name) / "config.fifo"
        os.mkfifo(fifo, 0o600)
        os.environ["OZON_CLI_CONFIG"] = str(fifo)
        with patch("ozon_runtime.os.open") as opened:
            self.assert_invalid(lambda: get_path("OZON_DATA_HOME"))
            opened.assert_not_called()

    def test_regular_readonly_config_allowed(self):
        self.configure('{"OZON_DATA_HOME":"/synthetic/path with spaces"}')
        self.config.chmod(0o400)
        self.assertEqual(get_path("OZON_DATA_HOME"), "/synthetic/path with spaces")


if __name__ == "__main__":
    unittest.main()
