"""Offline replay adapter tests: no executable, network or seller account."""
import copy
import io
import json
import subprocess
import unittest
from unittest.mock import patch

import history
import runtime_config
from pathlib import Path


class RuntimeLayoutTests(unittest.TestCase):
    @patch.dict("os.environ", {"HOME": "/layout-test"}, clear=True)
    def test_query_and_capability_paths_and_isolated_environment(self):
        from pathlib import Path
        self.assertEqual(runtime_config.data_bin(), Path.home() / "work/ozon-runtime/data/bin/ozondata")
        self.assertEqual(runtime_config.data_bin(True), Path.home() / "Data/ozon-replay/cli-candidate/bin/ozondata")
        home = Path("/synthetic-home")
        for candidate in (False, True):
            for arguments in (["sku", "123"], ["observations", "--store", "demo"],
                              ["observations", "--capabilities"]):
                with self.subTest(candidate=candidate, arguments=arguments), patch.object(
                        Path, "home", return_value=home), patch.dict(
                        "os.environ", {"OZON_DATA_HOME": "/untrusted", "SECRET": "excluded"}), patch.object(
                        history.subprocess, "run", return_value=subprocess.CompletedProcess(
                            [], 0, b'{"version":2,"pagination":true}')) as child:
                    if arguments == ["observations", "--capabilities"]:
                        self.assertTrue(history.probe_observations(candidate=candidate))
                    else:
                        history._go_process(arguments, candidate=candidate)
                binary = home / ("Data/ozon-replay/cli-candidate/bin/ozondata" if candidate else
                                 "work/ozon-runtime/data/bin/ozondata")
                self.assertEqual(child.call_args.args, ([str(binary)] + arguments,))
                self.assertEqual(child.call_args.kwargs["env"], {"OZON_DATA_HOME": str(
                    binary.parent.parent if candidate else
                    home / "Data/Ozon/databases/ozondata")})


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.args = ["--live", "ozondata", "--store", "demo", "--sku", "123",
                     "--from", "2026-01-01", "--to", "2026-01-02",
                     "--as-of", "2026-01-03T00:00:00+03:00"]
        self.window = {"from": "2026-01-01", "to": "2026-01-02", "timezone": "Europe/Moscow",
                       "since": "2026-01-01T00:00:00+03:00", "until": "2026-01-03T00:00:00+03:00",
                       "inclusive_dates": True, "today_partial": False}
        self.report = {"tool": {"schemaVersion": "1", "name": "ozondata-sku-pilot", "mode": "cli"},
                       "query": {"store": "demo", "sku": "123", "from": "2026-01-01",
                                 "to": "2026-01-02", "format": "json",
                                 "asOf": {"raw": "2026-01-03T00:00:00+03:00", "value": "2026-01-02T21:00:00Z"}},
                       "status": "ok", "coverage": {}, "gaps": [], "sources": [],
                       "unavailable": [], "daily": [{"date": "2026-01-01"}],
                       "keywords": {"items": []}, "captureEvents": [], "content": {}}

    def invoke(self, command="ops history", args=None, report=None, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        payload = self.report if report is None else report
        process = subprocess.CompletedProcess([], code, json.dumps(payload).encode())
        with patch.object(history, "resolve_window", return_value=self.window), patch.object(
            history.subprocess, "run", return_value=process
        ) as child:
            result = history.run(command, self.args if args is None else args, io.StringIO(), stdout,
                                 stderr, {"OZON_API_KEY": "NEVER_PASS", "PATH": "UNTRUSTED"})
        return result, stdout.getvalue(), stderr.getvalue(), child

    @patch.dict("os.environ", {"HOME": "/layout-test"}, clear=True)
    def test_fixed_read_only_process_and_clean_environment(self):
        code, output, error, child = self.invoke()
        self.assertEqual((code, error), (0, ""))
        self.assertTrue(json.loads(output)["read_only"])
        args, kwargs = child.call_args
        self.assertEqual(args[0], [str(runtime_config.data_bin()), "sku", "123", "--store", "demo",
                                   "--from", "2026-01-01", "--to", "2026-01-02",
                                   "--as-of", "2026-01-03T00:00:00+03:00", "--format", "json"])
        self.assertEqual(kwargs["env"], {"OZON_DATA_HOME": str(Path.home() / "Data/Ozon/databases/ozondata")})
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn("shell", kwargs)

    def test_partial_success_with_explicit_gap(self):
        report = copy.deepcopy(self.report)
        report.update(status="partial", gaps=[{"reason": "missing day"}])
        code, output, error, _ = self.invoke(report=report)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["gaps"], report["gaps"])
        self.assertIn("coverage_notice", json.loads(output))

    def test_no_data_exit_four_keeps_json(self):
        report = dict(self.report, status="no_data")
        code, output, error, _ = self.invoke(report=report, code=4)
        self.assertEqual((code, error), (4, ""))
        self.assertEqual(json.loads(output)["status"], "no_data")

    def test_daily_weekly_default_metrics_and_include(self):
        for command in ("ops daily", "ops weekly"):
            with self.subTest(command=command):
                code, output, _, _ = self.invoke(command)
                self.assertEqual(code, 0)
                data = json.loads(output)
                self.assertIn("daily", data)
                self.assertNotIn("keywords", data)
                self.assertNotIn("content", data)
                code, output, _, _ = self.invoke(command, self.args + ["--include", "keywords"])
                self.assertEqual(code, 0)
                self.assertIn("keywords", json.loads(output))
                self.assertNotIn("daily", json.loads(output))
                code, output, _, _ = self.invoke(command, self.args + ["--include", "history,ops_metrics,keywords"])
                self.assertEqual(code, 0)
                self.assertIn("content", json.loads(output))

    def test_query_schema_and_status_fail_closed(self):
        mutations = [
            ("query", "sku", "456"), ("query", "store", "other"),
            ("query", "from", "2025-01-01"), ("query", "to", "2026-01-01"),
            ("query", "format", "csv"), ("tool", "schemaVersion", 1),
        ]
        for section, key, value in mutations:
            report = copy.deepcopy(self.report)
            report[section][key] = value
            with self.subTest(section=section, key=key):
                code, output, _, _ = self.invoke(report=report)
                self.assertEqual((code, output), (2, ""))
        for status, code in (("ok", 4), ("partial", 4), ("no_data", 0), ("invented", 0)):
            self.assertEqual(self.invoke(report=dict(self.report, status=status), code=code)[0], 2)

    def test_cutoff_must_match_instant_not_spelling(self):
        self.assertEqual(self.invoke()[0], 0)
        report = copy.deepcopy(self.report)
        report["query"]["asOf"]["value"] = "2026-01-03T00:00:00Z"
        self.assertEqual(self.invoke(report=report)[0:2], (2, ""))

    def test_unknown_report_fields_not_forwarded(self):
        report = dict(self.report, unknown_private_field="not public")
        self.assertNotIn("unknown_private_field", json.loads(self.invoke(report=report)[1]))

    def test_bad_options_never_spawn(self):
        bad = [self.args + ["--store", "again"], self.args + ["--include", "history"],
               self.args + ["--days", "2"], self.args + ["--apply"],
               self.args + ["--live", "seller"], self.args[:-2],
               [x.replace("2026-01-01", "2026-02-30") for x in self.args],
               [x.replace("2026-01-01", "20260101") for x in self.args],
               [x.replace("2026-01-03T00:00:00+03:00", "2026-01-03T00:00:00") for x in self.args]]
        for args in bad:
            with self.subTest(args=args):
                code, output, _, child = self.invoke(args=args)
                self.assertEqual((code, output), (2, ""))
                child.assert_not_called()

    def test_relative_window_defaults_and_reject_ambiguity(self):
        base = self.args[:6] + self.args[-2:]
        for command, days in (("ops daily", "1"), ("ops weekly", "7")):
            options, _ = history.parse_options(command, base)
            self.assertEqual(options["complete-days"], days)
        for extra in (["--days", "0"], ["--days", "367"],
                      ["--days", "1", "--complete-days", "2"],
                      ["--include", "history,history"], ["--include", "unknown"]):
            with self.assertRaises(history.HistoryError):
                history.parse_options("ops daily", base + extra)

    def test_shared_window_receives_expected_keys(self):
        import types
        options, _ = history.parse_options("ops history", self.args)
        fake = unittest.mock.Mock(return_value=self.window)
        with patch.dict("sys.modules", {"windows": types.SimpleNamespace(window=fake)}):
            self.assertEqual(history.resolve_window(options), self.window)
        self.assertEqual(fake.call_args.args[0], {"from": "2026-01-01", "to": "2026-01-02",
                                                  "as_of": "2026-01-03T00:00:00+03:00"})

    def test_process_and_decode_failures_are_sanitized(self):
        options, _ = history.parse_options("ops history", self.args)
        failures = [subprocess.CompletedProcess([], 1, b"PRIVATE"),
                    subprocess.CompletedProcess([], 0, b"PRIVATE"),
                    subprocess.CompletedProcess([], 0, b'{"tool":{},"tool":{}}'),
                    subprocess.CompletedProcess([], 0, b"x" * (history.MAX_OUTPUT + 1))]
        for result in failures:
            with patch.object(history.subprocess, "run", return_value=result):
                with self.assertRaises(history.HistoryError) as raised:
                    history.fetch_history(options, self.window)
                self.assertNotIn("PRIVATE", str(raised.exception))
        for error in (OSError("PRIVATE"), subprocess.TimeoutExpired("PRIVATE", 30)):
            with patch.object(history.subprocess, "run", side_effect=error):
                with self.assertRaises(history.HistoryError) as raised:
                    history.fetch_history(options, self.window)
                self.assertNotIn("PRIVATE", str(raised.exception))


class ExpandedHistoryTests(unittest.TestCase):
    setUp = HistoryTests.setUp
    invoke = HistoryTests.invoke

    def test_commands_registered(self):
        for name in ("sku", "stock", "price", "coverage", "health"):
            self.assertIn("data " + name, history.COMMANDS)
        self.assertIn("ops review", history.COMMANDS)

    def test_normal_cutoff_and_complete_defaults(self):
        from datetime import datetime, timezone
        clock = datetime(2026, 1, 3, 12, 34, 56, 123456, timezone.utc)
        for command, count in (("data sku", "1"), ("ops daily", "1"),
                               ("ops weekly", "7"), ("ops review", "7")):
            with patch.object(history, "_now", return_value=clock):
                options, _ = history.parse_options(command, ["--store", "demo", "--sku", "123"])
            self.assertEqual(options["as-of"], "2026-01-03T12:34:56.123Z")
            self.assertEqual(options["cutoff-source"], "decision_time")
            self.assertEqual(options["complete-days"], count)
        for command in ("data sku", "ops daily", "ops weekly", "ops review"):
            with self.assertRaises(history.HistoryError):
                history.parse_options(command, ["--live", "ozondata", "--store", "demo", "--sku", "123"])

    def test_real_windows_moscow_and_including_today(self):
        from datetime import datetime, timezone
        import windows
        clock = datetime(2026, 1, 4, tzinfo=timezone.utc)
        clock_patch = patch.object(windows, "_now", return_value=clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        base = ["--store", "demo", "--sku", "123", "--as-of", "2026-01-03T00:30:00Z"]
        for command, first, last in (("ops daily", "2026-01-02", "2026-01-02"),
                                     ("ops weekly", "2025-12-27", "2026-01-02")):
            options, _ = history.parse_options(command, base)
            window = history.resolve_window(options)
            self.assertEqual((window["from"], window["to"]), (first, last))
            self.assertEqual(window["timezone"], "Europe/Moscow")
            self.assertFalse(window["today_partial"])
        options, _ = history.parse_options("ops daily", base + ["--days", "1"])
        window = history.resolve_window(options)
        self.assertEqual(window["to"], "2026-01-03")
        self.assertTrue(window["today_partial"])

    def test_real_go_fields_preserved_and_projections(self):
        report = copy.deepcopy(self.report)
        report.update(identity={"present": True, "store": "demo", "sku": "123"},
                      content={"present": True, "price": "124.00", "oldPrice": "150.00",
                               "currency": "RUB", "observedAt": "2026-01-02T10:00:00Z", "source": "synthetic"},
                      inventory={"present": True, "stock": 0},
                      coverage={"content": False}, conflicts=[{"reason": "different source values"}],
                      anomalies=[{"reason": "missing inventory observation"}])
        for command, field in (("data sku", "content"), ("data price", "content"),
                               ("data stock", "inventory"), ("data coverage", "coverage"),
                               ("data health", "coverage"), ("ops review", "content")):
            code, output, error, _ = self.invoke(command, report=report)
            self.assertEqual((code, error), (0, ""))
            data = json.loads(output)
            self.assertEqual(data[field], report[field])
            self.assertEqual(data["conflicts"], report["conflicts"])
            self.assertEqual(data["anomalies"], report["anomalies"])
            if command == "ops review":
                self.assertTrue(data["evidence_only"])

    def test_tool_identity_and_evidence_fail_closed(self):
        for tool_key, value in (("name", "other"), ("mode", "other"), ("schemaVersion", "2")):
            report = copy.deepcopy(self.report)
            report["tool"][tool_key] = value
            self.assertEqual(self.invoke(report=report)[0:2], (2, ""))
        for identity in ({"present": True, "store": "other", "sku": "123"},
                         {"present": True, "store": "demo", "sku": "456"},
                         {"present": True}, {"present": "true"}, []):
            self.assertEqual(self.invoke(report=dict(self.report, identity=identity))[0:2], (2, ""))
        for stamp in ("2026-01-03T00:00:00Z", "2026-01-01", "broken"):
            report = dict(self.report, content={"present": True, "observedAt": stamp})
            self.assertEqual(self.invoke(report=report)[0:2], (2, ""))
        report = copy.deepcopy(self.report)
        report["query"]["asOf"]["raw"] = "2026-01-03T12:00:00Z"
        self.assertEqual(self.invoke(report=report)[0:2], (2, ""))

    def test_absent_go_objects_are_not_filled(self):
        report = copy.deepcopy(self.report)
        report.update(status="no_data", identity={"present": False, "store": "", "sku": ""},
                      content={"present": False, "observedAt": ""},
                      inventory={"present": False}, gaps=[{"reason": "no observations"}])
        code, output, error, _ = self.invoke("data sku", report=report, code=4)
        self.assertEqual((code, error), (4, ""))
        data = json.loads(output)
        self.assertEqual(data["content"], report["content"])
        self.assertNotIn("price", data["content"])
        self.assertEqual(data["gaps"], report["gaps"])

    def test_health_presence_only(self):
        for present in (True, False):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(Path, "is_file", return_value=present), patch.object(
                    history.subprocess, "run") as child, patch.object(history, "resolve_window") as window:
                code = history.run("data health", [], io.StringIO(), out, err, {})
            self.assertEqual(code, 0 if present else 2)
            self.assertFalse(json.loads(out.getvalue())["database_checked"])
            child.assert_not_called()
            window.assert_not_called()

    @staticmethod
    def roster(store="demo"):
        rows = [(str(n), f"OFFER-{n}") for n in range(100, 106)]
        version, effective = "synthetic-1", "2025-01-01T00:00:00Z"
        digest = history._roster_digest(store, rows, version, effective)
        return (f"# SKU 档案\n\n店铺 `{store}`，广告包店铺标识 `OTHER`\n\n"
                f"SKU-ROSTER v1 store={store} version={version} effective={effective} "
                f"count={len(rows)} sha256={digest} confirmed=yes\n\n"
                "## SKU\n\n| SKU · offer_id | 当前工作方向 | 复查重点及缺口 |\n"
                "| --- | --- | --- |\n" + "".join(
                    f"| 合成商品 {sku} · {offer} | 核对证据 | 缺口待核 |\n" for sku, offer in rows))

    def test_authoritative_roster_validation(self):
        from unittest.mock import mock_open
        valid = self.roster()
        with patch.object(Path, "open", mock_open(read_data=valid)) as opened:
            self.assertEqual(history.table_skus("demo"), [str(n) for n in range(100, 106)])
            opened.assert_called_once_with(encoding="utf-8")
        invalid = [self.roster("other"), valid.replace("105 · OFFER-105", "100 · OFFER-105"),
                   valid.replace("OFFER-105", "OFFER-100"), valid.replace("105 ·", "invalid ·"),
                   valid.replace("| SKU · offer_id |", "| SKU |"),
                   valid.replace("| 合成商品 105", "\n| 合成商品 105"),
                   valid + "| 合成商品 106 · OFFER-106 | 证据 | 缺口 |\n"]
        for text in invalid:
            with patch.object(Path, "open", mock_open(read_data=text)):
                with self.assertRaises(history.HistoryError):
                    history.table_skus("demo")

    def test_roster_aggregation_same_cutoff_and_keeps_failures(self):
        from unittest.mock import mock_open
        calls = []
        def fetch(options, window):
            calls.append(dict(options))
            if options["sku"] == "101":
                raise history.HistoryError("Go history process failed.")
            report = copy.deepcopy(self.report)
            report["query"]["sku"] = options["sku"]
            if options["sku"] == "102":
                report.update(status="no_data", gaps=[{"reason": "absent"}])
                return report, 4
            return report, 0
        out, err = io.StringIO(), io.StringIO()
        with patch.object(Path, "open", mock_open(read_data=self.roster())), patch.object(
                history, "fetch_history", side_effect=fetch), patch.object(history, "resolve_window", return_value=self.window):
            code = history.run("ops review", ["--store", "demo"], io.StringIO(), out, err, {})
        self.assertEqual(code, 2)
        self.assertEqual(err.getvalue(), "")
        data = json.loads(out.getvalue())
        self.assertEqual(len(data["items"]), 6)
        self.assertEqual(data["items"][1]["status"], "error")
        self.assertEqual(data["items"][2]["gaps"], [{"reason": "absent"}])
        self.assertEqual(len({item["as-of"] for item in calls}), 1)
        self.assertTrue(data["evidence_only"])

    def test_daily_roster_partial_no_data_exit_contract(self):
        for statuses, expected in (
            (["partial"] * 3 + ["no_data"] * 3, 0),
            (["no_data"] * 6, 4),
            (["partial"] * 6, 0),
            (["ok"] + ["no_data"] * 5, 0),
            (["error"] + ["no_data"] * 5, 2),
        ):
            with self.subTest(statuses=statuses):
                def fetch(options, window):
                    index = int(options["sku"]) - 100
                    status = statuses[index]
                    if status == "error":
                        raise history.HistoryError("Replay unavailable.")
                    report = dict(self.report, status=status,
                                  gaps=[{"reason": "gap-" + options["sku"]}])
                    return report, 4 if status == "no_data" else 0
                out, err = io.StringIO(), io.StringIO()
                with patch.object(history, "table_skus", return_value=[str(n) for n in range(100, 106)]), patch.object(
                        history, "fetch_history", side_effect=fetch), patch.object(
                        history, "resolve_window", return_value=self.window):
                    code = history.run("ops daily", ["--store", "demo"], io.StringIO(), out, err, {})
                self.assertEqual((code, err.getvalue()), (expected, ""))
                data = json.loads(out.getvalue())
                self.assertEqual(data["status"], "no_data" if expected == 4 else "partial")
                self.assertEqual([item["status"] for item in data["items"]], statuses)
                for index, item in enumerate(data["items"]):
                    if statuses[index] != "error":
                        self.assertEqual(item["gaps"], [{"reason": "gap-" + str(100 + index)}])

    def test_invalid_roster_never_queries(self):
        from unittest.mock import mock_open
        with patch.object(Path, "open", mock_open(read_data=self.roster("wrong"))), patch.object(
                history, "fetch_history") as fetch:
            out, err = io.StringIO(), io.StringIO()
            code = history.run("ops daily", ["--store", "demo"], io.StringIO(), out, err, {})
        self.assertEqual((code, out.getvalue()), (2, ""))
        fetch.assert_not_called()


class ReplayCompatibilityTests(unittest.TestCase):
    setUp = HistoryTests.setUp
    invoke = HistoryTests.invoke
    roster = staticmethod(ExpandedHistoryTests.roster)

    def test_real_empty_objects_and_source_time_arrays(self):
        report = copy.deepcopy(self.report)
        report.update(content={"observedAt": ""}, inventory={"observedAt": ""},
                      sources=[{"observedAt": ["2026-01-01T00:00:00Z", "2026-01-02T21:00:00Z"]}],
                      gaps=[{"reason": "missing"}])
        code, output, error, _ = self.invoke(report=report)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["content"], {"observedAt": ""})
        self.assertEqual(json.loads(output)["gaps"], report["gaps"])
        for stamp in ("", "broken", "2026-01-02T21:00:00.001Z", 123, None):
            bad = copy.deepcopy(report)
            bad["sources"][0]["observedAt"].append(stamp)
            self.assertEqual(self.invoke(report=bad)[0:2], (2, ""))
        for stamp in ("broken", "2026-01-02T21:00:00.001Z"):
            bad = dict(report, content={"observedAt": stamp})
            self.assertEqual(self.invoke(report=bad)[0:2], (2, ""))

    def test_old_tool_identity_is_rejected(self):
        report = dict(self.report, tool={"name": "ozondata", "mode": "sku", "schemaVersion": "1"})
        self.assertEqual(self.invoke(report=report)[0:2], (2, ""))

    def test_submillisecond_cutoff_rejected_before_process(self):
        for fraction in ("000001", "1234", "000000001"):
            args = self.args[:-1] + ["2026-01-03T00:00:00." + fraction + "+03:00"]
            code, output, _, child = self.invoke(args=args)
            self.assertEqual((code, output), (2, ""))
            child.assert_not_called()
        options, _ = history.parse_options("ops history", self.args[:-1] + ["2026-01-03T00:00:00.123000000Z"])
        self.assertEqual(options["as-of"], "2026-01-03T00:00:00.123000000Z")

    def test_roster_preamble_scope_and_uniqueness(self):
        from unittest.mock import mock_open
        valid = self.roster()
        invalid = [valid.replace("店铺 `demo`", "广告包店铺 `demo`"),
                   valid.replace("店铺 `demo`", " 店铺 `demo`"),
                   valid.replace("店铺 `demo`", "店铺 `OTHER`"),
                   valid.replace("## SKU", "店铺 `demo`\n## SKU"),
                   valid.replace("店铺 `demo`，广告包店铺标识 `OTHER`", "").replace("## SKU", "## SKU\n店铺 `demo`")]
        for text in invalid:
            with patch.object(Path, "open", mock_open(read_data=text)):
                with self.assertRaises(history.HistoryError):
                    history.table_skus("demo")
        with patch.object(Path, "open", mock_open(read_data=valid + "\n店铺 `OTHER`\n")):
            self.assertEqual(len(history.table_skus("demo")), 6)


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.args = ["--store", "demo", "--kind", "order", "--from", "2026-01-01",
                     "--to", "2026-01-02", "--as-of", "2026-01-03T00:00:00Z"]

    def invoke(self, args=None, payload=b'[]', code=0):
        # Existing row fixtures exercise the v2 envelope, not a legacy Go fallback.
        try:
            rows = json.loads(payload)
            if isinstance(rows, list):
                payload = json.dumps({"version": 2, "status": "ok" if rows else "empty",
                                      "items": rows, "next_cursor": None}).encode()
        except (ValueError, UnicodeError):
            pass
        out, err = io.StringIO(), io.StringIO()
        with patch.object(history, "resolve_window", return_value={}), patch.object(
                history, "fetch_history") as historical, patch.object(
                history.subprocess, "run", return_value=subprocess.CompletedProcess([], code, payload)) as child:
            result = history.run("data observations", self.args if args is None else args,
                                 io.StringIO(), out, err, {"PATH": "UNTRUSTED"})
        historical.assert_not_called()
        return result, out.getvalue(), err.getvalue(), child

    @staticmethod
    def row(kind="order"):
        return {"store": "demo", "kind": kind, "day": "2026-01-02",
                "observed_at": "2026-01-03T00:00:00.000Z",
                "sku": None if kind == "ads" else "123",
                "campaign_id": "campaign-1" if kind == "ads" else None,
                "source_sha256": "a" * 64, "source_locator": "fixture.json:1",
                "extra": "original", "nullable": None}

    @patch.dict("os.environ", {"HOME": "/layout-test"}, clear=True)
    def test_array_preserved_and_exact_fixed_query(self):
        from pathlib import Path
        for kind in ("order", "ads", "stock", "price"):
            payload = json.dumps([self.row(kind)]).encode()
            for candidate in (False, True):
                args = list(self.args)
                args[3] = kind
                if kind != "ads":
                    args += ["--sku", "123"]
                forwarded = list(args)
                if candidate:
                    args.insert(0, "--candidate")
                result, output, error, child = self.invoke(args, payload)
                self.assertEqual((result, output, error), (0, payload.decode(), ""))
                binary = runtime_config.data_bin(candidate)
                self.assertEqual(child.call_args.args[0], [str(binary), "observations"] + forwarded + ["--limit", "500"])
                self.assertEqual(child.call_args.kwargs["env"], {"OZON_DATA_HOME": str(binary.parent.parent if candidate else Path.home() / "Data/Ozon/databases/ozondata")})
                self.assertNotIn("--format", child.call_args.args[0])

    def test_scope_and_flat_row_contract_rejected_atomically(self):
        mutations = [
            {"store": "other"}, {"store": None}, {"kind": "price"},
            {"day": "2025-12-31"}, {"day": "2026-01-03"},
            {"day": "2026-1-02"}, {"day": "2026-02-30"},
            {"day": None}, {"day": None, "scheme": "fbo", "processing_day": "2026-01-01"},
            {"day": None, "scheme": "fbs", "processing_day": "2026-01-03"},
            {"day": "", "scheme": "fbs", "processing_day": "2026-01-01"},
            {"observed_at": "2026-01-03T00:00:00.001Z"},
            {"observed_at": "2026-01-02T23:59:59Z"},
            {"observed_at": "2026-01-02T23:59:59.0000Z"},
            {"observed_at": "2026-01-02T23:59:59.000"},
            {"observed_at": "2026-01-02T24:00:00.000Z"},
            {"observed_at": None}, {"sku": "abc"}, {"sku": 123}, {"sku": None},
            {"source_sha256": ""}, {"source_sha256": None},
            {"source_locator": ""}, {"source_locator": "   "},
            {"extra": 7}, {"extra": True}, {"extra": {}}, {"extra": []},
        ]
        for change in mutations:
            with self.subTest(change=change):
                row = dict(self.row(), **change)
                row["source_locator"] = change.get("source_locator", "fixture.json:2")
                payload = json.dumps([self.row(), row]).encode()
                self.assertEqual(self.invoke(payload=payload)[:2], (2, ""))
        for key in ("store", "kind", "day", "observed_at", "sku", "source_sha256", "source_locator"):
            row = self.row()
            del row[key]
            with self.subTest(missing=key):
                self.assertEqual(self.invoke(payload=json.dumps([row]).encode())[:2], (2, ""))
        for row in (None, [], "row", 1, True):
            self.assertEqual(self.invoke(payload=json.dumps([row]).encode())[:2], (2, ""))
        row = self.row()
        self.assertEqual(self.invoke(payload=json.dumps([row, row]).encode())[:2], (2, ""))

    def test_same_source_at_distinct_instants_is_preserved(self):
        for kind in ("order", "ads", "stock", "price"):
            with self.subTest(kind=kind):
                args = list(self.args)
                args[3] = kind
                row = self.row(kind)
                earlier = dict(row, observed_at="2026-01-02T23:59:59.999Z",
                               extra="earlier evidence")
                payload = json.dumps([earlier, row]).encode()
                self.assertEqual(self.invoke(args, payload)[:3], (0, payload.decode(), ""))

    def test_duplicate_key_rejects_conflicts_and_equivalent_timestamp_spellings(self):
        row = self.row()
        for stamp in (row["observed_at"], "2026-01-03T03:00:00.000+03:00"):
            for extra in (row["extra"], "conflicting evidence"):
                with self.subTest(stamp=stamp, extra=extra):
                    duplicate = dict(row, observed_at=stamp, extra=extra)
                    payload = json.dumps([row, duplicate]).encode()
                    code, output, error, _ = self.invoke(payload=payload)
                    self.assertEqual((code, output), (2, ""))
                    self.assertIn("Duplicate observation source key.", error)

    def test_distinct_source_components_at_same_instant_are_preserved(self):
        row = self.row()
        for change in ({"source_sha256": "b" * 64}, {"source_locator": "fixture.json:2"}):
            with self.subTest(change=change):
                payload = json.dumps([row, dict(row, **change)]).encode()
                self.assertEqual(self.invoke(payload=payload)[:3], (0, payload.decode(), ""))

    def test_each_kind_must_match_and_sku_filter_is_exact(self):
        for kind in ("order", "ads", "stock", "price"):
            args = list(self.args)
            args[3] = kind
            for returned in ("order", "ads", "stock", "price"):
                with self.subTest(requested=kind, returned=returned):
                    result = self.invoke(args, json.dumps([self.row(returned)]).encode())
                    self.assertEqual(result[0], 0 if kind == returned else 2)
            if kind != "ads":
                for sku in ("123", "0123", "456"):
                    result = self.invoke(args + ["--sku", sku], json.dumps([self.row(kind)]).encode())
                    self.assertEqual(result[0], 0 if sku == "123" else 2)

    def test_ads_require_campaign_and_no_sku(self):
        args = list(self.args)
        args[3] = "ads"
        for change in ({"sku": "123"}, {"sku": ""}, {"campaign_id": None},
                       {"campaign_id": ""}, {"campaign_id": "  "}):
            self.assertEqual(self.invoke(args, json.dumps([dict(self.row("ads"), **change)]).encode())[:2], (2, ""))
        row = self.row("ads")
        del row["campaign_id"]
        self.assertEqual(self.invoke(args, json.dumps([row]).encode())[:2], (2, ""))

    def test_inclusive_dates_fbs_processing_and_timezone_cutoff_preserved(self):
        for day in ("2026-01-01", "2026-01-02"):
            for processing in (False, True):
                row = dict(self.row(), day=day, observed_at="2026-01-03T03:00:00.000+03:00")
                if processing:
                    row.update(day=None, scheme="fbs", processing_day=day)
                payload = json.dumps([row]).encode()
                self.assertEqual(self.invoke(payload=payload)[:3], (0, payload.decode(), ""))
        # A real creation day cannot be rescued by an in-window processing day.
        row = dict(self.row(), day="2025-12-31", scheme="fbs", processing_day="2026-01-01")
        self.assertEqual(self.invoke(payload=json.dumps([row]).encode())[:2], (2, ""))
        for kind in ("stock", "price", "ads"):
            args = list(self.args)
            args[3] = kind
            row = dict(self.row(kind), day=None, scheme="fbs", processing_day="2026-01-01")
            self.assertEqual(self.invoke(args, json.dumps([row]).encode())[:2], (2, ""))

    def test_observations_version_errors_are_explicit_and_sanitized(self):
        for failure in (OSError("PRIVATE"), subprocess.TimeoutExpired("PRIVATE", 30)):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(history, "resolve_window", return_value={}), patch.object(
                    history.subprocess, "run", side_effect=failure):
                code = history.run("data observations", self.args, io.StringIO(), out, err, {})
            self.assertEqual((code, out.getvalue()), (2, ""))
            self.assertIn("timed out" if isinstance(failure, subprocess.TimeoutExpired) else "unavailable",
                          err.getvalue())
            self.assertNotIn("PRIVATE", err.getvalue())
        result, output, error, _ = self.invoke(code=1, payload=b"PRIVATE")
        self.assertEqual((result, output), (2, ""))
        self.assertIn("v2 pagination capability required", error)
        self.assertNotIn("PRIVATE", error)

    def test_reject_invalid_queries_without_process(self):
        bad = [self.args + ["--candidate=/tmp/evil"], self.args + ["--candidate", "/tmp/evil"],
               self.args + ["--candidate", "--candidate"], self.args + ["--format", "json"],
               self.args + ["--kind", "stock"], self.args + ["--live", "ozondata"],
               self.args[:-2], self.args + ["--days", "1"], self.args + ["--sku", "bad"],
               [x.replace("order", "ads") for x in self.args] + ["--sku", "123"],
               [x.replace("order", "sales") for x in self.args],
               self.args[:-1] + ["2026-01-03T00:00:00.000001Z"],
               [x.replace("2026-01-01", "2026-01-04") for x in self.args]]
        for args in bad:
            with self.subTest(args=args):
                code, output, _, child = self.invoke(args)
                self.assertEqual((code, output), (2, ""))
                child.assert_not_called()

    def test_old_go_failures_and_nonarrays_no_fallback(self):
        for code, payload in ((1, b'PRIVATE unknown observations'), (4, b'[]'),
                              (0, b'{}'), (0, b'null'), (0, b'not json'),
                              (0, b'[{"x":1,"x":2}]'), (0, b'[NaN]'),
                              (0, b'[{"observedAt":"2026-01-04T00:00:00Z"}]')):
            result, output, error, child = self.invoke(payload=payload, code=code)
            self.assertEqual((result, output), (2, ""))
            self.assertNotIn("PRIVATE", error)
            self.assertEqual(child.call_count, 2 if code == 1 else 1)


class ObservationV2Tests(unittest.TestCase):
    setUp = ObservationTests.setUp
    row = staticmethod(ObservationTests.row)

    @staticmethod
    def page(items=None, status="ok", cursor=None, version=2, code=0):
        body = {"version": version, "status": status,
                "items": items if items is not None else [], "next_cursor": cursor}
        return subprocess.CompletedProcess([], code, json.dumps(body).encode())

    def invoke(self, responses, extra=()):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(history.subprocess, "run", side_effect=responses) as child, patch.object(
                history, "resolve_window") as window:
            code = history.run("data observations", self.args + list(extra), io.StringIO(), out, err, {})
        if child.called:
            window.assert_called_once()
        else:
            window.assert_not_called()
        return code, out.getvalue(), err.getvalue(), child

    @patch.dict("os.environ", {"HOME": "/layout-test"}, clear=True)
    def test_probe_contract_and_candidate(self):
        from pathlib import Path
        for candidate in (False, True):
            process = subprocess.CompletedProcess([], 0, b'{"version":2,"pagination":true}')
            with patch.object(history.subprocess, "run", return_value=process) as child:
                self.assertIs(history.probe_observations(candidate=candidate), True)
            binary = runtime_config.data_bin(candidate)
            self.assertEqual(child.call_args.args[0], [str(binary), "observations", "--capabilities"])
            self.assertEqual(child.call_args.kwargs["env"], {"OZON_DATA_HOME": str(binary.parent.parent if candidate else Path.home() / "Data/Ozon/databases/ozondata")})
        for payload in (b'[]', b'{}', b'{"version":1,"pagination":true}',
                        b'{"version":2.0,"pagination":true}', b'{"version":2,"pagination":1}',
                        b'{"version":2,"pagination":false}', b'{"version":2,"version":2,"pagination":true}'):
            with patch.object(history.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, payload)):
                with self.assertRaises(history.HistoryError):
                    history.probe_observations()

    def test_auto_pages_keep_evidence_and_candidate(self):
        first, second = self.row(), dict(self.row(), source_locator="fixture:2")
        result, output, error, child = self.invoke([
            self.page([first], cursor="opaque_A"), self.page([second])], ["--candidate"])
        self.assertEqual((result, error), (0, ""))
        self.assertEqual(json.loads(output), [first, second])
        self.assertEqual(child.call_count, 2)
        for call in child.call_args_list:
            self.assertEqual(call.args[0][0], str(runtime_config.data_bin(True)))
            self.assertNotIn("--candidate", call.args[0])
        self.assertEqual(child.call_args.args[0][-4:], ["--limit", "500", "--cursor", "opaque_A"])

    def test_explicit_page_passthrough_and_unavailable_exit(self):
        for extra in (["--limit=1"], ["--cursor", "opaque_A"], ["--limit", "1", "--cursor", "opaque_A"]):
            page = self.page([self.row()], cursor="opaque_B")
            code, output, error, child = self.invoke([page], extra)
            self.assertEqual((code, output, error), (0, page.stdout.decode(), ""))
            self.assertEqual(child.call_count, 1)
        for status in ("uninitialized", "not_collected", "empty"):
            for child_code in (0, 4):
                page = self.page(status=status, code=child_code)
                code, output, error, _ = self.invoke([page], ["--limit", "1"])
                valid = child_code == 0 or status != "empty"
                self.assertEqual(code, 0 if status == "empty" and valid else 2)
                self.assertEqual(output, page.stdout.decode() if valid else "")
                code, output, error, _ = self.invoke([page])
                self.assertEqual(code, 0 if status == "empty" and valid else 2)
                self.assertEqual(output, "[]" if code == 0 else "")

    def test_missing_bad_state_and_version_are_atomic(self):
        good = {"version": 2, "status": "ok", "items": [self.row()], "next_cursor": None}
        bodies = []
        for key in good:
            body = dict(good)
            del body[key]
            bodies.append(body)
        for key, values in {
            "version": [1, True, 2.0, "2"], "status": [None, [], "no_data", "empty", "not_collected"],
            "items": [None, {}, [], [self.row(), self.row()]],
            "next_cursor": ["", " ", 1, [], "a\nb", "x" * (history.MAX_CURSOR + 1)],
        }.items():
            bodies.extend(dict(good, **{key: value}) for value in values)
        for body in bodies:
            with self.subTest(body=body):
                response = subprocess.CompletedProcess([], 0, json.dumps(body).encode())
                self.assertEqual(self.invoke([response], ["--limit", "1"])[:2], (2, ""))
        for raw in (b'[]', b'null', b'{"version":2,"version":2}',
                    json.dumps(good).encode("utf-16")):
            self.assertEqual(self.invoke([subprocess.CompletedProcess([], 0, raw)])[:2], (2, ""))
        self.assertEqual(self.invoke([self.page([self.row()], code=4)])[:2], (2, ""))

    def test_cursor_loops_cross_page_duplicates_and_midstream_gaps(self):
        first = self.page([self.row()], cursor="A")
        second_row = dict(self.row(), source_locator="fixture:2")
        for following in (self.page([second_row], cursor="A"), self.page([self.row()]),
                          self.page(status="empty"), self.page(status="not_collected"),
                          self.page([dict(second_row, store="other")])):
            with self.subTest(following=following.stdout):
                self.assertEqual(self.invoke([first, following])[:2], (2, ""))
        self.assertEqual(self.invoke([first], ["--cursor", "A"])[:2], (2, ""))

    def test_bounded_pages_rows_and_bytes(self):
        first = self.page([self.row()], cursor="A")
        second = self.page([dict(self.row(), source_locator="fixture:2")])
        with patch.object(history, "MAX_OBSERVATION_PAGES", 1):
            self.assertEqual(self.invoke([first])[:2], (2, ""))
        with patch.object(history, "MAX_OBSERVATION_ROWS", 1):
            self.assertEqual(self.invoke([first, second])[:2], (2, ""))
        with patch.object(history, "MAX_OBSERVATION_OUTPUT", len(first.stdout) + 1):
            result, output, error, _ = self.invoke([first, second])
            self.assertEqual((result, output), (2, ""))
            self.assertIn("--limit/--cursor pagination", error)
        with patch.object(history, "MAX_OUTPUT", len(first.stdout) - 1):
            self.assertEqual(self.invoke([first])[:2], (2, ""))

    def test_invalid_pagination_options_never_spawn(self):
        for extra in (["--limit", "0"], ["--limit", "501"], ["--limit", "01"],
                      ["--limit", "1.0"], ["--cursor="], ["--cursor", "bad token"],
                      ["--cursor", "x" * (history.MAX_CURSOR + 1)],
                      ["--limit", "1", "--limit=2"]):
            result, output, error, child = self.invoke([], extra)
            self.assertEqual((result, output), (2, ""))
            child.assert_not_called()

    def test_7000_rows_fourteen_pages_can_exceed_four_mib(self):
        self.assertEqual(history.MAX_OUTPUT, 4 * 1024 * 1024)
        self.assertEqual(history.MAX_OBSERVATION_OUTPUT, 16 * 1024 * 1024)
        responses = []
        for page_index in range(14):
            rows = [dict(self.row(), source_locator=f"fixture:{page_index * 500 + index}",
                         extra="synthetic" * 50) for index in range(500)]
            responses.append(self.page(rows, cursor=str(page_index + 1) if page_index < 13 else None))
        self.assertGreater(sum(len(page.stdout) for page in responses), history.MAX_OUTPUT)
        self.assertTrue(all(len(page.stdout) < history.MAX_OUTPUT for page in responses))
        code, output, error, child = self.invoke(responses)
        self.assertEqual((code, error, child.call_count), (0, "", 14))
        rows = json.loads(output)
        self.assertEqual(len(rows), 7000)
        self.assertEqual(rows[-1]["source_locator"], "fixture:6999")

    def test_single_page_still_has_four_mib_limit(self):
        page = self.page([dict(self.row(), extra="x" * history.MAX_OUTPUT)])
        for extra in ([], ["--limit", "1"]):
            code, output, error, child = self.invoke([page], extra)
            self.assertEqual((code, output, child.call_count), (2, "", 1))
            self.assertIn("exceeds limit", error)

    def test_aggregate_boundary_and_encoded_output_budget(self):
        first = self.page([self.row()], cursor="A")
        second = self.page([dict(self.row(), source_locator="fixture:2")])
        size = len(first.stdout) + len(second.stdout)
        with patch.object(history, "MAX_OBSERVATION_OUTPUT", size):
            self.assertEqual(self.invoke([first, second])[0], 0)
        with patch.object(history, "MAX_OBSERVATION_OUTPUT", size - 1):
            code, output, error, _ = self.invoke([first, second])
            self.assertEqual((code, output), (2, ""))
            self.assertIn("pagination", error)
        # Compact wire JSON can grow when the legacy array is serialized.
        rows = [dict(self.row(), source_locator=f"fixture:{index}", extra="中文")
                for index in range(20)]
        wire = json.dumps({"version": 2, "status": "ok", "items": rows,
                           "next_cursor": None}, ensure_ascii=False, separators=(",", ":")).encode()
        self.assertGreater(len(json.dumps(rows, ensure_ascii=False).encode()), len(wire))
        with patch.object(history, "MAX_OBSERVATION_OUTPUT", len(wire)):
            code, output, error, _ = self.invoke([subprocess.CompletedProcess([], 0, wire)])
            self.assertEqual((code, output), (2, ""))
            self.assertIn("pagination", error)

    def test_real_window_rejects_future_cutoff_oversized_and_post_cutoff_dates(self):
        from datetime import datetime, timezone
        import windows
        variants = [
            ("2026-01-01", "2026-01-02", "2026-01-05T00:00:00Z"),
            ("2025-01-01", "2026-01-02", "2026-01-03T00:00:00Z"),
            ("2026-01-01", "2026-01-04", "2026-01-03T00:00:00Z"),
            ("2026-01-02", "2026-01-01", "2026-01-03T00:00:00Z"),
        ]
        for start, end, cutoff in variants:
            options = {"store": "demo", "kind": "order", "from": start,
                       "to": end, "as-of": cutoff}
            with self.subTest(options=options), patch.object(
                    windows, "_now", return_value=datetime(2026, 1, 4, tzinfo=timezone.utc)), patch.object(
                    history.subprocess, "run") as child:
                with self.assertRaises(history.HistoryError):
                    history.fetch_observations(options, [])
                child.assert_not_called()
        with patch.object(windows, "_now", return_value=datetime(2026, 1, 4, tzinfo=timezone.utc)), patch.object(
                history.subprocess, "run", return_value=self.page([self.row()])) as child:
            out, err = io.StringIO(), io.StringIO()
            code = history.run("data observations", self.args, io.StringIO(), out, err, {})
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertEqual(json.loads(out.getvalue()), [self.row()])
        child.assert_called_once()

    def test_failed_queries_probe_only_on_failure_and_keep_candidate(self):
        capabilities = subprocess.CompletedProcess([], 0, b'{"version":2,"pagination":true}')
        for candidate in (False, True):
            for exit_code in (1, 2, 7):
                code, output, error, child = self.invoke([
                    subprocess.CompletedProcess([], exit_code, b"PRIVATE"), capabilities
                ], ["--candidate"] if candidate else [])
                self.assertEqual((code, output, child.call_count), (2, "", 2))
                self.assertIn("v2 query failed", error)
                self.assertNotIn("capability required", error)
                self.assertNotIn("PRIVATE", error)
                binary = runtime_config.data_bin(candidate)
                self.assertEqual(child.call_args.args[0], [str(binary), "observations", "--capabilities"])
        for probe in (subprocess.CompletedProcess([], 1, b"PRIVATE"),
                      subprocess.CompletedProcess([], 0, b'{"version":1,"pagination":false}')):
            code, output, error, child = self.invoke([
                subprocess.CompletedProcess([], 1, b"PRIVATE"), probe])
            self.assertEqual((code, output, child.call_count), (2, "", 2))
            self.assertIn("v2 pagination capability required", error)
            self.assertNotIn("PRIVATE", error)

    def test_timeout_distinct_from_version_error(self):
        messages = []
        for failure in (subprocess.TimeoutExpired("PRIVATE", 30),
                        subprocess.CompletedProcess([], 1, b"PRIVATE")):
            with patch.object(history.subprocess, "run", side_effect=failure if isinstance(failure, Exception) else None,
                              return_value=failure):
                with self.assertRaises(history.HistoryError) as raised:
                    history.probe_observations()
            messages.append(str(raised.exception))
        self.assertIn("timed out", messages[0])
        self.assertNotIn("version", messages[0])
        self.assertIn("v2 pagination capability required", messages[1])
        self.assertNotIn("PRIVATE", " ".join(messages))

    @patch.dict("os.environ", {"HOME": "/layout-test"}, clear=True)
    def test_installed_roster_is_unique_source_without_fallback(self):
        from pathlib import Path
        from unittest.mock import mock_open
        for root, manifest, expected in (
            ("/synthetic/releases/v2", False, "/synthetic/releases/v2/deps/ops/operations/sku.md"),
            ("/synthetic/current", True, "/synthetic/current/deps/ops/operations/sku.md"),
            ("/synthetic/source", False, str(Path.home() / "Workspace/OzonOps/operations/sku.md")),
        ):
            with patch.object(Path, "resolve", return_value=Path(root) / "history.py"), patch.object(
                    Path, "exists", return_value=manifest):
                table = history._sku_table("history.py")
            self.assertEqual(table, Path(expected))
        with patch.object(history, "_sku_table", return_value=Path("/synthetic/releases/v2/deps/ops/operations/sku.md")), patch.object(
                Path, "open", side_effect=FileNotFoundError) as opened:
            with self.assertRaises(history.HistoryError):
                history.table_skus("demo")
            self.assertEqual(opened.call_count, 1)


class ObservationGoInteropTests(unittest.TestCase):
    setUp = ObservationTests.setUp
    row = staticmethod(ObservationTests.row)
    page = staticmethod(ObservationV2Tests.page)
    invoke = ObservationV2Tests.invoke

    # Exercise the real Python CLI/machine entry; the Go process alone is mocked.
    oversized = {"status": "error", "error": {
        "code": "invalid_request",
        "message": "single observation exceeds 4MiB page capacity"}}

    def test_three_and_nine_digits_preserve_equivalent_millisecond_evidence(self):
        for stamp in ("2026-01-03T00:00:00.000Z",
                      "2026-01-03T00:00:00.000000000Z",
                      "2026-01-03T03:00:00.000000000+03:00",
                      "2026-01-02T19:00:00.000000000-05:00",
                      "2026-01-02T23:59:59.123000000Z"):
            with self.subTest(stamp=stamp):
                row = dict(self.row(), observed_at=stamp)
                code, output, error, _ = self.invoke([self.page([row])])
                self.assertEqual((code, error), (0, ""))
                self.assertEqual(json.loads(output), [row])

    def test_precision_and_cutoff_still_fail_atomically(self):
        for stamp in ("2026-01-02T23:59:59.0000Z",
                      "2026-01-02T23:59:59.123000001Z",
                      "2026-01-02T23:59:59.123001000Z",
                      "2026-01-02T23:59:59.1230000000Z",
                      "2026-01-03T00:00:00.001000000Z",
                      "2026-01-03T03:00:00.001000000+03:00"):
            with self.subTest(stamp=stamp):
                row = dict(self.row(), observed_at=stamp)
                self.assertEqual(self.invoke([self.page([row])])[:2], (2, ""))

    def test_cross_page_equal_instant_dedup_with_nine_digits(self):
        for stamp in ("2026-01-03T00:00:00.000000000Z",
                      "2026-01-03T03:00:00.000000000+03:00"):
            duplicate = dict(self.row(), observed_at=stamp, extra="conflict")
            code, output, error, child = self.invoke([
                self.page([self.row()], cursor="A"), self.page([duplicate])])
            self.assertEqual((code, output, child.call_count), (2, "", 2))
            self.assertIn("Duplicate observation source key.", error)

    def test_exact_go_oversize_error_maps_without_probe(self):
        for exit_code in (1, 2, 4, 7):
            for extra in ([], ["--limit", "1"], ["--candidate"]):
                result = subprocess.CompletedProcess([], exit_code, b"PRIVATE",
                                                     json.dumps(self.oversized).encode() + b"\n")
                code, output, error, child = self.invoke([result], extra)
                self.assertEqual((code, output, error, child.call_count),
                                 (2, "", "Replay response missing or exceeds limit.\n", 1))
                self.assertEqual(child.call_args.kwargs["stderr"], subprocess.PIPE)

    def test_only_exact_stderr_contract_is_recognized(self):
        variants = [b"PRIVATE", b"", b"not json", b'{}',
                    json.dumps(dict(self.oversized, extra="PRIVATE")).encode(),
                    json.dumps({"status": "error", "error": {
                        "code": "other", "message": self.oversized["error"]["message"]}}).encode(),
                    json.dumps({"status": "error", "error": {
                        "code": "invalid_request", "message": "PRIVATE"}}).encode(),
                    b'{"status":"error","status":"error","error":' +
                    json.dumps(self.oversized["error"]).encode() + b'}',
                    b"x" * (history.MAX_OUTPUT + 1)]
        capability = subprocess.CompletedProcess([], 0, b'{"version":2,"pagination":true}')
        for diagnostic in variants:
            with self.subTest(diagnostic_size=len(diagnostic)):
                failed = subprocess.CompletedProcess([], 2, json.dumps(self.oversized).encode(), diagnostic)
                code, output, error, child = self.invoke([failed, capability])
                self.assertEqual((code, output, child.call_count), (2, "", 2))
                self.assertIn("v2 query failed", error)
                self.assertNotIn("PRIVATE", error)
        # Other commands and capability checks retain their existing failures.
        failed = subprocess.CompletedProcess([], 2, b"PRIVATE", json.dumps(self.oversized).encode())
        for arguments, message in ((["sku", "123"], "required command must be supported"),
                                   (["observations", "--capabilities"], "capability required")):
            with patch.object(history.subprocess, "run", return_value=failed) as child:
                with self.assertRaises(history.HistoryError) as raised:
                    history._go_process(arguments)
            self.assertIn(message, str(raised.exception))
            child.assert_called_once()

    def test_real_cli_machine_oversize_error_code(self):
        import cli
        failed = subprocess.CompletedProcess([], 2, b"PRIVATE",
                                             json.dumps(self.oversized).encode())
        out, err = io.StringIO(), io.StringIO()
        with patch.object(history.subprocess, "run", return_value=failed) as child, patch.object(
                history, "resolve_window", return_value={}):
            code = cli.main(["--machine", "data", "observations"] + self.args,
                            stdin=io.StringIO(), stdout=out, stderr=err, environ={})
        envelope = json.loads(out.getvalue())
        self.assertEqual((code, envelope["exit_code"], child.call_count), (1, 1, 1))
        self.assertFalse(envelope["complete"])
        self.assertEqual(envelope["errors"][0]["code"], "history_output_limit")
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn("PRIVATE", out.getvalue())
        self.assertNotIn(self.oversized["error"]["message"], out.getvalue())


class ConfirmedRosterTests(unittest.TestCase):
    @staticmethod
    def unsigned(count=6):
        text = ExpandedHistoryTests.roster()
        text = "\n".join(line for line in text.splitlines() if not line.startswith("SKU-ROSTER")) + "\n"
        if count == 5:
            text = "\n".join(line for line in text.splitlines() if not line.startswith("| 合成商品 105")) + "\n"
        if count == 7:
            text += "| 合成商品 106 · OFFER-106 | 核对证据 | 缺口待核 |\n"
        return text

    def read_roster(self, text, **kwargs):
        from unittest.mock import mock_open
        opened = mock_open(read_data=text)
        with patch.object(Path, "open", opened):
            result = history.table_skus("demo", **kwargs)
        opened.assert_called_once_with(encoding="utf-8")
        opened().read.assert_called_once_with(65537)
        return result

    def confirmed(self, count=6, version="audit-1", effective="2026-01-01T00:00:00Z"):
        text = self.unsigned(count)
        suggestion = self.read_roster(text, preview=(version, effective))
        return text + "\n" + suggestion.replace("confirmed=no", "confirmed=yes") + "\n"

    def test_five_and_seven_are_not_bound_to_six(self):
        for count in (5, 7):
            roster = self.read_roster(self.confirmed(count))
            self.assertEqual(len(roster), count)
            self.assertEqual(roster.metadata["status"], "confirmed")
            self.assertEqual(roster.metadata["version"], "audit-1")
            self.assertEqual(roster.metadata["count"], count)

    def test_removing_whole_row_to_six_rebinding_store_and_metadata_fail(self):
        text = self.confirmed(7)
        missing = "\n".join(line for line in text.splitlines() if not line.startswith("| 合成商品 106")) + "\n"
        declaration = next(line for line in text.splitlines() if line.startswith("SKU-ROSTER"))
        variants = [missing, text.replace("106 · OFFER-106", "106 · REBOUND"),
                    text.replace("store=demo", "store=other"),
                    text.replace("店铺 `demo`", "店铺 `other`"),
                    text.replace("version=audit-1", "version=audit-2"),
                    text.replace("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
                    text.replace("confirmed=yes", "confirmed=no"),
                    text + declaration + "\n", text.replace("count=7", "count=6"),
                    text.replace("105 · OFFER-105", "100 · OFFER-105"),
                    text.replace("OFFER-105", "OFFER-100"),
                    text.replace("105 · OFFER-105", "0100 · OFFER-105"),
                    text.replace("| 合成商品 105", "\n| 合成商品 105"),
                    text.replace("sha256=", "sha256=\n"),
                    text.replace("| 缺口待核 |\n\nSKU-ROSTER", "| 缺口待核\n\nSKU-ROSTER")]
        for variant in variants:
            with self.subTest(variant=variants.index(variant)):
                with self.assertRaises(history.HistoryError):
                    self.read_roster(variant)

    def test_notes_row_order_blank_lines_and_unrelated_tables_do_not_change_identity(self):
        text = self.confirmed(7)
        roster = self.read_roster(text)
        changed = text.replace("核对证据", "备注变更").replace("合成商品", "另一备注")
        lines = changed.splitlines()
        indices = [i for i, line in enumerate(lines) if line.startswith("| 另一备注")]
        rows = [lines[i] for i in indices][::-1]
        for i, row in zip(indices, rows):
            lines[i] = row
        changed = "\n".join(lines) + "\n\n## Other\n\n| 标题 | 内容 |\n| --- | --- |\n| 无关 | 表格 |\n"
        self.assertEqual(self.read_roster(changed).metadata, roster.metadata)
        self.assertEqual(set(self.read_roster(changed)), set(roster))
        unrelated = "\n| 标题 | 内容 |\n| --- | --- |\n| 无关 | 100 · 示例 |\n"
        self.assertEqual(self.read_roster(text + unrelated).metadata, roster.metadata)

    def test_unsigned_arbitrary_six_rejected_legacy_exact_fingerprint_only(self):
        import hashlib
        text = self.unsigned()
        with self.assertRaises(history.HistoryError):
            self.read_roster(text)
        canonical = "demo\n" + "".join(f"{n} OFFER-{n}\n" for n in range(100, 106))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        with patch.object(history, "LEGACY_ROSTER_SHA256", digest):
            roster = self.read_roster(text)
            self.assertEqual(roster.metadata["sha256"], digest)
            self.assertEqual(roster.metadata["status"], "legacy_unconfirmed")
            self.assertTrue(roster.metadata["historical_uncertainty"])
            for other in (self.unsigned(5), self.unsigned(7), text.replace("OFFER-105", "REBOUND"),
                          text.replace("100 · OFFER-100", "0100 · OFFER-100")):
                with self.assertRaises(history.HistoryError):
                    self.read_roster(other)
            code, output, error, calls = self.aggregate(text, "2020-01-01T00:00:00Z")
            self.assertEqual((code, error, len(calls)), (0, "", 6))
            metadata = json.loads(output)["roster"]
            self.assertEqual(metadata["status"], "legacy_unconfirmed")
            self.assertIsNone(metadata["version"])
            self.assertTrue(metadata["historical_uncertainty"])

    def test_preview_is_single_read_only_suggestion_without_identity_or_notes(self):
        from unittest.mock import mock_open
        text = self.unsigned(7)
        opened = mock_open(read_data=text)
        out, err = io.StringIO(), io.StringIO()
        args = ["--preview-roster", "--store", "demo", "--version", "audit-1",
                "--effective", "2026-01-01T00:00:00Z"]
        with patch.object(Path, "open", opened), patch.object(history.subprocess, "run") as child:
            self.assertEqual(history.preview_main(args, out, err), 0)
            child.assert_not_called()
        opened.assert_called_once_with(encoding="utf-8")
        opened().read.assert_called_once_with(65537)
        opened().write.assert_not_called()
        self.assertEqual(err.getvalue(), "")
        self.assertIn("Suggestion only", out.getvalue())
        self.assertIn("count=7", out.getvalue())
        for private in ("OFFER-", "合成商品", "核对证据", str(runtime_config.sku_table(history.__file__))):
            self.assertNotIn(private, out.getvalue())
        with self.assertRaises(history.HistoryError):
            self.read_roster(text)  # Merely previewing did not confirm anything.
        suggested = text + "\n" + out.getvalue().splitlines()[-1] + "\n"
        with self.assertRaises(history.HistoryError):
            self.read_roster(suggested)  # Pasting an unconfirmed suggestion is not authorization.
        confirmed = suggested.replace("confirmed=no", "confirmed=yes")
        self.assertEqual(len(self.read_roster(confirmed)), 7)

    def test_discontinuous_rows_with_or_without_initial_pipe(self):
        text = self.confirmed(5)
        for prefix in ("| ", ""):
            broken = text + "\n" + prefix + "商品 106 · OFFER-106 | 核对 | 缺口 |\n"
            for kwargs in ({}, {"preview": ("v2", "2026-01-01T00:00:00Z")}):
                with self.assertRaises(history.HistoryError):
                    self.read_roster(broken, **kwargs)

    def test_note_marker_and_unsigned_revision_preview(self):
        text = self.confirmed(5).replace("核对证据", "核对 SKU-ROSTER")
        self.assertEqual(len(self.read_roster(text)), 5)
        draft = "\n".join(line for line in text.splitlines()
                          if not line.startswith("SKU-ROSTER")) + "\n"
        suggestion = self.read_roster(draft, preview=("v2", "2026-01-01T00:00:00Z"))
        self.assertIn("version=v2", suggestion)
        self.assertTrue(suggestion.endswith("confirmed=no"))
        with self.assertRaises(history.HistoryError):
            self.read_roster(draft + suggestion)
        self.assertEqual(len(self.read_roster(draft + suggestion.replace("confirmed=no", "confirmed=yes"))), 5)

    def test_future_confirmation_current_read_and_preview_boundaries(self):
        from datetime import datetime, timezone
        text = self.confirmed(5, effective="2099-01-01T00:00:00Z")
        with patch.object(history, "_now", return_value=datetime(2098, 1, 1, tzinfo=timezone.utc)):
            with self.assertRaises(history.HistoryError):
                self.read_roster(text)
            self.assertIn("confirmed=no", self.read_roster(text, preview=("v2", "2099-01-01T00:00:00Z")))
            code, output, _, calls = self.aggregate(text, "2099-01-01T00:00:00Z")
            self.assertEqual((code, output, calls), (2, "", []))
        with patch.object(history, "_now", return_value=datetime(2099, 1, 1, tzinfo=timezone.utc)):
            self.assertEqual(len(self.read_roster(text)), 5)

    def test_identity_strings_are_not_normalized(self):
        text = self.unsigned(5)
        for kwargs in ({}, {"preview": ("v1", "2026-01-01T00:00:00Z")}):
            with self.assertRaises(history.HistoryError):
                self.read_roster(text.replace("100 ·", "0100 ·"), **kwargs)
        for actual, expected in (("e\u0301", "é"), ("é", "e\u0301")):
            with self.assertRaises(history.HistoryError):
                history._check_roster_offers({"identity": {"offerIds": [actual]}}, expected)
            history._check_roster_offers({"identity": {"offerIds": [actual]}}, actual)
        unicode_text = text.replace("OFFER-100", "e\u0301")
        suggestion = self.read_roster(unicode_text, preview=("v1", "2026-01-01T00:00:00Z"))
        confirmed = unicode_text + suggestion.replace("confirmed=no", "confirmed=yes")
        self.assertEqual(self.read_roster(confirmed).offers["100"], "e\u0301")
        with self.assertRaises(history.HistoryError):
            self.read_roster(confirmed.replace("e\u0301", "é"))

    def test_store_identifier_length_matches_store_contract(self):
        from unittest.mock import mock_open
        for store, valid in (("s" * 64, True), ("s" * 65, False), ("店铺", False)):
            with patch.object(Path, "open", mock_open(read_data=ExpandedHistoryTests.roster(store))):
                if valid:
                    self.assertEqual(len(history.table_skus(store)), 6)
                else:
                    with self.assertRaises(history.HistoryError):
                        history.table_skus(store, preview=("v1", "2026-01-01T00:00:00Z"))

    def test_preview_rejects_bad_input_and_limits_without_go(self):
        from unittest.mock import mock_open
        for text in (self.unsigned().replace("105 · OFFER-105", "100 · OFFER-105"),
                     self.unsigned().replace("店铺 `demo`", "店铺 `other`"),
                     self.unsigned() + "SKU-ROSTER nonsense\n", "x" * 65537):
            with patch.object(Path, "open", mock_open(read_data=text)), patch.object(
                    history.subprocess, "run") as child:
                out, err = io.StringIO(), io.StringIO()
                code = history.preview_main(["--preview-roster", "--store", "demo", "--version", "v1",
                                             "--effective", "2026-01-01T00:00:00Z"], out, err)
            self.assertEqual((code, out.getvalue()), (2, ""))
            child.assert_not_called()
            self.assertNotIn("OFFER-", err.getvalue())
        for effective in ("2026-01-01T00:00:00+00:00", "2026-02-30T00:00:00Z", "broken"):
            with self.assertRaises(history.HistoryError):
                self.read_roster(self.unsigned(), preview=("v1", effective))

    def aggregate(self, text, cutoff, offer=None):
        from unittest.mock import mock_open
        out, err = io.StringIO(), io.StringIO()
        calls = []
        def fetch(options, resolved):
            calls.append(options)
            report = {"status": "ok", "identity": {"offerIds": [] if offer is None else [offer]}}
            return report, 0
        with patch.object(Path, "open", mock_open(read_data=text)), patch.object(
                history, "resolve_window", return_value={}), patch.object(history, "fetch_history", side_effect=fetch):
            code = history.run("ops daily", ["--store", "demo", "--as-of", cutoff],
                               io.StringIO(), out, err, {})
        return code, out.getvalue(), err.getvalue(), calls

    def test_historical_cutoff_and_report_plural_offer_conflicts(self):
        text = self.confirmed(5)
        code, output, error, calls = self.aggregate(text, "2025-12-31T23:59:59Z")
        self.assertEqual((code, output, calls), (2, "", []))
        self.assertIn("historical membership is unknown", error)
        code, output, error, calls = self.aggregate(text, "2026-01-01T00:00:00Z")
        self.assertEqual((code, error, len(calls)), (0, "", 5))
        data = json.loads(output)
        self.assertEqual(data["roster"]["status"], "confirmed")
        self.assertEqual(data["roster"]["version"], "audit-1")
        self.assertEqual(len({options["as-of"] for options in calls}), 1)
        code, output, error, calls = self.aggregate(text, "2026-01-01T00:00:00Z", offer="REBOUND")
        self.assertEqual((code, error, len(calls)), (2, "", 5))
        self.assertEqual(json.loads(output)["status"], "partial")
        self.assertTrue(all(item["status"] == "error" for item in json.loads(output)["items"]))
        for evidence in ({"identity": {"offerId": "REBOUND"}},
                         {"identity": {"offerIds": ["OFFER-100", "REBOUND"]}},
                         {"content": {"offerId": "REBOUND"}}):
            with self.assertRaises(history.HistoryError):
                history._check_roster_offers(evidence, "OFFER-100")
        history._check_roster_offers({"identity": {"offerIds": ["OFFER-100", ""]}}, "OFFER-100")
        history._check_roster_offers({"identity": {"offerId": None}}, "OFFER-100")


if __name__ == "__main__":
    unittest.main()
