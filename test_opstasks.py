"""Offline tests only: never run the engine or inspect real tasks."""
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import opstasks


class OpsTasksTests(unittest.TestCase):
    AT = "2026-01-02T03:04:05+03:00"

    def invoke(self, args=None, command="ops tasks", payload=None, failure=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        response = subprocess.CompletedProcess([], 0, json.dumps(
            {"tasks": []} if payload is None else payload).encode(), b"")
        with patch.object(opstasks, "_paths", return_value=(
                Path("/synthetic/engine.py"), Path("/synthetic/tasks.sqlite3"))), \
                patch.object(opstasks.subprocess, "run", return_value=response,
                             side_effect=failure) as transport:
            code = opstasks.run(command, ["--store", "demo", "--as-of", self.AT]
                                if args is None else args,
                                io.StringIO("must not be read"), stdout, stderr,
                                {"SECRET": "not-forwarded", "PYTHONPATH": "unsafe"})
        return code, stdout.getvalue(), stderr.getvalue(), transport

    def test_fixed_read_only_command(self):
        code, output, error, transport = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["status"], "no_data")
        self.assertEqual(error, "")
        args, kwargs = transport.call_args
        self.assertEqual(args[0], [sys.executable, "-IB", "/synthetic/engine.py",
                                  "--db", "/synthetic/tasks.sqlite3", "--mode", "live",
                                  "--at", self.AT, "inspect"])
        self.assertEqual(kwargs["env"], opstasks.CHILD_ENV)
        self.assertNotIn("SECRET", kwargs["env"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], opstasks.TIMEOUT)

    def test_exact_filters_and_whitelist(self):
        payload = {"tasks": [
            {"id": "a", "store": "demo", "sku": "007", "status": "open",
             "events": "secret", "audit": "secret", "triggers": "secret",
             "owner": {"token": "secret"}},
            {"id": "b", "store": "demo2", "sku": "007"},
            {"id": "c", "store": "demo", "sku": "7"},
            {"id": "d", "store": "demo", "sku": 7},
        ], "audit": "secret"}
        code, text, _, _ = self.invoke(["--store", "demo", "--sku", "007"], payload=payload)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["tasks"], [
            {"id": "a", "store": "demo", "sku": "007", "status": "open"}])
        self.assertNotIn("secret", text)

    def test_usage_never_starts_engine(self):
        cases = [[], ["--store", "demo", "--store", "other"],
                 ["--store", "demo", "--sku", "1", "--sku", "2"],
                 ["--store", "demo", "--as-of", "2026-01-02T03:04:05"],
                 ["--store", "demo", "--as-of", "2026-01-02T03:04:05+03:99"],
                 ["--store", "demo", "--as-of", "2026-02-30T03:04:05Z"],
                 ["--store", "demo", "--db", "/bad"], ["--store", "demo", "apply"],
                 ["--store", "demo", "--mode", "live"]]
        for args in cases:
            with self.subTest(args=args):
                code, text, _, transport = self.invoke(args)
                self.assertEqual(code, 2)
                self.assertEqual(text, "")
                transport.assert_not_called()

    def test_engine_failures_are_sanitized(self):
        for failure in [OSError("secret"), subprocess.TimeoutExpired("secret", 1)]:
            code, output, error, _ = self.invoke(failure=failure)
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(output)["complete"])
            self.assertNotIn("secret", output + error)

    def test_bad_shapes_fail_not_empty_success(self):
        for data in [{}, {"tasks": {}}, {"tasks": [None]}, []]:
            code, output, _, _ = self.invoke(payload=data)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output)["status"], "unavailable")

    def test_raw_failures_not_exposed(self):
        for response in [subprocess.CompletedProcess([], 1, b"secret", b"secret"),
                         subprocess.CompletedProcess([], 0, b"not json secret", b""),
                         subprocess.CompletedProcess([], 0, b'{"tasks":[],"tasks":[]}', b""),
                         subprocess.CompletedProcess([], 0, b'{"tasks":[],"x":NaN}', b""),
                         subprocess.CompletedProcess([], 0, b"x" * (opstasks.MAX_BYTES + 1), b"")]:
            with patch.object(opstasks.subprocess, "run", return_value=response), \
                    patch.object(opstasks, "_paths", return_value=(
                        Path("/synthetic/engine.py"), Path("/synthetic/db"))):
                out, err = io.StringIO(), io.StringIO()
                code = opstasks.run("ops tasks", ["--store", "demo"], None, out, err, {})
                self.assertEqual(code, 1)
                self.assertNotIn("secret", out.getvalue() + err.getvalue())

    def test_health_stat_only(self):
        for exists in (True, False):
            with patch.object(Path, "is_file", return_value=exists), \
                    patch.object(Path, "open", side_effect=AssertionError("no reads")):
                code, output, _, transport = self.invoke([], command="ops health")
            transport.assert_not_called()
            self.assertEqual(code, 0 if exists else 1)
            data = json.loads(output)
            self.assertFalse(data["databaseOpened"])
            self.assertNotIn("tasks", data)

    def test_health_rejects_options(self):
        code, _, _, transport = self.invoke(["--store", "demo"], command="ops health")
        self.assertEqual(code, 2)
        transport.assert_not_called()

    def test_equals_and_timezone(self):
        code, output, _, _ = self.invoke(["--store=demo", "--as-of=2026-01-02T03:04:05Z"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["asOf"], "2026-01-02T03:04:05Z")


if __name__ == "__main__":
    unittest.main()
