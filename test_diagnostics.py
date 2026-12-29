"""Offline doctor tests; all discovery, local probes and replay are fakes."""
import io
import json
import unittest
from unittest.mock import patch

import diagnostics


class DiagnosticsTests(unittest.TestCase):
    args = ["--store", "demo", "--sku", "123", "--as-of", "2025-01-10T00:00:00Z", "--complete-days", "2"]

    def invoke(self, argv=(), report=None, replay=None, replay_code=0, build=None, checks=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        if report is None:
            report = {"complete": True, "items": [{"operation_id": "Read", "status": "ok"}], "errors": []}
        if replay is None:
            replay = {"tool": {"schemaVersion": "1"}, "status": "ok",
                      "coverage": {"requestedDays": 2, "presentDays": ["2025-01-08", "2025-01-09"], "missingDays": []}, "query": {"secret": "DO_NOT_PRINT"}}
        def fake_history(command, argv, stdin, stdout, stderr, environ):
            print("DO_NOT_PRINT")
            stderr.write("DO_NOT_PRINT")
            stdout.write(json.dumps(replay))
            return replay_code
        with patch.object(diagnostics, "_paths", return_value=(False, {
            "data_go": "go", "ozon_ops": "engine", "seller": "launcher"
        })), patch.object(diagnostics, "_readiness", return_value=checks or {
            "observations": {"status": "ok"}
        }), patch.object(diagnostics, "Gateway") as gateway, patch.object(
            diagnostics.contracts, "check", return_value=report
        ), patch.object(diagnostics, "_build", return_value=build or {"status": "available", "version": "sha256:123"}), patch.object(
            diagnostics.history, "run", side_effect=fake_history
        ) as history:
            code = diagnostics.run("doctor", list(argv), io.StringIO(), stdout, stderr, {"OZON_API_KEY": "DO_NOT_PRINT"})
        return code, stdout.getvalue(), stderr.getvalue(), gateway, history

    def test_no_scope_explicitly_not_checked(self):
        code, output, error, gateway, history = self.invoke()
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["data_coverage"], {"status": "not_checked"})
        history.assert_not_called()
        gateway.assert_called_once_with(None)
        self.assertNotIn("DO_NOT_PRINT", output)

    def test_contract_summary_drops_all_raw_errors_and_notes(self):
        report = {"complete": False, "items": [{"operation_id": "Old", "deprecated": True, "deprecation_note": "DO_NOT_PRINT"}],
                  "errors": [{"operation_id": "Read", "message": "DO_NOT_PRINT"}, {"code": "DO_NOT_PRINT"}]}
        code, output, _, _, _ = self.invoke(report=report)
        self.assertEqual(code, 1)
        summary = json.loads(output)["mcp"]
        self.assertEqual(summary["error_count"], 2)
        self.assertEqual(summary["error_operations"], ["Read"])
        self.assertEqual(summary["deprecated_operations"], ["Old"])
        self.assertNotIn("DO_NOT_PRINT", output)

    def test_coverage_uses_only_shared_adapter_and_projects(self):
        replay = {"tool": {"schemaVersion": "1", "secret": "DO_NOT_PRINT"}, "status": "ok",
                  "coverage": {"requestedDays": 2, "presentDays": ["2025-01-08"], "missingDays": ["2025-01-09"], "records": True,
                               "sources": ["DO_NOT_PRINT"], "private": 44},
                  "query": {"private": "DO_NOT_PRINT"}, "daily": ["DO_NOT_PRINT"]}
        code, output, error, _, history = self.invoke(self.args, replay=replay)
        self.assertEqual((code, error), (0, ""))
        args = history.call_args.args
        self.assertEqual(args[0:2], ("data coverage", self.args))
        result = json.loads(output)["data_coverage"]
        self.assertEqual(result["coverage"], {"requestedDays": 2, "presentDays": 1, "missingDays": 1})
        self.assertNotIn('"2025-01-09"', json.dumps(result["coverage"]))
        self.assertEqual(result["schema_version"], "1")
        self.assertEqual(result["window"]["from"], "2025-01-08")
        self.assertNotIn("DO_NOT_PRINT", output)

    def test_invalid_options_do_not_probe(self):
        for argv in (["--sku", "123"], self.args + ["--sku", "123"],
                     self.args + ["--unknown", "secret"], ["doctor"],
                     self.args[:-1] + ["0"], self.args[:-1] + ["367"],
                     ["--json", "--json"], ["--json=true"], ["--contracts=false"],
                     ["--contracts"] + self.args, ["--as-of", "2025-01-10T00:00:00Z"]):
            with self.subTest(argv=argv):
                code, output, error, gateway, history = self.invoke(argv)
                self.assertEqual((code, output), (2, ""))
                self.assertEqual(error, "Invalid doctor options.\n")
                gateway.assert_not_called()
                history.assert_not_called()

    def test_failures_nonzero(self):
        self.assertEqual(self.invoke(build={"status": "unavailable", "version": None})[0], 1)
        for status in ("partial", "no_data", "unexpected"):
            replay = {"status": status, "coverage": {}, "tool": {"schemaVersion": "1"}}
            self.assertEqual(self.invoke(self.args, replay=replay)[0], 1)
        self.assertEqual(self.invoke(self.args, replay_code=2)[0], 1)

    def test_failed_capability_is_not_overridden_by_available_builds(self):
        code, output, _, _, _ = self.invoke(checks={"observations": {"status": "failed"}})
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["status"], "failed")

    def test_scoped_readiness_failures_determine_doctor_exit(self):
        for checks in ({"profiles": {"status": "failed"}},
                       {"observation_tables": {"status": "failed", "kinds": {
                           "order": {"status": "not_collected"}}}}):
            code, output, _, _, _ = self.invoke(self.args, checks=checks)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output)["status"], "failed")

    def test_flags_and_contracts_only_alias(self):
        code, output, error, _, history = self.invoke(["--json"])
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["data_coverage"]["status"], "not_checked")
        history.assert_not_called()
        with patch.object(diagnostics, "_build", side_effect=AssertionError("unexpected probe")):
            stdout = io.StringIO()
            with patch.object(diagnostics, "_mcp", return_value={"status": "ok"}), \
                    patch.object(diagnostics, "_paths", return_value=(False, {})):
                code = diagnostics.run("doctor", ["--contracts", "--json"], io.StringIO(), stdout, io.StringIO(), {})
        self.assertEqual(code, 0)
        self.assertEqual(set(json.loads(stdout.getvalue())), {"read_only", "mcp", "status"})

    def test_default_cutoff_is_explicit_milliseconds_in_adapter(self):
        from datetime import datetime, timezone
        clock = datetime(2025, 1, 10, 12, 34, 56, 789123, tzinfo=timezone.utc)
        with patch.object(diagnostics, "_now", return_value=clock):
            code, output, _, _, history = self.invoke(["--store", "demo", "--sku", "123"])
        self.assertEqual(code, 0)
        argv = history.call_args.args[1]
        self.assertEqual(argv[argv.index("--as-of") + 1], "2025-01-10T12:34:56.789Z")
        self.assertEqual(json.loads(output)["data_coverage"]["decision_cutoff"], {
            "value": "2025-01-10T12:34:56.789Z", "source": "decision_time"})

    def test_partial_preserves_status_and_gap_counts(self):
        replay = {"status": "partial", "tool": {"schemaVersion": "1"},
                  "coverage": {"requestedDays": 2, "presentDays": ["2025-01-08"],
                               "missingDays": ["2025-01-09"]}, "gaps": ["DO_NOT_PRINT"]}
        code, output, _, _, _ = self.invoke(self.args, replay=replay)
        self.assertEqual(code, 1)
        result = json.loads(output)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data_coverage"]["status"], "partial")
        self.assertEqual(result["data_coverage"]["coverage"]["missingDays"], 1)
        self.assertNotIn("DO_NOT_PRINT", output)

    def test_counts_reject_business_and_malformed_dates(self):
        self.assertEqual(diagnostics._counts({"requestedDays": True, "presentDays": ["secret"],
                                             "missingDays": ["2025-02-30"], "records": 42}), {})
        self.assertEqual(diagnostics._counts({"requestedDays": 2, "presentDays": None, "missingDays": []}),
                         {"requestedDays": 2, "presentDays": 0, "missingDays": 0})

    def test_schema_evolution_top_level_version(self):
        replay = {"status": "ok", "coverage": {"requestedDays": 2}, "schema_version": 2}
        code, output, _, _, _ = self.invoke(self.args, replay=replay)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["data_coverage"]["schema_version"], 2)

    def test_exception_messages_are_not_exposed(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(diagnostics, "_paths", return_value=(False, {"data_go": "fake"})), patch.object(
            diagnostics, "_readiness", return_value={"observations": {"status": "failed"}}
        ), patch.object(diagnostics, "_build", return_value={"status": "available"}), patch.object(
            diagnostics, "Gateway", side_effect=RuntimeError("DO_NOT_PRINT")
        ), patch.object(diagnostics.history, "run", side_effect=RuntimeError("DO_NOT_PRINT")):
            code = diagnostics.run("doctor", self.args, io.StringIO(), stdout, stderr, {})
        self.assertEqual(code, 1)
        self.assertNotIn("DO_NOT_PRINT", stdout.getvalue() + stderr.getvalue())

    def test_installed_runtime_failure_blocks_entire_run_including_contracts(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        for argv in ([], self.args, ["--contracts", "--json"]):
            verify = Mock(side_effect=ValueError("DO_NOT_PRINT"))
            stdout, stderr = io.StringIO(), io.StringIO()
            with self.subTest(argv=argv), \
                    patch.object(diagnostics, "_paths", return_value=(True, {
                        "data_go": "go", "ozon_ops": "ops", "seller": "seller"})), \
                    patch.object(diagnostics.importlib, "import_module", return_value=SimpleNamespace(
                        verify_runtime=verify)), \
                    patch.object(diagnostics, "_mcp") as mcp, \
                    patch.object(diagnostics, "_build") as build, \
                    patch.object(diagnostics, "_coverage") as coverage, \
                    patch.object(diagnostics.history, "run") as history_run, \
                    patch.object(diagnostics.history, "probe_observations") as probe, \
                    patch.object(diagnostics.opstasks, "_inspect") as inspect, \
                    patch.object(diagnostics.seller, "_ready") as ready:
                code = diagnostics.run("doctor", argv, io.StringIO(), stdout, stderr, {})
            self.assertEqual((code, stderr.getvalue()), (1, ""))
            verify.assert_called_once_with()
            for mocked in (mcp, build, coverage, history_run, probe, inspect, ready):
                mocked.assert_not_called()
            result = json.loads(stdout.getvalue())
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["checks"]["runtime"], {"status": "failed"})
            for key in ("mcp", "data_coverage"):
                self.assertEqual(result[key], {"status": "not_checked"})
            self.assertTrue(all(item == {"status": "not_checked"}
                                for key, item in result["checks"].items() if key != "runtime"))
            self.assertTrue(all(item == {"status": "not_checked"}
                                for item in result["integrations"].values()))
            self.assertNotIn("DO_NOT_PRINT", stdout.getvalue())

    def test_installed_success_verifies_once_before_mcp_and_readiness(self):
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        for argv in ([], ["--contracts"]):
            events = []
            verify = Mock(side_effect=lambda: events.append("verify"))
            def mcp(**kwargs):
                self.assertEqual(kwargs.get("detailed", False), "--contracts" in argv)
                self.assertEqual(events, ["verify"])
                events.append("mcp")
                return {"status": "ok"}
            stdout = io.StringIO()
            with self.subTest(argv=argv), \
                    patch.object(diagnostics, "_paths", return_value=(True, {"data_go": "go"})), \
                    patch.object(diagnostics.importlib, "import_module", return_value=SimpleNamespace(
                        verify_runtime=verify)), \
                    patch.object(diagnostics, "_mcp", side_effect=mcp), \
                    patch.object(diagnostics, "_build", return_value={"status": "available"}), \
                    patch.object(diagnostics.history, "probe_observations", return_value=True), \
                    patch.object(diagnostics.seller, "_paths", return_value=(
                        Path("/fake/run"), Path("/fake/python"), Path("/fake/requirements"))), \
                    patch.object(diagnostics.seller, "_ready"), \
                    patch.object(diagnostics.opstasks, "_paths", return_value=(
                        Path("/fake/engine"), Path("/fake/db"))), \
                    patch.object(Path, "is_file", return_value=True):
                code = diagnostics.run("doctor", argv, io.StringIO(), stdout, io.StringIO(), {})
            self.assertEqual(code, 0)
            self.assertEqual(events, ["verify", "mcp"])
            verify.assert_called_once_with()
            self.assertEqual(json.loads(stdout.getvalue())["checks"]["runtime"], {"status": "ok"})

    def test_build_hashes_file_without_execution(self):
        import hashlib
        import stat
        from types import SimpleNamespace
        source = io.BytesIO(b"build")
        # BytesIO deliberately has no OS descriptor; supply the mocked fd.
        source.fileno = lambda: 9
        with patch.object(diagnostics.os, "open", return_value=9) as opened, patch.object(
            diagnostics.os, "fdopen", return_value=source
        ), patch.object(diagnostics.os, "fstat", return_value=SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_size=5)):
            result = diagnostics._build("fixed", True)
        self.assertEqual(result, {"status": "available", "version": "sha256:" + hashlib.sha256(b"build").hexdigest()[:16]})
        self.assertTrue(opened.call_args.args[1] & diagnostics.os.O_NOFOLLOW)


class ObservationWindowTests(unittest.TestCase):
    def test_default_boundary_explicit_seven_and_cutoff(self):
        import windows
        from datetime import datetime, timezone
        clock = datetime(2025, 1, 11, tzinfo=timezone.utc)
        for cutoff, today, first in (
                ("2025-01-09T20:59:59Z", "2025-01-09", "2025-01-02"),
                ("2025-01-09T21:00:00Z", "2025-01-10", "2025-01-03")):
            for explicit in (False, True):
                argv = ["--store", "demo", "--sku", "123", "--as-of", cutoff]
                if explicit:
                    argv += ["--complete-days", "7"]
                seen = {}
                def query(command, args, stdin, stdout, stderr, environ):
                    values = dict(zip(args[::2], args[1::2]))
                    kind = values["--kind"]
                    seen[kind] = values
                    hit = values["--to"] == today and kind in ("stock", "price")
                    stdout.write(json.dumps({"version": 2,
                        "status": "ok" if hit else "not_collected",
                        "items": [{}] if hit else [], "next_cursor": None}))
                    return 0
                with self.subTest(cutoff=cutoff, explicit=explicit), patch.object(
                        windows, "_now", return_value=clock), patch.object(
                        diagnostics.history, "run", side_effect=query):
                    options, resolved = diagnostics._options("doctor", argv)
                    report = diagnostics._observation_tables(options, resolved, None, {})
                self.assertEqual(report["status"], "failed")
                self.assertEqual(resolved["from"], first)
                for kind, values in seen.items():
                    extended = not explicit and kind in ("stock", "price")
                    self.assertEqual(values["--from"], first)
                    self.assertEqual(values["--to"], today if extended else resolved["to"])
                    self.assertEqual(values["--as-of"], cutoff)
                    actual = report["windows"][kind]
                    self.assertEqual(actual["as_of"], cutoff)
                    self.assertEqual(actual["to"], values["--to"])
                    self.assertEqual(actual["until"], cutoff if extended else resolved["until"])
                    self.assertEqual(report["kinds"][kind]["status"],
                                     "ok" if extended else "not_collected")
                with patch.object(windows, "_now", return_value=clock):
                    code, output, _, _, calls = DiagnosticsTests().invoke(argv)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output)["data_coverage"]["window"], resolved)
                self.assertIn("--complete-days", calls.call_args.args[1])

    def test_future_rejected_before_probes(self):
        import windows
        from datetime import datetime, timezone
        with patch.object(windows, "_now", return_value=datetime(2025, 1, 1, tzinfo=timezone.utc)):
            code, output, _, gateway, history = DiagnosticsTests().invoke(
                ["--store", "demo", "--sku", "123", "--as-of", "2025-01-02T00:00:00Z"])
        self.assertEqual((code, output), (2, ""))
        gateway.assert_not_called()
        history.assert_not_called()


class ReadinessTests(unittest.TestCase):
    def readiness(self, scoped=False, capability=True, table_status="empty", failure=None,
                  installed=False, environ=None):
        from pathlib import Path
        from types import SimpleNamespace
        options, resolved = diagnostics._options("doctor", DiagnosticsTests.args if scoped else [])
        def query(command, argv, stdin, stdout, stderr, environ):
            self.assertEqual(command, "data observations")
            self.assertEqual(argv[-2:], ["--sku", "123"] if "--sku" in argv else ["--limit", "1"])
            self.assertEqual(argv[argv.index("--limit") + 1], "1")
            stdout.write(json.dumps({"version": 2, "status": table_status,
                                     "items": [], "next_cursor": None}))
            return 0
        with patch.object(diagnostics.history, "probe_observations", create=True,
                          return_value=capability) as probe, \
                patch.object(diagnostics.history, "run", side_effect=query) as queries, \
                patch.object(diagnostics.history, "table_skus", return_value=["123"]) as roster, \
                patch.object(diagnostics.seller, "_paths", return_value=(Path("/fake/run.sh"),
                             Path("/fake/python"), Path("/fake/requirements.txt"))), \
                patch.object(diagnostics.seller, "_ready") as ready, \
                patch.object(diagnostics.seller, "_identity", wraps=diagnostics.seller._identity) as profiles, \
                patch.object(diagnostics.opstasks, "_paths", return_value=(Path("/fake/engine.py"), Path("/fake/tasks.db"))), \
                patch.object(diagnostics.opstasks, "_inspect", return_value=[{
                    "task": "CURRENT_TASK_DO_NOT_PRINT"}]) as inspect, \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(diagnostics.importlib, "import_module", return_value=SimpleNamespace(
                    verify_runtime=lambda: None)) as runtime:
            if failure == "seller":
                ready.side_effect = ValueError("DO_NOT_PRINT")
            elif failure == "profiles":
                profiles.side_effect = ValueError("DO_NOT_PRINT")
            elif failure == "ops":
                inspect.side_effect = ValueError("DO_NOT_PRINT")
            elif failure == "runtime":
                runtime.side_effect = ImportError("DO_NOT_PRINT")
            elif failure == "roster":
                roster.side_effect = ValueError("DO_NOT_PRINT")
            if environ is None:
                environ = {"OZON_CLI_STORE": "demo", "OZON_CLI_STORES": json.dumps({
                    "demo": {"account": "private_account", "shop_id": "9001", "host": "ru"}})}
            checks = diagnostics._readiness(options, resolved, None, environ, installed)
        return checks, probe, queries, roster, ready, inspect, runtime

    def test_capability_checked_without_scope_tables_are_not_claimed(self):
        checks, probe, queries, roster, ready, inspect, runtime = self.readiness()
        probe.assert_called_once_with(candidate=False)
        ready.assert_called_once()
        queries.assert_not_called()
        roster.assert_not_called()
        inspect.assert_not_called()
        runtime.assert_not_called()
        self.assertEqual(checks["observation_tables"], {"status": "not_checked"})
        self.assertEqual(checks["sku_roster"], {"status": "not_checked"})
        self.assertEqual(checks["profiles"], {"status": "not_checked"})
        self.assertEqual(self.readiness(capability=False)[0]["observations"]["status"], "failed")

    def test_scoped_checks_concrete_tables_and_roster_and_ops(self):
        checks, _, queries, roster, _, inspect, _ = self.readiness(scoped=True)
        self.assertEqual(checks["observation_tables"]["status"], "ok")
        self.assertEqual(queries.call_count, 4)
        self.assertEqual({call.args[1][3] for call in queries.call_args_list},
                         {"order", "ads", "stock", "price"})
        roster.assert_called_once_with("demo")
        inspect.assert_called_once()

    def test_ops_probes_current_utc_but_history_keeps_explicit_cutoff(self):
        from datetime import datetime, timedelta, timezone
        clock = datetime(2026, 5, 20, 15, 4, 5, 123456,
                         tzinfo=timezone(timedelta(hours=3)))
        with patch.object(diagnostics, "_now", return_value=clock):
            checks, _, queries, _, _, inspect, _ = self.readiness(scoped=True)
        self.assertEqual(inspect.call_args.args[2], "2026-05-20T12:04:05.123Z")
        self.assertEqual(checks["ops"], {
            "status": "ok", "database_checked": True, "time_scope": "current"})
        for call in queries.call_args_list:
            argv = call.args[1]
            self.assertEqual(argv[argv.index("--as-of") + 1], "2025-01-10T00:00:00Z")
            self.assertEqual(argv[argv.index("--from") + 1], "2025-01-08")
            self.assertEqual(argv[argv.index("--to") + 1], "2025-01-09")
        self.assertNotIn("2026-05-20", json.dumps(checks))
        self.assertNotIn("CURRENT_TASK_DO_NOT_PRINT", json.dumps(checks))
        with patch.object(diagnostics, "_now", return_value=clock):
            code, output, _, _, coverage = DiagnosticsTests().invoke(DiagnosticsTests.args)
        self.assertEqual(code, 0)
        argv = coverage.call_args.args[1]
        self.assertEqual(argv[argv.index("--as-of") + 1], "2025-01-10T00:00:00Z")
        self.assertNotIn("2026-05-20", output)
        self.assertNotIn("CURRENT_TASK_DO_NOT_PRINT", output)

    def test_missing_tables_fail_closed(self):
        for status in ("uninitialized", "not_collected", "unknown"):
            checks, _, queries, *_ = self.readiness(scoped=True, table_status=status)
            self.assertEqual(checks["observation_tables"]["status"], "failed")
            self.assertEqual(queries.call_count, 4)
            self.assertEqual(checks["observation_tables"]["kinds"], {
                kind: {"status": status if status != "unknown" else "failed"}
                for kind in ("order", "ads", "stock", "price")})

    def test_scoped_profile_requires_bound_complete_trusted_identity(self):
        entry = {"account": "private_account", "shop_id": "9001", "host": "ru"}
        valid = {"OZON_CLI_STORE": "demo", "OZON_CLI_STORES": json.dumps({"demo": entry})}
        self.assertEqual(self.readiness(scoped=True, environ=valid)[0]["profiles"], {"status": "ok"})
        cases = [{}, {"OZON_CLI_STORE": "demo"},
                 dict(valid, OZON_CLI_STORE="other"),
                 {"OZON_CLI_STORES": valid["OZON_CLI_STORES"]},
                 dict(valid, OZON_CLI_STORES=json.dumps({"other": entry}))]
        for field in entry:
            incomplete = dict(entry)
            del incomplete[field]
            cases.append(dict(valid, OZON_CLI_STORES=json.dumps({"demo": incomplete})))
        cases.append(dict(valid, OZON_CLI_STORES=json.dumps({"demo": dict(entry, host="invalid")})))
        for environ in cases:
            with self.subTest(environ=environ):
                checks = self.readiness(scoped=True, environ=environ)[0]
                self.assertEqual(checks["profiles"], {"status": "failed"})
                self.assertNotIn("private_account", json.dumps(checks))
                self.assertNotIn("9001", json.dumps(checks))

    def test_table_probes_preserve_each_state_and_suppress_rows_and_noise(self):
        from contextlib import redirect_stdout, redirect_stderr
        options, resolved = diagnostics._options("doctor", DiagnosticsTests.args)
        states = {"order": "uninitialized", "ads": "not_collected", "stock": "empty", "price": "ok"}
        def query(command, argv, stdin, stdout, stderr, environ):
            kind = argv[argv.index("--kind") + 1]
            self.assertEqual(argv[argv.index("--limit") + 1], "1")
            self.assertNotIn("--cursor", argv)
            print("DO_NOT_PRINT")
            stderr.write("DO_NOT_PRINT")
            stdout.write(json.dumps({"version": 2, "status": states[kind],
                "items": [{"secret": "DO_NOT_PRINT"}] if kind == "price" else [],
                "next_cursor": "DO_NOT_PRINT" if kind == "price" else None,
                "identity": "DO_NOT_PRINT"}))
            return 0
        output = io.StringIO()
        with patch.object(diagnostics.history, "run", side_effect=query) as queries, \
                redirect_stdout(output), redirect_stderr(output):
            report = diagnostics._observation_tables(options, resolved, None, {})
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(queries.call_count, 4)
        self.assertEqual(report, {"status": "failed", "kinds": {
            kind: {"status": state} for kind, state in states.items()},
            "windows": {kind: {**resolved, "as_of": options["as-of"]} for kind in states}})
        self.assertNotIn("DO_NOT_PRINT", json.dumps(report))

    def test_table_exception_does_not_skip_remaining_kinds(self):
        options, resolved = diagnostics._options("doctor", DiagnosticsTests.args)
        def query(command, argv, stdin, stdout, stderr, environ):
            if argv[argv.index("--kind") + 1] == "order":
                raise ValueError("DO_NOT_PRINT")
            stdout.write(json.dumps({"version": 2, "status": "empty", "items": [], "next_cursor": None}))
            return 0
        with patch.object(diagnostics.history, "run", side_effect=query) as queries:
            report = diagnostics._observation_tables(options, resolved, None, {})
        self.assertEqual(queries.call_count, 4)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["kinds"]["order"], {"status": "failed"})
        self.assertEqual(report["kinds"]["price"], {"status": "empty"})
        self.assertNotIn("DO_NOT_PRINT", json.dumps(report))

    def test_malformed_table_envelopes_fail_closed_for_every_kind(self):
        options, resolved = diagnostics._options("doctor", DiagnosticsTests.args)
        valid = {"version": 2, "status": "empty", "items": [], "next_cursor": None}
        cases = [dict(valid, version=True), dict(valid, version=1),
                 dict(valid, items={}), dict(valid, items=[{}, {}]),
                 dict(valid, next_cursor=False), dict(valid, next_cursor=""),
                 {key: value for key, value in valid.items() if key != "next_cursor"},
                 dict(valid, status="uninitialized", items=[{}])]
        for payload in cases:
            def query(command, argv, stdin, stdout, stderr, environ):
                stdout.write(json.dumps(payload))
                return 0
            with self.subTest(payload=payload), patch.object(
                    diagnostics.history, "run", side_effect=query) as queries:
                report = diagnostics._observation_tables(options, resolved, None, {})
            self.assertEqual(queries.call_count, 4)
            self.assertEqual(report["status"], "failed")
            self.assertTrue(all(item == {"status": "failed"} for item in report["kinds"].values()))

    def test_dependency_profile_roster_ops_and_runtime_fail_closed(self):
        for failure, name in (("seller", "seller_dependencies"), ("profiles", "profiles"),
                              ("roster", "sku_roster"), ("ops", "ops"), ("runtime", "runtime")):
            with self.subTest(failure=failure):
                checks = self.readiness(scoped=True, failure=failure, installed=True)[0]
                self.assertEqual(checks[name]["status"], "failed")
                self.assertNotIn("DO_NOT_PRINT", json.dumps(checks))
        self.assertEqual(self.readiness(installed=True)[0]["runtime"]["status"], "ok")

    def test_failed_runtime_does_not_launch_any_probe(self):
        checks, probe, queries, roster, ready, inspect, _ = self.readiness(
            scoped=True, installed=True, failure="runtime")
        self.assertEqual(checks["runtime"]["status"], "failed")
        for mocked in (probe, queries, roster, ready, inspect):
            mocked.assert_not_called()

    def test_ops_uses_current_interpreter(self):
        from pathlib import Path
        from types import SimpleNamespace
        ops = diagnostics.opstasks
        with patch.object(ops.sys, "executable", "/fake/current-python"), \
                patch.object(ops.subprocess, "run", return_value=SimpleNamespace(
                    returncode=0, stdout=b'{"tasks":[]}', stderr=b"")) as child:
            self.assertEqual(ops._inspect(Path("/fake/engine.py"), Path("/fake/tasks.db"),
                                          "2025-01-10T00:00:00Z"), [])
        self.assertEqual(child.call_args.args[0][0], "/fake/current-python")
        self.assertFalse(child.call_args.kwargs["shell"])

    def test_check_suppresses_output_and_exception_details(self):
        from contextlib import redirect_stdout, redirect_stderr
        def fail():
            print("DO_NOT_PRINT")
            raise RuntimeError("DO_NOT_PRINT")
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(diagnostics._check(fail), {"status": "failed"})
        self.assertEqual(output.getvalue(), "")

    def test_installed_paths_never_fall_back(self):
        from pathlib import Path
        import opstasks
        for root, marker in (("/bundle/releases/v2", False), ("/bundle/current", True)):
            with patch.object(Path, "resolve", return_value=Path(root) / "module.py"), \
                    patch.object(Path, "exists", return_value=marker), \
                    patch.object(Path, "home", return_value=Path("/fake-home")):
                installed, paths = diagnostics._paths()
                engine, _ = opstasks._paths()
            self.assertTrue(installed)
            self.assertEqual(paths["ozon_ops"], Path(root) / "deps/ops/engine.py")
            self.assertEqual(engine, paths["ozon_ops"])
            self.assertEqual(paths["seller"], Path(root) / "deps/seller/scripts/run.sh")
            self.assertEqual(paths["data_go"], Path("/fake-home/work/ozon-runtime/data/bin/ozondata"))

    @patch.dict("os.environ", {"HOME": "/layout-test"}, clear=True)
    def test_development_paths_unchanged(self):
        from pathlib import Path
        with patch.object(Path, "resolve", return_value=Path("/source/diagnostics.py")), \
                patch.object(Path, "exists", return_value=False), \
                patch.object(Path, "home", return_value=Path("/fake-home")):
            installed, paths = diagnostics._paths()
            engine, _ = diagnostics.opstasks._paths()
        self.assertFalse(installed)
        self.assertEqual(engine, Path("/fake-home/Workspace/OzonOps/engine.py"))
        self.assertEqual(paths["ozon_ops"], engine)


if __name__ == "__main__":
    unittest.main()
