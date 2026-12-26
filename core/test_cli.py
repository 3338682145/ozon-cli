"""Synthetic entry-level regressions. No network or production adapters are used."""
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli import (UsageError, aggregate, execute, filter_history, load_fixture,
                      load_registry, main, parse, prepare_rows, read_rows, render,
                      validate_common)


def spec(handler, mode="R", options=None):
    return {"id": "TEST", "mode": mode, "help": "合成测试 --sku 001", "options": options or [], "handle": handler}


def preview(command, options, row, data):
    return {"status": "preview", "before": {"value": "1.00"}, "after": {"value": row.get("price", "2.00")},
            "impact": {"members": [row.get("sku")]},
            "request": {"operation": command, "store": row["store"], "sku": row.get("sku"), "price": row.get("price", "2.00")},
            "source": {"kind": "synthetic"}}


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = []

        def read(command, options, row, data):
            self.calls.append((command, options, row, data))
            if row.get("sku") == "bad":
                raise ValueError("invalid synthetic sku")
            return {"status": "ok", "value": row.get("sku"), "source": "synthetic", "known": data.get("known")}
        self.registry = {"product show": spec(read, options=["fields"]),
                         "price set": spec(preview, "W", ["price"]),
                         "order preview": spec(preview, "P")}

    def file(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run_cli(self, args, registry=None):
        out, err = io.StringIO(), io.StringIO()
        code = main(args, stdout=out, stderr=err, registry=self.registry if registry is None else registry)
        return code, out.getvalue(), err.getvalue()

    def test_help_global_domain_command(self):
        for args in ([], ["--help"], ["product", "--help"], ["product", "show", "--help"]):
            with self.subTest(args=args):
                code, text, err = self.run_cli(args)
                self.assertEqual(code, 0)
                self.assertIn("product show", text)
                self.assertIn("--fixture", text)
                self.assertEqual(err, "")

    def test_exact_strings_repetition_and_switch(self):
        command, options = parse(["product", "show", "--sku", "001", "--sku=002", "--store", "a", "--store=b"], self.registry)
        self.assertEqual(command, "product show")
        self.assertEqual(options["sku"], ["001", "002"])
        self.assertEqual(options["store"], ["a", "b"])
        _, opts = parse(["price", "set", "--apply", "--simulate"], self.registry)
        self.assertIs(opts["simulate"], True)

    def test_invalid_arguments(self):
        for extra in (["--bogus"], ["--yes"], ["--format", "xml"], ["--limit", "0"],
                      ["--max-pages", "-1"], ["--timeout", "nan"], ["--interval", "0"],
                      ["--store", ""], ["--tz", "Not/AZone"], ["--as-of", "2026-12-21T10:00:00"],
                      ["--from", "2026-12-20"], ["--format", "json", "--format", "csv"], ["--apply=false"]):
            with self.subTest(extra=extra):
                code, out, err = self.run_cli(["product", "show", *extra])
                self.assertEqual(code, 2)
                self.assertEqual(json.loads(out)["error_type"], "parameter_error")
                self.assertTrue(err)

    def test_unknown_command_fails_without_handler(self):
        code, _, _ = self.run_cli(["unknown", "call"])
        self.assertEqual(code, 2)
        self.assertEqual(self.calls, [])

    def test_single_fixture_and_window(self):
        fixture = self.file("fixture.json", '{"known": "local"}')
        code, text, err = self.run_cli(["product", "show", "--store", "demo", "--sku", "001", "--fixture", fixture,
                                        "--from", "2026-12-12", "--to", "2026-12-21", "--tz", "UTC"])
        result = json.loads(text)
        self.assertEqual(code, 0)
        self.assertEqual(result["items"][0]["sku"], "001")
        self.assertEqual(result["items"][0]["known"], "local")
        self.assertFalse(result["source"]["platform_verified"])
        self.assertEqual(result["window"]["end_exclusive"], "2026-12-22T00:00:00+00:00")
        self.assertEqual(err, "")

    def test_dst_window_uses_business_midnights(self):
        window = validate_common({"from": "2026-03-08", "to": "2026-03-08", "tz": "America/New_York"})
        self.assertEqual(window["start_inclusive"], "2026-03-08T05:00:00+00:00")
        self.assertEqual(window["end_exclusive"], "2026-03-09T04:00:00+00:00")

    def test_reverse_dates_and_baseline_pair_rejected(self):
        for options in ({"from": "2026-12-22", "to": "2026-12-21"}, {"baseline_from": "2026-12-01"},
                        {"from": "20261212", "to": "2026-12-21"}):
            with self.assertRaises(UsageError):
                validate_common(options)

    def test_csv_mixed_order_duplicates_and_row_priority(self):
        path = self.file("mixed.csv", "row_id,store,sku\nz,demo,002\na,demo,001\nb,demo,002\nc,demo,bad\n")
        code, text, _ = self.run_cli(["product", "show", "--sku", "global", "--input", path])
        result = json.loads(text)
        self.assertEqual(code, 2)
        self.assertEqual([r["row_id"] for r in result["items"]], ["z", "a", "b", "c"])
        self.assertEqual(result["items"][2]["status"], "skipped")
        self.assertEqual(result["items"][2]["duplicate_of"], "z")
        self.assertEqual([c[2]["sku"] for c in self.calls], ["002", "001", "bad"])
        self.assertEqual(result["items"][3]["error_type"], "parameter_error")

    def test_multistore_read_expansion(self):
        code, text, _ = self.run_cli(["product", "show", "--sku", "001", "--store", "a", "--store", "b"])
        self.assertEqual(code, 0)
        self.assertEqual([i["store"] for i in json.loads(text)["items"]], ["a", "b"])

    def test_json_and_jsonl_inputs_preserve_ids(self):
        for name, body in (("one.json", '{"sku":"001"}'), ("many.json", '[{"sku":"001"}]'),
                           ("many.jsonl", '\n{"sku":"001"}\n')):
            with self.subTest(name=name):
                path = self.file(name, body)
                code, text, _ = self.run_cli(["product", "show", "--input", path])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(text)["items"][0]["sku"], "001")

    def test_numeric_identifier_rejected_per_row(self):
        path = self.file("rows.json", '[{"sku":1},{"sku":"001"}]')
        code, text, _ = self.run_cli(["product", "show", "--input", path])
        self.assertEqual(code, 2)
        self.assertEqual([i["status"] for i in json.loads(text)["items"]], ["failed", "ok"])
        self.assertEqual(len(self.calls), 1)

    def test_empty_input_is_explicit_gap(self):
        path = self.file("rows.json", "[]")
        code, text, _ = self.run_cli(["product", "show", "--input", path])
        self.assertEqual(code, 4)
        self.assertEqual(json.loads(text)["missing_reasons"], ["empty_input"])

    def test_bad_input_files(self):
        for name, text in (("bad.json", "[1]"), ("bad.jsonl", '{"a":1}\n!'), ("bad.csv", "sku,sku\n1,2\n"),
                           ("short.csv", "sku,store\n001\n"), ("long.csv", "sku\n1,2\n"),
                           ("bad.txt", "{}"), ("bad.json", "NaN")):
            with self.subTest(name=name, text=text):
                with self.assertRaises(UsageError):
                    read_rows(self.file(name, text))

    def test_missing_fixture_and_wrong_fixture_shape(self):
        for name in (str(self.root / "missing.json"), self.file("fixture.json", "[]")):
            code, _, _ = self.run_cli(["product", "show", "--fixture", name])
            self.assertEqual(code, 2)

    def test_decimal_lexeme_not_rounded(self):
        data = load_fixture(self.file("fixture.json", '{"amount":0.123456789012345678901}'))
        self.assertEqual(data["amount"], "0.123456789012345678901")

    def test_forbidden_row_controls(self):
        for key in ("apply", "simulate", "plan", "state-dir", "out", "_secret"):
            path = self.file("rows.json", json.dumps([{key: "x", "sku": "001"}]))
            code, _, _ = self.run_cli(["product", "show", "--input", path])
            self.assertEqual(code, 2)
        self.assertEqual(self.calls, [])

    def test_unknown_row_option_does_not_pass_through(self):
        path = self.file("rows.json", '[{"sku":"001","unregistered":"x"}]')
        code, _, _ = self.run_cli(["product", "show", "--input", path])
        self.assertEqual(code, 2)
        self.assertFalse(self.calls)

    def test_row_key_normalization_collision(self):
        path = self.file("rows.json", '[{"offer-id":"a","offer_id":"b"}]')
        with self.assertRaises(UsageError):
            prepare_rows({"input": path})

    def test_jsonl_csv_output_and_local_file(self):
        for fmt in ("jsonl", "csv"):
            code, text, _ = self.run_cli(["product", "show", "--sku", "001", "--format", fmt])
            self.assertEqual(code, 0)
            if fmt == "jsonl":
                row = json.loads(text.strip())
            else:
                row = next(csv.DictReader(io.StringIO(text)))
            self.assertEqual(row["sku"], "001")
            self.assertIn("envelope", row)
        path = self.root / "output.json"
        code, text, _ = self.run_cli(["product", "show", "--sku", "001", "--out", str(path)])
        self.assertEqual((code, text), (0, ""))
        self.assertEqual(json.loads(path.read_text())["status"], "ok")

    def test_output_cannot_overwrite_inputs_or_state(self):
        fixture = self.file("fixture.json", "{}")
        for out in (fixture, str(self.root / "state" / "record.json")):
            code, _, _ = self.run_cli(["product", "show", "--fixture", fixture,
                                        "--state-dir", str(self.root / "state"), "--out", out])
            self.assertEqual(code, 2)
        self.assertEqual(self.calls, [])
        self.assertEqual(Path(fixture).read_text(), "{}")

    def test_include_only_forwarded_not_collected(self):
        self.run_cli(["product", "show", "--include", "history", "--include", "keywords"])
        self.assertEqual(self.calls[0][1]["include"], ["history", "keywords"])
        self.assertEqual(self.calls[0][3], {})

    def test_source_coverage_and_partial_values_survive(self):
        payload = {"status": "partial", "coverage": {"prices": {"status": "ok", "known": "2.00"}, "stocks": {"status": "partial", "reason": "missing_snapshot"}}, "source": "synthetic"}
        registry = {"product show": spec(lambda *a: payload)}
        code, text, _ = self.run_cli(["product", "show"], registry)
        self.assertEqual(code, 4)
        self.assertEqual(json.loads(text)["items"][0]["coverage"], payload["coverage"])

    def test_status_priority_and_exit_codes(self):
        self.assertEqual(aggregate([{"status": s} for s in ("failed", "pending", "blocked")]), "blocked")
        self.assertEqual(aggregate([{"status": s} for s in ("partial", "failed", "pending")]), "pending")
        for status, expected in (("ok", 0), ("preview", 0), ("partial", 4), ("pending", 5), ("failed", 6), ("blocked", 3)):
            registry = {"product show": spec(lambda *a, status=status: {"status": status})}
            code, _, _ = self.run_cli(["product", "show"], registry)
            self.assertEqual(code, expected)

    def test_invalid_handle_contract_is_known_failure(self):
        for payload in (None, {"status": "unknown"}, {"status": "ok", "value": object()}):
            registry = {"product show": spec(lambda *a, payload=payload: payload)}
            code, text, _ = self.run_cli(["product", "show"], registry)
            self.assertEqual(code, 6)
            self.assertEqual(json.loads(text)["status"], "failed")

    def test_runtime_exception_body_is_not_printed(self):
        def broken(*args):
            raise RuntimeError("SECRET_TOKEN_SYNTHETIC")
        code, out, err = self.run_cli(["product", "show"], {"product show": spec(broken)})
        self.assertEqual(code, 6)
        self.assertNotIn("SECRET_TOKEN_SYNTHETIC", out + err)

    def test_history_cutoff_excludes_late_observations_and_windows(self):
        data = {"products": [{"sku": "current"}], "history": [
            {"observed_at": "2026-12-21T09:00:00Z", "window_end": "2026-12-12T00:00:00Z", "value": "known"},
            {"observed_at": "2026-12-21T11:00:00Z"},
            {"observed_at": "2026-12-20T10:00:00Z", "window": {"end": "2026-12-23T00:00:00Z"}},
            {"value": "no_timestamp"}]}
        filtered, coverage = filter_history(data, {"as_of": "2026-12-21T10:00:00Z"})
        self.assertEqual(len(filtered["history"]), 1)
        self.assertEqual(coverage["kept"], 1)
        self.assertEqual(sum(coverage["excluded"].values()), 3)
        self.assertEqual(len(data["history"]), 4)
        self.assertEqual(filtered["products"], data["products"])

    def test_history_unavailable_never_filled(self):
        data, coverage = filter_history({"history": []}, {"as_of": "2026-12-21T10:00:00Z"})
        self.assertEqual(data["history"], [])
        self.assertEqual(coverage["status"], "history_unavailable")

    def test_r_and_p_cannot_apply_even_simulated(self):
        safety = types.SimpleNamespace(run=lambda *a: self.fail("safety must not run"))
        with patch.dict(sys.modules, {"safety": safety}):
            for command in (["product", "show"], ["order", "preview"]):
                code, text, _ = self.run_cli([*command, "--apply", "--simulate", "--confirm-stdin", "--store", "demo"])
                self.assertEqual(code, 3)
                self.assertEqual(json.loads(text)["items"][0]["status"], "blocked")

    def test_w_non_simulated_apply_fails_before_handler(self):
        def forbidden(*args):
            self.fail("no business handler on prohibited apply")
        registry = {"price set": spec(forbidden, "W")}
        code, _, _ = self.run_cli(["price", "set", "--apply", "--store", "demo"], registry)
        self.assertEqual(code, 3)

    def test_w_requires_one_explicit_store(self):
        for args in ([], ["--store", "a", "--store", "b"]):
            code, _, _ = self.run_cli(["price", "set", *args])
            self.assertEqual(code, 3)

    def test_w_preview_safety_contract_and_duplicate_preservation(self):
        calls = []
        def run(command, options, rows, plans, state_dir):
            calls.append((command, options, rows, plans, state_dir))
            return {"status": "preview", "items": plans}
        path = self.file("rows.json", '[{"row_id":"a","sku":"001"},{"row_id":"b","sku":"001"}]')
        with patch.dict(sys.modules, {"safety": types.SimpleNamespace(run=run)}):
            code, text, _ = self.run_cli(["price", "set", "--store", "demo", "--input", path, "--state-dir", str(self.root / "state")])
        result = json.loads(text)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(calls[0][4], Path)
        self.assertEqual(len(calls[0][2]), 1)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][1]["status"], "skipped")
        self.assertFalse((self.root / "state").exists())

    def test_w_conflicting_batch_never_calls_safety(self):
        path = self.file("rows.json", '[{"sku":"001","price":"1"},{"sku":"001","price":"2"}]')
        with patch.dict(sys.modules, {"safety": types.SimpleNamespace(run=lambda *a: self.fail("conflict reached safety"))}):
            code, text, _ = self.run_cli(["price", "set", "--store", "demo", "--input", path])
        self.assertEqual(code, 3)
        self.assertEqual([i["status"] for i in json.loads(text)["items"]], ["blocked", "blocked"])

    def test_w_invalid_preview_never_calls_safety(self):
        registry = {"price set": spec(lambda *a: {"status": "preview", "request": {}}, "W")}
        with patch.dict(sys.modules, {"safety": types.SimpleNamespace(run=lambda *a: self.fail("invalid preview reached safety"))}):
            code, _, _ = self.run_cli(["price", "set", "--store", "demo"], registry)
        self.assertEqual(code, 6)

    def test_w_simulated_apply_hand_off_only(self):
        calls = []
        plan = self.file("plan.json", '{"synthetic":true}')
        def run(command, options, rows, plans, state_dir):
            calls.append(options)
            return {"status": "pending", "items": [{"status": "pending", "receipt": "simulated-only"} for _ in rows]}
        with patch.dict(sys.modules, {"safety": types.SimpleNamespace(run=run)}):
            code, text, _ = self.run_cli(["price", "set", "--store", "demo", "--sku", "001", "--apply", "--simulate", "--plan", plan, "--confirm-stdin"])
        self.assertEqual(code, 5)
        self.assertTrue(calls[0]["simulate"])
        self.assertEqual(json.loads(text)["items"][0]["sku"], "001")

    def test_w_apply_missing_plan_or_confirmation_is_blocked(self):
        code, _, _ = self.run_cli(["price", "set", "--store", "demo", "--apply", "--simulate"])
        self.assertEqual(code, 3)

    def test_safety_failure_and_invalid_count_fail_closed(self):
        for run in (lambda *a: {"status": "ok", "items": []}, lambda *a: None):
            with patch.dict(sys.modules, {"safety": types.SimpleNamespace(run=run)}):
                code, text, _ = self.run_cli(["price", "set", "--store", "demo"])
            self.assertEqual(code, 3)
            self.assertIn("safety_failed_closed", json.loads(text)["missing_reasons"])

    def test_missing_safety_preview_not_authorization(self):
        with patch("core.cli.importlib.import_module", side_effect=ImportError("synthetic")):
            code, text, _ = self.run_cli(["price", "set", "--store", "demo"])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(text)["safety_available"])

    def test_registry_load_validation_missing_and_collisions(self):
        good = types.SimpleNamespace(COMMANDS={"product show": {"id": "B02", "mode": "R", "help": "商品 --sku 001", "options": []}}, handle=lambda *a: {"status": "ok"})
        with patch("core.cli.importlib.import_module", return_value=good):
            loaded, gaps = load_registry(["synthetic"])
            self.assertEqual(loaded["product show"]["module"], "synthetic")
            self.assertEqual(gaps, {})
            with self.assertRaises(UsageError):
                load_registry(["one", "two"])
        good.COMMANDS["product show"]["mode"] = "X"
        with patch("core.cli.importlib.import_module", return_value=good):
            with self.assertRaises(UsageError):
                load_registry(["synthetic"])
        with patch("core.cli.importlib.import_module", side_effect=ImportError("missing")):
            loaded, gaps = load_registry(["missing"])
            self.assertEqual(loaded, {})
            self.assertIn("missing", gaps)


class RealEntryTests(unittest.TestCase):
    """Run python -m core in a fresh tree, using only synthetic module contracts."""
    def test_actual_module_entry_in_fresh_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(Path(__file__).parent, root / "core", ignore=shutil.ignore_patterns("__pycache__"))
            for name in ("api", "media", "trade", "orders", "growth", "finance"):
                (root / name).mkdir()
                (root / name / "__init__.py").write_text("COMMANDS = {}\ndef handle(*args): return {'status': 'failed'}\n")
            (root / "catalog").mkdir()
            (root / "catalog" / "__init__.py").write_text(
                "COMMANDS={'product show': {'id':'B02','mode':'R','help':'合成商品 --sku 001','options':[]}}\n"
                "def handle(command, options, row, data):\n"
                " return {'status':'ok','value':row.get('sku'),'source':'synthetic','known':data.get('known')}\n", encoding="utf-8")
            fixture = root / "fixture.json"
            fixture.write_text('{"known":"offline"}', encoding="utf-8")
            (root / "input.csv").write_text("row_id,sku\nsecond,002\nfirst,001\ncopy,002\n")
            env = {**os.environ, "PYTHONPATH": str(root), "PYTHONNOUSERSITE": "1"}
            def run(*args):
                return subprocess.run([sys.executable, "-m", "core", *args], cwd=root,
                                      env=env, text=True, capture_output=True, timeout=15)
            helped = run("--help")
            self.assertEqual(helped.returncode, 0, helped.stderr)
            self.assertIn("product show", helped.stdout)
            one = run("product", "show", "--store", "demo", "--sku", "001", "--fixture", str(fixture))
            self.assertEqual(one.returncode, 0, one.stderr)
            self.assertEqual(json.loads(one.stdout)["items"][0]["value"], "001")
            many = run("product", "show", "--input", "input.csv", "--format", "csv")
            self.assertEqual(many.returncode, 0, many.stderr)
            rows = list(csv.DictReader(io.StringIO(many.stdout)))
            self.assertEqual([r["row_id"] for r in rows], ["second", "first", "copy"])
            self.assertEqual(rows[2]["status"], "skipped")
            invalid = run("product", "show", "--yes")
            self.assertEqual(invalid.returncode, 2)
            blocked = run("product", "show", "--apply", "--simulate")
            self.assertEqual(blocked.returncode, 3)
            self.assertFalse((root / ".ozon-cli-state").exists())


if __name__ == "__main__":
    unittest.main()
