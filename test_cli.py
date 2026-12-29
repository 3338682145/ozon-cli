"""Synthetic CLI contract tests; no network, credentials, or real gateway required."""
from __future__ import annotations

import io
import json
import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import gateway as gateway_module
import business as business_module
import cli
import cli_args
import cli_dispatch
import contracts
import trade
import ads
import listing
from business import ALLOWED, MAX_IDS
from gateway import approved


class MCPIdentityTest(unittest.TestCase):
    def test_initialize_uses_new_identity_and_preserves_protocol(self):
        session = gateway_module._Session({})
        with (
            patch.object(gateway_module.tempfile, "TemporaryDirectory") as directory,
            patch.object(gateway_module.subprocess, "Popen", return_value=Mock()),
            patch.object(gateway_module.os, "set_blocking"),
            patch.object(gateway_module.selectors, "DefaultSelector"),
            patch.object(session, "rpc", return_value={"protocolVersion": "2024-11-05"}) as rpc,
            patch.object(session, "send") as send,
        ):
            directory.return_value.name = "/synthetic/isolated"
            session.start()
        rpc.assert_called_once_with("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "ozon-cli", "version": "1"},
        })
        self.assertNotEqual(rpc.call_args.args[1]["clientInfo"]["name"], "ozon-cli-lite")
        self.assertEqual(send.call_args.args[0], {
            "jsonrpc": "2.0", "method": "notifications/initialized",
        })


class Terminal(io.StringIO):
    def isatty(self):
        return True


class CLITest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.response = {"items": [{"sku": "123", "name": "Item"}], "complete": True, "errors": [], "meta": {}}
        self.parameters = None
        self.gateway_error = None
        self.business_error = None
        self.schema = {
            "type": "object",
            "properties": {
                "sku": {"type": "array", "items": {"type": "integer"}},
                "count": {"type": "integer", "minimum": 1, "maximum": 100},
                "enabled": {"type": "boolean"},
                "label": {"type": "string"},
                "filter": {"type": "object", "properties": {"product_id": {"type": "array", "items": {"type": "string"}}}},
            },
        }
        owner = self

        class Gateway:
            def __init__(self, store):
                owner.events.append(("gateway", store))

            def __enter__(self):
                owner.events.append(("enter",))
                return self

            def __exit__(self, *exc):
                owner.events.append(("exit",))

            def search(self, query):
                owner.events.append(("search", query))
                return {"content": [{"type": "text", "text": "approved matches"}]}

            def describe(self, op):
                owner.events.append(("describe", op))
                description = {"request_schema": owner.schema}
                if owner.parameters is not None:
                    description["parameters"] = owner.parameters
                return description

            def call(self, op, params):
                # Synthetic MCP validation outcomes, not a replacement schema engine.
                owner.events.append(("validate", op, params))
                if owner.gateway_error is not None:
                    raise ValueError(owner.gateway_error)
                if "count" in params and not 1 <= params["count"] <= 100:
                    raise ValueError("Synthetic bound violation")
                if "sku" in params and any(type(item) is not int for item in params["sku"]):
                    raise ValueError("Synthetic item type violation")
                owner.events.append(("call", op, params))
                return {"result": {"items": [{"id": 1}], "cursor": "next", "has_next": True}}

        def run(gateway, command, opts):
            owner.events.append(("run", command, opts))
            if owner.business_error is not None:
                raise ValueError(owner.business_error)
            return owner.response

        self.modules = patch.dict(sys.modules, {
            "gateway": types.SimpleNamespace(Gateway=Gateway, approved=approved),
            "business": types.SimpleNamespace(run=run, ALLOWED=ALLOWED, MAX_IDS=MAX_IDS),
            "trade": types.SimpleNamespace(READS=set(), WRITES=set()),
            "ads": types.SimpleNamespace(READS=set(), WRITES=set()),
            "listing": types.SimpleNamespace(READS=set(), WRITES=set()),
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        # Keep the real METHODS inventory used by gateway.approved. Only the
        # contract validator is isolated from these synthetic descriptions.
        self.contract_require = patch.object(contracts, "require", return_value=None)
        self.contract_require.start()
        self.addCleanup(self.contract_require.stop)

    def invoke(self, *args, input="", env=None, terminal=False):
        out = Terminal() if terminal else io.StringIO()
        err = io.StringIO()
        code = cli.main(list(args), stdin=io.StringIO(input), stdout=out, stderr=err,
                        environ={"OZON_CLI_STORE": "shop"} if env is None else env)
        return code, out.getvalue(), err.getvalue()

    def product(self, *args, **kwargs):
        return self.invoke("product", "get", "--store", "shop", *args, **kwargs)

    def calls(self, name):
        return [event for event in self.events if event[0] == name]

    def test_json_help_without_gateway_or_environment_credentials(self):
        for args in [("help", "--json"), ("--help", "--json"), ("product", "get", "--help", "--json")]:
            with self.subTest(args=args):
                code, out, err = self.invoke(*args)
                self.assertEqual(code, 0)
                help_data = json.loads(out)
                self.assertEqual(help_data["name"], "ozon-cli")
                self.assertEqual(help_data["entry"], "ozon")
                self.assertNotIn("ozon-cli-lite", out)
                self.assertNotIn("ozon-lite", out)
                self.assertTrue(all(example.startswith("ozon ")
                                    for example in help_data["examples"]))
                self.assertIn("api call OP", help_data["commands"])
                product_examples = [example for example in help_data["examples"]
                                    if "api call ProductAPI_GetProductList " in example]
                self.assertTrue(product_examples)
                for example in product_examples:
                    self.assertIn("--filter '{\"visibility\":\"ALL\"}'", example)
                self.assertEqual(err, "")
        self.assertEqual(self.events, [])

    def test_json_help_distinguishes_legacy_and_machine_exit_contracts(self):
        code, out, err = self.invoke("help", "--json", env={})
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        legacy = data["output"]
        for fragment in (
            "exit 0 does not guarantee completeness",
            "write previews and historical partial results may exit 0",
            "no_data may exit 4", "incomplete FBO results may exit 3",
            "For automation use --machine",
        ):
            self.assertIn(fragment, legacy)
        self.assertNotIn("exit 0 complete", legacy)
        machine = data["machine"]
        for fragment in (
            "exit 0 means complete success", "1 incomplete/runtime failure",
            "2 usage error", "legacy exits 3/4 normalize to 1",
            "ok=true, complete=true and exit_code=0",
            "Write previews are incomplete",
        ):
            self.assertIn(fragment, machine)
        self.assertEqual(self.events, [])

    def test_text_help_preserves_exit_contract_warnings(self):
        code, out, err = self.invoke("--help", env={})
        self.assertEqual((code, err), (0, ""))
        for fragment in (
            "exit 0 does not guarantee completeness",
            "write previews and historical partial results may exit 0",
            "no_data may exit 4", "incomplete FBO results may exit 3",
            "For automation use standalone --machine",
            "1 incomplete/runtime failure", "2 usage error",
            "ok=true, complete=true and exit_code=0",
        ):
            self.assertIn(fragment, out)
        self.assertNotIn("exit 0 complete", out)
        self.assertEqual(self.events, [])

    def test_real_contract_inventory_survives_service_isolation(self):
        self.assertIs(sys.modules["contracts"], contracts)
        self.assertIn("ProductAPI_GetProductList", contracts.METHODS)
        self.assertTrue(approved("ProductAPI_GetProductList"))
        self.assertFalse(approved("ProductAPI_ImportProductsPrices"))

    def test_help_lists_actual_commands_access_parameters_and_safety(self):
        # Use actual registration metadata, but never invoke a module service.
        modules = {"trade": trade, "ads": ads, "listing": listing}
        expected = set(ALLOWED)
        for module in modules.values():
            expected.update(module.READS)
            expected.update(module.WRITES)
        with patch.dict(sys.modules, modules):
            code, out, err = self.invoke("help", "--json", env={})
            self.assertEqual((code, err), (0, ""))
            data = json.loads(out)
            self.assertEqual(data["entry"], "ozon")
            self.assertTrue(expected <= set(data["commands"]))
            self.assertIn("api check [OP]", data["commands"])
            for module in modules.values():
                for command in module.WRITES:
                    detail = data["command_details"][command]
                    if command == "promo leave":
                        self.assertEqual(detail["access"], "blocked")
                        self.assertNotIn("--apply", detail["usage"])
                        continue
                    self.assertEqual(detail["access"], "write")
                    self.assertIn("--store STORE", detail["usage"])
                    self.assertIn("--apply", detail["usage"])
                    self.assertNotIn("--key VALUE", detail["usage"])
                for command in module.READS:
                    self.assertEqual(data["command_details"][command]["access"],
                                     "blocked" if command == "promo leave" else "read")
            for command, flag in [("price set", "--price"),
                                  ("stock set", "--quantity"),
                                  ("ads budget", "--daily-budget"),
                                  ("listing create", "--category-id"),
                                  ("image replace", "--image")]:
                self.assertIn(flag, data["command_details"][command]["usage"])
            for flag in ("--all", "--max-pages", "--apply", "--intent-id"):
                self.assertIn(flag, data["options"])
            self.assertIn("OZON_LITE_ENABLE_WRITES exactly 1", data["safety"])
            self.assertIn("preview", data["safety"])
            code, text, err = self.invoke("--help", env={})
            self.assertEqual((code, err), (0, ""))
            for command in data["commands"]:
                self.assertIn(command, text)
            self.assertTrue(text.startswith("Ozon CLI\nUsage: ozon COMMAND [OPTIONS]\n"))
            self.assertNotIn("ozon-cli-lite", text)
            self.assertNotIn("ozon-lite", text)
            for fragment in ("[read]", "[write]", "api check",
                             "--all", "--apply", "--product-id", "--price",
                             "--quantity", "--campaign-id", "--image",
                             "OZON_LITE_ENABLE_WRITES exactly 1", "no retry"):
                self.assertIn(fragment, text)
        self.assertEqual(self.events, [])

    def test_deduplicate_and_stringify_ids_with_explicit_options_only(self):
        code, out, err = self.product("--sku", "123", "--sku", "123", "--sku", "004", "--full", "--include", "attributes,stocks")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(self.calls("run"), [("run", "product get", {
            "ids": [{"sku": "123"}, {"sku": "004"}], "full": True, "include": ["attributes", "stocks"]})])
        payload = json.loads(out)
        self.assertEqual((payload["store"], payload["command"]), ("shop", "product get"))
        self.assertEqual(len(self.calls("gateway")), 1)
        self.assertEqual(len(self.calls("exit")), 1)

    def test_read_compatibility_aliases_and_sources(self):
        for alias, target in cli_dispatch.READ_ALIASES.items():
            self.events.clear()
            source = "seller"
            flags = ["--offer-id", "demo"] if target.endswith(" get") else ["--scheme", "fbo"]
            code, out, err = self.invoke(*alias.split(), "--store", "shop",
                                         "--live", source, *flags)
            self.assertEqual((code, err), (0, ""))
            opts = {"ids": [{"offer": "demo"}]} if target.endswith(" get") else {"scheme": "fbo"}
            self.assertEqual(self.calls("run"), [("run", target, opts)])
            self.assertEqual(json.loads(out)["command"], target)
        for command, source in [("price show", "performance"),
                                ("order export", "performance"),
                                ("fbo list", "performance"),
                                ("ads stats", "seller"), ("ads stats", "unknown")]:
            self.events.clear()
            code, _, _ = self.invoke(*command.split(), "--store", "shop", "--live", source)
            self.assertEqual(code, 2)
            self.assertEqual(self.events, [])
        self.events.clear()
        code, _, err = self.invoke("ads", "stats", "--store", "shop", "--live", "performance")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.calls("run"), [("run", "ads stats", {})])

    def test_fbo_export_keeps_order_alias_and_rejects_other_scheme(self):
        for flags in ([], ["--scheme", "fbo"]):
            self.events.clear()
            code, out, err = self.invoke("fbo", "export", "--store", "shop", *flags)
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(self.calls("run"), [("run", "order list", {"scheme": "fbo"})])
            self.assertEqual(json.loads(out)["command"], "order list")
        self.events.clear()
        code, out, _ = self.invoke("fbo", "export", "--store", "shop", "--scheme", "fbs")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(self.events, [])

    def test_doctor_help_uses_diagnostic_contract_without_running(self):
        import diagnostics
        with patch.object(diagnostics, "run") as run:
            for args in (("help", "--json"), ("doctor", "--help", "--json")):
                code, out, err = self.invoke(*args, env={})
                self.assertEqual((code, err), (0, ""))
                data = json.loads(out)
                detail = data["command_details"]["doctor"] if "command_details" in data else data
                self.assertEqual(detail["usage"], diagnostics.COMMANDS["doctor"])
                self.assertNotIn("--allow-network", detail["usage"])
            run.assert_not_called()
        self.assertEqual(self.events, [])

    def test_order_offer_id_filter_is_not_product_lookup(self):
        allowed = {**ALLOWED, "order list": ALLOWED["order list"] | {"offer_id", "sku"}}
        with patch.dict(sys.modules, {"business": types.SimpleNamespace(
                ALLOWED=allowed, MAX_IDS=MAX_IDS, run=sys.modules["business"].run)}):
            code, _, err = self.invoke("order", "export", "--store", "shop",
                                      "--offer-id", "demo", "--sku", "123")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(self.calls("run"), [("run", "order list", {"offer_id": "demo", "sku": "123"})])
            self.events.clear()
            code, _, _ = self.invoke("order", "export", "--store", "shop",
                                     "--offer-id", "one", "--offer-id", "two")
            self.assertEqual(code, 2)
            self.assertEqual(self.events, [])

    def test_new_business_options_are_forwarded_without_losing_page_bound(self):
        allowed = {**ALLOWED, "order list": ALLOWED["order list"] |
                   {"complete_days", "tz", "as_of", "max_pages"}}
        with patch.dict(sys.modules, {"business": types.SimpleNamespace(
                ALLOWED=allowed, MAX_IDS=MAX_IDS, run=sys.modules["business"].run)}):
            code, _, err = self.invoke("order", "export", "--store", "shop",
                                      "--complete-days", "2", "--tz", "Europe/Moscow",
                                      "--as-of", "2025-01-03T12:00:00+03:00",
                                      "--limit", "1", "--max-pages", "3")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.calls("run"), [("run", "order list", {
            "complete_days": 2, "tz": "Europe/Moscow", "as_of": "2025-01-03T12:00:00+03:00",
            "limit": 1, "max_pages": 3, "all": True})])

    def test_real_business_paginates_limit_plus_max_pages_via_main(self):
        for bound, expected_code, expected_pages in [(3, 0, 2), (1, 1, 1)]:
            calls = []

            class Gateway:
                def __init__(self, store):
                    self.store = store

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    pass

                def call(self, operation, params):
                    calls.append((operation, params))
                    page = len(calls)
                    return {"result": {"postings": [{"posting_number": str(page)}],
                                       "cursor": "next" if page == 1 else "",
                                       "has_next": page == 1}}

            with patch.dict(sys.modules, {
                    "business": business_module,
                    "gateway": types.SimpleNamespace(Gateway=Gateway)}):
                code, out, err = self.invoke("order", "export", "--store", "shop",
                    "--scheme", "fbo", "--from", "2025-01-01", "--to", "2025-01-02",
                    "--limit", "1", "--max-pages", str(bound), "--live", "seller")
            self.assertEqual(code, expected_code, err)
            data = json.loads(out)
            self.assertEqual(len(calls), expected_pages)
            self.assertEqual(data["meta"]["pages"], expected_pages)
            self.assertEqual(data["complete"], expected_code == 0)
            self.assertTrue(all(op == business_module.OPS["fbo"] for op, _ in calls))
            self.assertEqual(calls[0][1]["limit"], 1)
            if expected_pages == 2:
                self.assertEqual(calls[1][1]["cursor"], "next")
            else:
                self.assertEqual(data["meta"]["next_cursor"], "next")

    def test_real_terminal_order_query_is_not_always_a_full_snapshot(self):
        for command in ("order list", "order export", "fbo export"):
            for scheme in ("fbs", "fbo"):
                if command == "fbo export" and scheme != "fbo":
                    continue
                for options in ({}, {"cursor": "last-page"}, {"status": "delivered"},
                                {"cursor": "last-page", "status": "delivered"}):
                    with self.subTest(command=command, scheme=scheme, options=options):
                        calls = []

                        class Gateway:
                            def __init__(self, store):
                                pass

                            def __enter__(self):
                                return self

                            def __exit__(self, *exc):
                                pass

                            def call(self, operation, params):
                                calls.append((operation, params))
                                return {"result": {"postings": [{"posting_number": "terminal"}],
                                                   "cursor": "", "has_next": False}}

                        flags = [part for key, value in options.items()
                                 for part in ("--" + key, value)]
                        with patch.dict(sys.modules, {"business": business_module,
                                "gateway": types.SimpleNamespace(Gateway=Gateway)}):
                            code, out, err = self.invoke(*command.split(), "--store", "shop",
                                "--live", "seller", "--scheme", scheme,
                                "--from", "2025-01-01", "--to", "2025-01-02", *flags)
                        self.assertEqual((code, err), (0, ""))
                        data = json.loads(out)
                        self.assertTrue(data["complete"])
                        self.assertEqual(data["errors"], [])
                        self.assertEqual(data["items"], [{"posting_number": "terminal"}])
                        self.assertEqual(data["command"], "order list")
                        self.assertEqual(data["meta"]["pages"], 1)
                        self.assertIsNone(data["meta"]["next_cursor"])
                        self.assertEqual(data["meta"]["scheme"], scheme)
                        if options:
                            self.assertIs(data["meta"]["projected"], True)
                        else:
                            self.assertNotIn("projected", data["meta"])
                        self.assertEqual(len(calls), 1)
                        operation, params = calls[0]
                        self.assertEqual(operation, business_module.OPS[scheme])
                        self.assertEqual(params["cursor"], options.get("cursor", ""))
                        self.assertEqual(params["filter"].get("status"),
                                         [options["status"]] if "status" in options else None)

    def test_real_order_line_projection_via_main(self):
        products = [{"sku": 123, "offer_id": "demo"}, {"sku": 456, "offer_id": "other"}]

        class Gateway:
            def __init__(self, store):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

            def call(self, operation, params):
                return {"result": {"postings": [{"posting_number": "synthetic", "products": products}],
                                   "cursor": "", "has_next": False}}

        for flag, value in (("--sku", "123"), ("--offer", "demo"), ("--offer-id", "demo")):
            with patch.dict(sys.modules, {"business": business_module,
                    "gateway": types.SimpleNamespace(Gateway=Gateway)}):
                code, out, err = self.invoke("order", "list", "--store", "shop", "--live", "seller",
                    "--scheme", "fbo", "--from", "2025-01-01", "--to", "2025-01-02", flag, value)
            self.assertEqual((code, err), (0, ""))
            data = json.loads(out)
            self.assertEqual(data["items"][0]["products"], products[:1])
            self.assertTrue(data["meta"]["projected"])
            self.assertEqual(data["meta"]["scheme"], "fbo")
            self.assertEqual(data["meta"]["range"]["from"], "2025-01-01")
            self.assertEqual(data["meta"]["range"]["to"], "2025-01-02")
            self.assertEqual(len(products), 2)

    def test_supply_and_order_fbo_are_distinct_legacy_reads(self):
        for words, opts in [(('fbo', 'list'), {}),
                            (('order', 'list', '--scheme', 'fbo'), {"scheme": "fbo"})]:
            self.events.clear()
            code, _, err = self.invoke(*words, "--store", "shop")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(self.calls("run"), [("run", " ".join(words[:2]), opts)])

    def test_raw_module_registry_drives_help_and_real_entrypoint(self):
        for name in ("supply", "records", "history"):
            command = name + " export"
            run = Mock(return_value=1)
            module = types.SimpleNamespace(COMMANDS={command: "--store STORE --limit N"}, run=run)
            with patch.object(cli_dispatch, "_raw_modules", return_value=iter([module])):
                code, text, err = self.invoke("help", "--json", env={})
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(text)["command_details"][command], {
                "access": "read", "usage": module.COMMANDS[command]})
            raw = ["--store", "shop", "--limit", "1", "--max-pages", "3",
                   "--tz=Europe/Moscow", "--live", "seller"]
            with patch.object(cli_dispatch, "_raw_modules", return_value=iter([module])):
                code, _, err = self.invoke("--store", "shop", name, "export", *raw[2:])
            self.assertEqual((code, err), (1, ""))
            args = run.call_args.args
            self.assertEqual(args[:2], (command, raw))
            self.assertEqual(args[-1], {"OZON_CLI_STORE": "shop"})
            self.assertEqual(self.events, [])

    def test_extended_registry_discovers_commands_without_copying_tables(self):
        import importlib
        names = ("supply", "records", "history", "opstasks", "seller")
        modules = [importlib.import_module(name) for name in names]
        code, out, err = self.invoke("help", "--json", env={})
        self.assertEqual((code, err), (0, ""))
        details = json.loads(out)["command_details"]
        for module in modules:
            for command, usage in module.COMMANDS.items():
                self.assertEqual(details[command], {"access": "read", "usage": usage})
                with patch.object(module, "run", return_value=4) as run:
                    code, _, err = self.invoke(*command.split(), "--json", "--collect")
                self.assertEqual((code, err), (4, ""))
                self.assertEqual(run.call_args.args[:2], (command, ["--json", "--collect"]))
        self.assertEqual(self.events, [])

    def test_registered_switches_before_or_between_words_preserve_raw_argv(self):
        switches = ["--json", "--allow-network", "--confirm-report-access", "--collect"]
        for flag in switches:
            for raw in ([flag, "ops", "review"], ["ops", flag, "review"]):
                run = Mock(return_value=0)
                module = types.SimpleNamespace(COMMANDS={"ops review": ""}, run=run)
                with patch.object(cli_dispatch, "_raw_modules", return_value=iter([module])):
                    code, _, err = self.invoke(*raw, "--store=shop")
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(run.call_args.args[:2], ("ops review", [flag, "--store=shop"]))
        self.assertEqual(self.events, [])

    def test_market_browser_switch_routes_and_normalizes_only_explicit_permissions(self):
        import seller
        env = {"OZON_CLI_STORE": "shop", "OZON_CLI_STORES": json.dumps({
            "shop": {"aliases": ["demo"]}})}
        for permissions in ([], ["--allow-network"], ["--allow-browser"],
                            ["--allow-network", "--allow-browser"]):
            for store, normalized in ((["--store", "demo"], ["--store", "shop"]),
                                      (["--store=demo"], ["--store=shop"])):
                for between in (False, True):
                    with self.subTest(permissions=permissions, store=store, between=between):
                        controls = [*permissions, *store]
                        raw = (["market", *controls, "wts"] if between
                               else [*controls, "market", "wts"])
                        with patch.object(seller, "run", return_value=3) as run:
                            code, out, err = self.invoke(*raw, env=env)
                        self.assertEqual((code, out, err), (3, "", ""))
                        run.assert_called_once()
                        self.assertEqual(run.call_args.args[:2],
                                         ("market wts", [*permissions, *normalized]))
                        self.assertEqual(run.call_args.args[-1], env)
        self.assertEqual(self.events, [])

    def test_doctor_real_script_entry_preserves_streams_environment_and_arguments(self):
        entry = str(Path(cli.__file__))
        out, err, source = io.StringIO(), io.StringIO(), io.StringIO()
        run = Mock(return_value=3)
        raw = ["--json", "doctor", "--allow-network", "--confirm-report-access", "--collect"]
        with patch.dict(sys.modules, {"diagnostics": types.SimpleNamespace(run=run)}), \
                patch.object(sys, "argv", [entry, *raw]), \
                patch.object(sys, "stdout", out), patch.object(sys, "stderr", err), \
                patch.object(sys, "stdin", source), patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(entry, run_name="__main__")
            args = run.call_args.args
            self.assertEqual(args[:2], ("doctor", [raw[0], *raw[2:]]))
            self.assertIs(args[2], source)
            self.assertIs(args[3], out)
            self.assertIs(args[4], err)
            self.assertEqual(dict(args[5]), {})
        self.assertEqual(result.exception.code, 3)
        code, text, err = self.invoke("help", "--json", env={})
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(text)["command_details"]["doctor"]["access"], "diagnostic")
        self.assertEqual(self.events, [])

    def test_store_aliases_only_rewrite_store_controls_not_api_values(self):
        config = json.dumps({"shop": {"aliases": ["demo"]}})
        env = {"OZON_CLI_STORE": "shop", "OZON_CLI_STORES": config}
        for store in (["--store", "demo"], ["--store=demo"]):
            for value in ("demo", "--store=demo", "--store"):
                self.events.clear()
                code, _, err = self.invoke("api", "call", "ProductAPI_GetProductInfoList",
                                           *store, "--label", value, env=env)
                self.assertEqual(code, 0, err)
                self.assertEqual(self.calls("gateway"), [("gateway", "shop")])
                self.assertEqual(self.calls("call")[0][2], {"label": value})
        self.schema["properties"]["collect"] = {"type": "string"}
        self.events.clear()
        code, _, err = self.invoke("api", "call", "ProductAPI_GetProductInfoList",
                                   "--store=demo", "--collect", "--store=demo", env=env)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.calls("call")[0][2], {"collect": "--store=demo"})
        self.events.clear()
        code, _, err = self.invoke("product", "get", "--sku", "1", env={
            **env, "OZON_DEFAULT_STORE": "demo"})
        self.assertEqual(code, 0, err)
        self.assertEqual(self.calls("gateway"), [("gateway", "shop")])
        self.events.clear()
        code, _, _ = self.invoke("product", "get", "--sku", "1", env=env)
        self.assertEqual(code, 2)
        code, _, _ = self.invoke("product", "get", "--store", "demo", "--sku", "1",
                                 env={**env, "OZON_CLI_STORE": "demo"})
        self.assertEqual(code, 2)
        self.assertEqual(self.events, [])

    def test_observations_candidate_store_alias_is_normalized_before_history(self):
        import history
        env = {"OZON_CLI_STORE": "shop", "OZON_CLI_STORES": json.dumps({
            "shop": {"aliases": ["demo"]}})}
        for store, normalized in ((["--store", "demo"], ["--store", "shop"]),
                                  (["--store=demo"], ["--store=shop"])):
            for candidate_first in (True, False):
                with self.subTest(store=store, candidate_first=candidate_first):
                    raw = ["--candidate", *store] if candidate_first else [*store, "--candidate"]
                    expected = (["--candidate", *normalized] if candidate_first
                                else [*normalized, "--candidate"])
                    with patch.object(history, "run", return_value=0) as run:
                        code, out, err = self.invoke("data", "observations", *raw, env=env)
                    self.assertEqual((code, out, err), (0, "", ""))
                    run.assert_called_once()
                    self.assertEqual(run.call_args.args[:2], ("data observations", expected))
                    self.assertEqual(run.call_args.args[-1], env)
        self.assertEqual(self.events, [])

    def test_registered_module_failure_never_falls_through_or_leaks(self):
        for outcome in (None, ValueError("DO_NOT_ECHO"), RuntimeError("DO_NOT_ECHO")):
            run = Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=outcome)
            module = types.SimpleNamespace(COMMANDS={"supply export": ""}, run=run)
            with patch.object(cli_dispatch, "_raw_modules", return_value=iter([module])):
                code, out, err = self.invoke("supply", "export", "--apply")
            self.assertNotEqual(code, 0)
            self.assertNotIn("DO_NOT_ECHO", out + err)
            self.assertEqual(self.events, [])
            run.assert_called_once()

    def test_real_history_no_data_exit_four_preserves_json_and_empty_stderr(self):
        import history
        report = {
            "tool": {"name": "ozondata-sku-pilot", "mode": "cli", "schemaVersion": "1"}, "status": "no_data",
            "query": {"store": "shop", "sku": "123", "from": "2025-01-01",
                      "to": "2025-01-01", "format": "json",
                      "asOf": {"value": "2025-01-02T00:00:00Z"}},
            "coverage": {}, "gaps": [], "sources": [], "unavailable": [],
        }
        child = types.SimpleNamespace(returncode=4, stdout=json.dumps(report).encode())
        with patch.object(history.subprocess, "run", return_value=child) as transport:
            code, out, err = self.invoke("ops", "history", "--store", "shop",
                "--live", "ozondata", "--sku", "123", "--as-of", "2025-01-02T00:00:00Z",
                "--from", "2025-01-01", "--to", "2025-01-01", env={})
        self.assertEqual((code, err), (4, ""))
        self.assertEqual(json.loads(out)["status"], "no_data")
        self.assertEqual(json.loads(out)["query"], report["query"])
        transport.assert_called_once()
        self.assertEqual(self.events, [])

    def test_real_supply_missing_binding_is_only_stderr_json_exit_three(self):
        import supply
        with patch.object(supply, "Gateway") as gateway:
            code, out, err = self.invoke("supply", "export", "--store", "shop",
                                         "--live", "seller", env={})
        self.assertEqual((code, out), (3, ""))
        self.assertEqual(json.loads(err)["status"], "blocked")
        self.assertFalse(json.loads(err)["coverage"]["complete"])
        gateway.assert_not_called()
        self.assertEqual(self.events, [])

    def test_supply_export_help_is_specific_and_offline(self):
        import supply
        with patch.object(supply, "Gateway") as gateway:
            code, out, err = self.invoke("supply", "export", "--help", env={})
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Usage: ozon supply export", out)
        self.assertIn("--supply-id", out)
        self.assertIn("--live seller", out)
        self.assertNotIn("price set", out)
        gateway.assert_not_called()
        self.assertEqual(self.events, [])

    def test_business_capture_and_projection_preserve_envelope(self):
        for command in ("order list", "ads stats", "stock get", "price get"):
            for projected in (False, True):
                with self.subTest(command=command, projected=projected):
                    self.events.clear()
                    meta = {"range": {"from": "2025-01-01", "to": "2025-01-02"},
                            "scheme": "fbo", "next_cursor": "next"}
                    self.response = {"items": [{"sku": "123", "price": 10}],
                                     "complete": False, "errors": ["Page limit reached"], "meta": meta}
                    flags = ["--sku", "123"] if command.endswith(" get") else []
                    if projected:
                        flags += ["--fields", "sku"]
                    code, out, err = self.invoke(*command.split(), "--store", "shop", *flags)
                    self.assertEqual(code, 1)
                    data = json.loads(out)
                    self.assertRegex(data["capturedAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
                    self.assertEqual((data["store"], data["command"]), ("shop", command))
                    self.assertEqual(data["complete"], False)
                    self.assertEqual(data["errors"], self.response["errors"])
                    self.assertEqual(data["meta"], {**meta, **({"projected": True} if projected else {})})
                    self.assertEqual(data["items"], [{"sku": "123"}] if projected else self.response["items"])
                    self.assertNotIn("capturedAt", self.response)
                    self.assertNotIn("projected", meta)
                    self.assertIn("Partial", err)

    def test_dedicated_read_live_sources_are_removed_only_when_matching(self):
        for module in (trade, ads, listing):
            for command in module.READS:
                source = "performance" if command.startswith("ads ") else "seller"
                for supplied in (source, "seller" if source == "performance" else "performance"):
                    self.events.clear()
                    with patch.dict(sys.modules, {"trade": trade, "ads": ads, "listing": listing}), \
                            patch.object(module, "read", return_value={"items": []}) as read:
                        code, _, err = self.invoke(*command.split(), "--store", "shop", "--live", supplied)
                    if supplied == source:
                        self.assertEqual((code, err), (0, ""))
                        self.assertEqual(read.call_args.args[2], {})
                    else:
                        self.assertEqual(code, 2)
                        read.assert_not_called()
                        self.assertEqual(self.events, [])
        for flags in (("--live", "seller", "--live", "seller"), ("--live", "unknown")):
            self.events.clear()
            with patch.dict(sys.modules, {"trade": trade}), patch.object(trade, "read") as read:
                code, _, _ = self.invoke("warehouse", "list", "--store", "shop", *flags)
            self.assertEqual(code, 2)
            read.assert_not_called()
            self.assertEqual(self.events, [])
        for module in (trade, ads, listing):
            for command in module.WRITES:
                with patch.dict(sys.modules, {"trade": trade, "ads": ads, "listing": listing}), \
                        patch("guard.execute") as execute:
                    code, _, _ = self.invoke(*command.split(), "--store", "shop", "--live", "seller")
                self.assertEqual(code, 2)
                execute.assert_not_called()

    def test_order_line_filters_mark_projection_and_live_replay_is_rejected(self):
        for flags in (("--sku", "123"), ("--offer", "demo"), ("--offer-id", "demo")):
            code, out, err = self.invoke("order", "list", "--store", "shop", *flags)
            self.assertEqual((code, err), (0, ""))
            self.assertTrue(json.loads(out)["meta"]["projected"])
        self.events.clear()
        for command in ("order list", "order export"):
            code, out, err = self.invoke(*command.split(), "--store", "shop", "--live", "seller",
                                         "--as-of", "2025-01-02T00:00:00Z")
            self.assertEqual((code, out), (2, ""))
            self.assertIn("Go", err)
            self.assertEqual(self.events, [])

    def test_compatibility_flags_do_not_become_raw_api_controls(self):
        self.schema = {"type": "object", "properties": {"offer-id": {"type": "string"}}}
        code, _, err = self.invoke("api", "call", "ProductAPI_GetProductInfoList",
                                  "--store", "shop", "--offer-id", "demo")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.calls("call")[0][2], {"offer-id": "demo"})

    def test_csv_stdin_and_json_stdin(self):
        for data, expected in [
            ("offer\n001\n001\nxyz\n", [{"offer": "001"}, {"offer": "xyz"}]),
            ('[{"product_id":123},{"product_id":"123"}]', [{"product_id": "123"}]),
        ]:
            with self.subTest(data=data):
                self.events.clear()
                code, _, _ = self.product("--input", "-", input=data)
                self.assertEqual(code, 0)
                self.assertEqual(self.calls("run")[0][2], {"ids": expected})

    def test_input_files_are_read_once(self):
        with patch.object(cli_args, "_read", return_value='[{"sku":"7"}]') as read:
            code, _, _ = self.product("--input", "input.json")
        self.assertEqual(code, 0)
        self.assertEqual(read.call_count, 1)

    def test_local_listing_validation_rejects_live_before_reading_draft(self):
        with patch.object(cli_args, "_read", side_effect=AssertionError("must not read draft")) as read:
            code, out, err = self.invoke("listing", "validate", "--draft", "-", "--live", "seller")
        read.assert_not_called()
        self.assertEqual((code, out, err), (2, "", "Use --draft FILE|- [--catalog FILE].\n"))
        self.assertEqual(self.events, [])

    def test_bad_identifier_input_zero_requests(self):
        cases = [
            (("--sku", "1", "--offer", "a"), ""),
            (("--sku", "1", "--input", "-"), "sku\n1\n"),
            (("--input", "-"), '[{"sku":"1"},{"offer":"a"}]'),
            (("--input", "-"), '[{"sku":"1","offer":"a"}]'),
            (("--input", "-"), '[{"sku":true}]'),
            (("--input", "-"), '[{"sku":"1","sku":"2"}]'),
            (("--input", "-"), "sku,offer\n1,a\n"),
            (("--input", "-"), "sku\n\n"),
            (("--input", "-"), "[]"),
            (("--sku", ""), ""),
            ((), ""),
        ]
        for args, data in cases:
            with self.subTest(args=args, data=data):
                self.events.clear()
                code, out, _ = self.product(*args, input=data)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(self.events, [])

    def test_resource_limits(self):
        for data in ["x" * (cli_args.MAX_BYTES + 1), "sku\n" + "1\n" * (MAX_IDS + 1)]:
            self.events.clear()
            self.assertEqual(self.product("--input", "-", input=data)[0], 2)
            self.assertEqual(self.events, [])

    def test_store_binding_and_no_implicit_binding_default(self):
        for env in [{}, {"OZON_CLI_STORE": "shop"}]:
            self.assertEqual(self.invoke("product", "get", "--sku", "1", env=env)[0], 2)
        self.assertEqual(self.events, [])
        self.assertEqual(self.product("--sku", "1", env={"OZON_CLI_STORE": "other"})[0], 2)
        self.assertEqual(self.events, [])
        code, _, _ = self.invoke("product", "get", "--sku", "1", env={"OZON_DEFAULT_STORE": "shop", "OZON_CLI_STORE": "shop"})
        self.assertEqual(code, 0)
        self.assertEqual(self.calls("gateway"), [("gateway", "shop")])

    def test_search_and_describe_without_store(self):
        self.assertEqual(self.invoke("api", "search", "stock info", env={})[0], 0)
        self.assertEqual(self.invoke("api", "describe", "ProductAPI_GetProductInfoStocks", env={})[0], 0)
        self.assertEqual(self.calls("gateway"), [("gateway", None), ("gateway", None)])
        self.assertEqual(self.calls("call"), [])

    def test_business_dates_types_and_no_default_options(self):
        code, _, _ = self.invoke("order", "list", "--store", "shop", "--from", "2025-01-01", "--to", "2025-01-02T00:00:00Z", "--limit", "10", "--all", "--scheme", "fbs", "--status", "delivered")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls("run")[0][2], {"from": "2025-01-01", "to": "2025-01-02T00:00:00Z", "limit": 10, "all": True, "scheme": "fbs", "status": "delivered"})
        self.events.clear()
        self.assertEqual(self.invoke("ads", "stats", "--store", "shop")[0], 0)
        self.assertEqual(self.calls("run")[0][2], {})

    def test_invalid_business_options_zero_requests(self):
        cases = [
            ("product", "get", "--sku", "1", "--days", "3"),
            ("order", "list", "--product-id", "1"),
            ("order", "list", "--scheme", "FBS"),
            ("order", "list", "--limit", "0"),
            ("order", "list", "--days", "367"),
            ("order", "list", "--days", "2", "--from", "2025-01-01"),
            ("order", "list", "--from", "2025-01-02", "--to", "2025-01-01"),
            ("order", "list", "--from", "2025-01-01T00:00:00+03:00"),
            ("ads", "stats", "--all"),
        ]
        for args in cases:
            with self.subTest(args=args):
                self.events.clear()
                self.assertEqual(self.invoke(*args, "--store", "shop")[0], 2)
                self.assertEqual(self.events, [])

    def test_partial_truncation_preserves_payload_and_metadata(self):
        for meta, errors in [({"reason": "repeated_cursor", "cursor": "same"}, ["Pagination stopped"]), ({"truncated": True}, [])]:
            self.response.update(complete=False, errors=errors, meta=meta)
            code, out, err = self.product("--sku", "123")
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertEqual(payload["items"], self.response["items"])
            self.assertEqual(payload["meta"], meta)
            self.assertIn("Partial", err)

    def test_errors_force_nonzero_even_if_complete(self):
        self.response["errors"] = ["One item failed"]
        self.assertEqual(self.product("--sku", "123")[0], 1)

    def test_output_fields_csv_table_and_pipe_default(self):
        self.response["items"] = [{"sku": "123", "details": {"price": 5}, "name": "=BAD\n\x1b[31m"}]
        code, out, _ = self.product("--sku", "123", "--fields", "sku,details.price")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["items"], [{"sku": "123", "details.price": 5}])
        code, out, _ = self.product("--sku", "123", "--format", "csv", "--fields", "name")
        self.assertEqual(code, 0)
        self.assertIn("'=BAD", out)
        self.assertNotIn("\x1b", out)
        code, out, _ = self.product("--sku", "123", terminal=True)
        self.assertEqual(code, 0)
        self.assertIn("sku", out)
        self.assertNotIn("\x1b", out)
        self.assertEqual(self.product("--sku", "123", "--json", "--format", "table")[0], 2)

    def test_raw_api_typed_fields_and_single_page(self):
        code, out, err = self.invoke("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", "--sku", "[1,2]", "--count", "2", "--enabled", "true", "--label", "001", "--filter", '{"product_id":["7"]}')
        self.assertEqual(code, 0)
        self.assertEqual(self.calls("call")[0][2], {"sku": [1, 2], "count": 2, "enabled": True, "label": "001", "filter": {"product_id": ["7"]}})
        self.assertEqual(json.loads(out)["result"]["cursor"], "next")
        self.assertIn("single-page", err)
        self.assertEqual(len(self.calls("call")), 1)

    def test_raw_body_stdin(self):
        code, _, _ = self.invoke("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", "--body", "-", input='{"sku":[1],"count":3}')
        self.assertEqual(code, 0)
        self.assertEqual(self.calls("call")[0][2], {"sku": [1], "count": 3})

    def test_mutation_and_credentials_denied_before_gateway(self):
        cases = [
            (("api", "call", "DeleteProduct", "--store", "shop"), ""),
            (("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", "--api-key", "DO_NOT_ECHO"), ""),
            (("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", "--body", "-"), '{"filter":{"client_secret":"DO_NOT_ECHO"}}'),
            (("product", "get", "--store", "shop", "--sku", "1", "--api-key", "DO_NOT_ECHO"), ""),
        ]
        for args, data in cases:
            with self.subTest(args=args):
                self.events.clear()
                code, out, err = self.invoke(*args, input=data)
                self.assertEqual(code, 2)
                self.assertEqual(self.events, [])
                self.assertNotIn("DO_NOT_ECHO", out + err)

    def test_ambiguous_unknown_duplicate_and_invalid_fields_no_call(self):
        for fields in [("--count", "01"), ("--enabled", "yes"), ("--unknown", "secret"), ("--count", "1", "--count", "2"), ("--count", "101"), ("--sku", '["1"]')]:
            with self.subTest(fields=fields):
                self.events.clear()
                code, _, _ = self.invoke("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", *fields)
                self.assertEqual(code, 2)
                self.assertEqual(self.calls("call"), [])
        self.schema["properties"]["count"] = {"oneOf": [{"type": "string"}, {"type": "integer"}]}
        self.assertEqual(self.invoke("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", "--count", "2")[0], 2)
        self.assertEqual(self.calls("call"), [])

    def test_body_conflicts_required_fields_and_strict_json(self):
        self.schema["required"] = ["count"]
        for data in ['{}', '[]', '{"count":1,"count":2}', '{"count":NaN}', '{"count":2,"unknown":1}']:
            self.events.clear()
            self.assertEqual(self.invoke("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", "--body", "-", input=data)[0], 2)
            self.assertEqual(self.calls("call"), [])
        self.events.clear()
        self.assertEqual(self.invoke("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop", "--body", "-", "--count", "2", input='{"count":1}')[0], 2)
        self.assertEqual(self.events, [])

    def test_eleventh_read_operation_uses_real_approval(self):
        self.assertTrue(approved("ProductAPI_GetProductList"))
        self.schema = {"type": "object", "properties": {"limit": {"type": "integer"}}}
        code, out, err = self.invoke("api", "call", "ProductAPI_GetProductList",
                                     "--store", "shop", "--limit", "1", "--format", "json")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls("call"), [("call", "ProductAPI_GetProductList", {"limit": 1})])
        self.assertEqual(json.loads(out)["result"]["cursor"], "next")
        self.assertIn("single-page", err)

    def test_raw_api_rejects_projection_and_non_json_before_gateway(self):
        for flags in [("--fields", "id", "--format", "csv"),
                      ("--fields", "id"), ("--format", "csv"),
                      ("--format", "table")]:
            with self.subTest(flags=flags):
                self.events.clear()
                code, out, err = self.invoke(
                    "api", "call", "ProductAPI_GetProductList", "--store", "shop",
                    "--limit", "1", *flags)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("raw JSON page", err)
                self.assertEqual(self.events, [])

    def test_binding_required_and_store_syntax_matches_gateway(self):
        for env in [{}, {"OZON_CLI_STORE": ""}, {"OZON_CLI_STORE": "bad.name"},
                    {"OZON_CLI_STORE": "x" * 65}]:
            for args in [("product", "get", "--sku", "1"),
                         ("api", "call", "SellerAPI_SellerInfo")]:
                with self.subTest(env=env, args=args):
                    code, out, err = self.invoke(*args, "--store", "shop", env=env)
                    self.assertEqual(code, 2)
                    self.assertEqual(out, "")
                    self.assertIn("OZON_CLI_STORE", err)
                    self.assertEqual(self.events, [])
        for store in ["bad.name", "x" * 65, "", "a/b"]:
            self.assertEqual(self.invoke("product", "get", "--sku", "1", "--store", store,
                                         env={"OZON_CLI_STORE": store})[0], 2)
            self.assertEqual(self.events, [])
        for store in ["_shop", "-shop", "x" * 64]:
            self.events.clear()
            self.assertEqual(self.invoke("product", "get", "--sku", "1", "--store", store,
                                         env={"OZON_CLI_STORE": store})[0], 0)
            self.assertEqual(self.calls("gateway"), [("gateway", store)])

    def test_store_single_dash_value_matches_equals_syntax(self):
        for command in [("product", "get", "--sku", "1"),
                        ("api", "call", "SellerAPI_SellerInfo")]:
            for flags in [("--store", "-shop"), ("--store=-shop",)]:
                with self.subTest(command=command, flags=flags):
                    self.events.clear()
                    code, _, _ = self.invoke(*command, *flags, env={"OZON_CLI_STORE": "-shop"})
                    self.assertEqual(code, 0)
                    self.assertEqual(self.calls("gateway"), [("gateway", "-shop")])

    def test_store_does_not_consume_double_dash_options(self):
        for option in ["--json", "--full", "--unknown", "--", "--store=-shop"]:
            with self.subTest(option=option):
                self.events.clear()
                code, out, _ = self.invoke("product", "get", "--sku", "1",
                                           "--store", option, env={"OZON_CLI_STORE": "-shop"})
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(self.events, [])

    def test_write_body_cannot_authorize_and_is_not_read(self):
        self.assertFalse(approved("DeleteProduct"))
        with patch.object(cli_args, "_read", side_effect=AssertionError("must not read body")):
            code, out, _ = self.invoke("api", "call", "DeleteProduct", "--store", "shop",
                                       "--body", "-", input='{"operation":"SellerAPI_SellerInfo","approved":true}')
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(self.events, [])

    def test_null_schema_seller_allows_empty_call_only(self):
        self.schema = None
        code, _, _ = self.invoke("api", "call", "SellerAPI_SellerInfo", "--store", "shop")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls("call"), [("call", "SellerAPI_SellerInfo", {})])
        for args, text in [(("--label", "x"), ""), (("--body", "-"), '{"label":"x"}')]:
            self.events.clear()
            self.assertEqual(self.invoke("api", "call", "SellerAPI_SellerInfo", "--store", "shop",
                                         *args, input=text)[0], 2)
            self.assertEqual(self.calls("call"), [])
        self.events.clear()
        self.assertEqual(self.invoke("api", "call", "SellerAPI_SellerInfo", "--store", "shop",
                                     "--body", "-", input='{}')[0], 0)

    def test_null_schema_query_parameters_and_gateway_validation(self):
        self.schema = None
        self.parameters = [
            {"name": "dateFrom", "in": "query", "type": "string", "required": True},
            {"name": "dateTo", "in": "query", "schema": {"type": "string"}, "required": True},
            {"name": "campaignIds", "in": "query", "schema": {"type": "array", "items": {"type": "integer"}}},
        ]
        args = ("api", "call", "GetCampaignDailyStats", "--store", "shop")
        self.assertEqual(self.invoke(*args, "--dateFrom", "2025-01-01")[0], 2)
        self.assertEqual(self.calls("call"), [])
        code, _, _ = self.invoke(*args, "--dateFrom", "2025-01-01", "--dateTo", "2025-01-02",
                                 "--campaignIds", "[7,8]")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls("call")[0][2], {
            "dateFrom": "2025-01-01", "dateTo": "2025-01-02", "campaignIds": [7, 8]})
        self.events.clear()
        self.gateway_error = "PLATFORM_RAW DO_NOT_ECHO"
        code, out, err = self.invoke(*args, "--dateFrom", "bad-date", "--dateTo", "bad-date")
        self.assertEqual(code, 2)
        self.assertEqual(len(self.calls("validate")), 1)
        self.assertEqual(self.calls("call"), [])
        self.assertNotIn("PLATFORM_RAW", out + err)
        self.assertNotIn("DO_NOT_ECHO", out + err)

    def test_specialized_schema_constraints_are_delegated(self):
        self.schema["properties"]["label"] = {"type": "string", "format": "date", "pattern": "synthetic"}
        self.assertEqual(self.invoke("api", "call", "ProductAPI_GetProductInfoList", "--store", "shop",
                                     "--label", "2025-01-01")[0], 0)
        self.assertEqual(len(self.calls("validate")), 1)

    def test_business_status_is_owned_by_run(self):
        self.assertEqual(self.invoke("fbo", "list", "--store", "shop", "--status", "pending")[0], 0)
        self.assertEqual(self.calls("run")[0], ("run", "fbo list", {"status": "pending"}))
        for args in [("order", "list", "--status", "COMPLETED"),
                     ("order", "list", "--scheme", "fbo", "--status", "driver_pickup"),
                     ("fbo", "list", "--status", "delivered")]:
            self.events.clear()
            self.business_error = "Invalid synthetic status DO_NOT_ECHO"
            code, out, err = self.invoke(*args, "--store", "shop")
            self.assertEqual(code, 2)
            self.assertEqual(len(self.calls("run")), 1)
            self.assertEqual(self.calls("call"), [])
            self.assertNotIn("DO_NOT_ECHO", out + err)

    def test_business_id_limit_and_mapping_are_shared(self):
        self.assertEqual(MAX_IDS, 1000)
        code, out, _ = self.invoke("help", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["business_options"], {key: sorted(value) for key, value in ALLOWED.items()})
        self.assertEqual(self.product("--input", "-", input=json.dumps([{"sku": str(i)} for i in range(MAX_IDS)]))[0], 0)
        self.events.clear()
        self.assertEqual(self.product("--input", "-", input=json.dumps([{"sku": str(i)} for i in range(MAX_IDS + 1)]))[0], 2)
        self.assertEqual(self.events, [])

    def test_table_shows_actual_store_partial_and_continuation(self):
        self.response.update(complete=False, meta={"cursor": "synthetic-next", "truncated": True})
        code, out, err = self.product("--sku", "123", terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("Store: shop", out)
        self.assertIn("Partial", out)
        self.assertIn("synthetic-next", out)
        self.assertIn("Partial", err)

    def test_mcp_description_envelope(self):
        schema = cli_args._request_schema({"content": [{"type": "text", "text": json.dumps({"request_schema": self.schema})}]})
        self.assertEqual(schema, self.schema)

    def test_runtime_value_error_never_echoes_platform_or_credentials(self):
        with patch.object(sys.modules["business"], "run", side_effect=ValueError("PLATFORM_RAW api-key=DO_NOT_ECHO")):
            code, out, err = self.product("--sku", "123")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertNotIn("PLATFORM_RAW", err)
        self.assertNotIn("DO_NOT_ECHO", err)
        self.assertEqual(len(self.calls("exit")), 1)

    def test_malformed_business_response_is_not_success(self):
        self.response = {"items": [], "complete": "yes", "errors": [], "meta": {}}
        code, out, _ = self.product("--sku", "123")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")

    def test_direct_entry_success_and_failure_synthetic(self):
        entry = str(Path(cli.__file__))
        for arguments, expected in [
            (["product", "get", "--store", "shop", "--sku", "123"], 0),
            (["product", "get", "--sku", "123"], 2),
            (["fbo", "export", "--store", "shop", "--live", "seller"], 0),
            (["fbo", "export", "--store", "shop", "--scheme", "fbs"], 2),
        ]:
            with self.subTest(arguments=arguments):
                with patch.object(sys, "argv", [entry, *arguments]), patch.object(sys, "stdout", io.StringIO()), patch.object(sys, "stderr", io.StringIO()), patch.dict("os.environ", {"OZON_CLI_STORE": "shop"}, clear=True):
                    with self.assertRaises(SystemExit) as exit_info:
                        runpy.run_path(entry, run_name="__main__")
                self.assertEqual(exit_info.exception.code, expected)


class CLIV2Test(unittest.TestCase):
    """All v2 services are injected; no live transport or write switch."""

    invoke = CLITest.invoke
    product = CLITest.product
    calls = CLITest.calls

    def setUp(self):
        CLITest.setUp(self)
        from unittest.mock import Mock
        self.trade = types.SimpleNamespace(
            READS={"price get", "stock warehouse"}, WRITES={"price set"},
            read=Mock(return_value={"items": [{"price": "10"}]}))
        self.execute = Mock(return_value={"status": "preview", "before": {"price": "10"},
                                          "confirmation": {"target": "product:7", "price": "20"}})
        self.status = Mock(return_value={"status": "pending", "intent_id": "local-1"})
        self.check = Mock(return_value={"complete": True, "items": [], "errors": [], "meta": {}})
        self.fetch = Mock(return_value={"complete": True, "items": [{"id": 1}], "errors": [], "meta": {}})
        self.require = Mock()
        self.v2_modules = patch.dict(sys.modules, {
            "trade": self.trade,
            "ads": types.SimpleNamespace(READS=set(), WRITES=set()),
            "listing": types.SimpleNamespace(READS=set(), WRITES=set()),
            "guard": types.SimpleNamespace(execute=self.execute, status=self.status),
            "paging": types.SimpleNamespace(fetch=self.fetch),
        })
        self.v2_modules.start()
        self.addCleanup(self.v2_modules.stop)
        for name, mock in (("check", self.check), ("require", self.require)):
            isolated = patch.object(contracts, name, mock)
            isolated.start()
            self.addCleanup(isolated.stop)

    def test_alias_mapping_does_not_make_default_store_explicit_for_writes(self):
        env = {"OZON_CLI_STORES": json.dumps({"shop": {"aliases": ["demo"]}}),
               "OZON_CLI_STORE": "shop", "OZON_DEFAULT_STORE": "demo"}
        code, _, _ = self.invoke("price", "set", "--product-id", "7", "--price", "10", env=env)
        self.assertEqual(code, 2)
        self.execute.assert_not_called()
        self.assertEqual(self.events, [])
        code, out, err = self.invoke("price", "set", "--store=demo", "--product-id", "7",
                                     "--price", "10", env=env)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["store"], "shop")
        self.assertEqual(self.calls("gateway"), [("gateway", "shop")])
        self.assertEqual(self.execute.call_args.kwargs["store"], "shop")
        self.assertFalse(self.execute.call_args.kwargs["apply"])

    def test_promo_leave_blocked_before_any_service_or_input(self):
        cases = [
            ("promo", "leave"),
            ("promo", "leave", "--store", "shop", "--product-id", "7", "--action-id", "8"),
            ("--apply", "promo", "leave", "--store=shop", "--json"),
            ("promo", "--json", "leave", "--body", "-", "--apply"),
            ("promo", "leave", "--api-key", "DO_NOT_ECHO"),
        ]
        # Unregistered, dedicated write, dedicated read, and legacy routing must
        # all obey the CLI block, including repeated in-process invocations.
        for registration in (None, "WRITES", "READS", "legacy"):
            with self.subTest(registration=registration):
                self.trade.READS.discard("promo leave")
                self.trade.WRITES.discard("promo leave")
                if registration in {"READS", "WRITES"}:
                    getattr(self.trade, registration).add("promo leave")
                legacy = {"promo leave": set()} if registration == "legacy" else {}
                with patch.dict(ALLOWED, legacy), patch.object(
                        cli_args, "_read", side_effect=AssertionError("must not read input")):
                    for args in cases:
                        code, out, err = self.invoke(*args, input="DO_NOT_ECHO", env={})
                        self.assertEqual(code, 2)
                        payload = json.loads(out)
                        self.assertEqual(payload["status"], "blocked")
                        self.assertEqual(payload["command"], "promo leave")
                        self.assertIn("No request was sent", err)
                        self.assertNotIn("DO_NOT_ECHO", out + err)
        self.assertEqual(self.events, [])
        self.execute.assert_not_called()
        self.trade.read.assert_not_called()
        self.fetch.assert_not_called()
        self.check.assert_not_called()

    def test_promo_join_update_keep_dedicated_write_routing(self):
        self.trade.WRITES.update({"promo join", "promo update"})
        for action in ("join", "update"):
            code, out, err = self.invoke(
                "promo", action, "--store", "shop", "--product-id", "7",
                "--action-id", "8", "--price", "100.00", "--currency", "RUB")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["status"], "preview")
            self.assertEqual(self.execute.call_args.args[1:3], (self.trade, "promo " + action))
            self.assertEqual(self.execute.call_args.args[3], {
                "product_id": "7", "action_id": "8", "price": "100.00", "currency": "RUB"})
            self.assertFalse(self.execute.call_args.kwargs["apply"])
        self.assertEqual(self.execute.call_count, 2)
        self.assertEqual(len(self.calls("gateway")), 2)
        self.assertEqual(len(self.calls("exit")), 2)

    def test_promo_leave_concurrent_calls_remain_local(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(
                lambda _: self.invoke("promo", "leave", "--apply", "--json", env={}),
                range(12)))
        for code, out, err in results:
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out)["status"], "blocked")
            self.assertIn("blocked", err)
        self.assertEqual(self.events, [])
        self.execute.assert_not_called()
        self.trade.read.assert_not_called()

    def test_promo_help_block_and_price_warnings(self):
        self.trade.WRITES.update({"promo join", "promo update", "promo leave"})
        for registered in (True, False):
            if not registered:
                self.trade.WRITES.remove("promo leave")
            code, out, err = self.invoke("promo", "leave", "--help", "--json", env={})
            self.assertEqual((code, err), (0, ""))
            data = json.loads(out)
            self.assertIn("promo leave", data["commands"])
            details = data["command_details"]
            self.assertEqual(details["promo leave"]["access"], "blocked")
            self.assertEqual(details["promo leave"]["status"], "blocked")
            self.assertNotIn("--apply", details["promo leave"]["usage"])
            for command in ("promo join", "promo update"):
                self.assertEqual(details[command]["access"], "write")
                self.assertIn("product card price limit", details[command]["warning"])
            code, text, err = self.invoke("--help", env={})
            self.assertEqual((code, err), (0, ""))
            self.assertIn("[blocked] promo leave", text)
            self.assertNotIn("[write] promo leave", text)
            self.assertIn("product card price limit", text)
        self.assertEqual(self.events, [])
        self.execute.assert_not_called()

    def test_check_without_store_and_incomplete_diagnostic(self):
        self.assertEqual(self.invoke("api", "check", env={})[0], 0)
        self.assertIsNone(self.check.call_args.args[1])
        self.check.return_value = {"complete": False, "items": [], "errors": ["missing contract"], "meta": {}}
        code, out, err = self.invoke("api", "check", "SyntheticOperation", env={})
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["errors"], ["missing contract"])
        self.assertIn("api check:", err)
        self.assertEqual(self.check.call_args.args[1], "SyntheticOperation")
        self.assertEqual(self.calls("gateway"), [("gateway", None), ("gateway", None)])
        self.assertFalse(self.calls("call"))

    def test_all_routes_once_and_default_remains_single_page(self):
        self.assertIs(sys.modules["contracts"], contracts)
        self.assertIn("ProductAPI_GetProductList", contracts.METHODS)
        self.assertFalse(approved("ProductAPI_ImportProductsPrices"))
        args = ("api", "call", "ProductAPI_GetProductList", "--store", "shop")
        code, out, _ = self.invoke(*args, "--all", "--max-pages", "3")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["items"], [{"id": 1}])
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.fetch.call_args.kwargs, {"max_pages": 3})
        self.assertEqual(self.require.call_count, 1)
        self.assertFalse(self.calls("call"))
        self.assertEqual(self.invoke(*args)[0], 0)
        self.assertEqual(len(self.calls("call")), 1)
        self.fetch.return_value["complete"] = False
        self.assertEqual(self.invoke(*args, "--all")[0], 1)

    def test_v2_output_uses_validated_context_without_mutating_service_result(self):
        for state in ("preview", "verified", "unknown", "pending", "rejected"):
            with self.subTest(state=state):
                receipt = {"status": state, "store": "wrong", "command": "wrong"}
                self.execute.return_value = receipt
                code, out, _ = self.invoke("price", "set", "--store", "shop")
                self.assertEqual(code, 0 if state in {"preview", "verified"} else 1)
                self.assertEqual(json.loads(out), {**receipt, "store": "shop", "command": "price set"})
                self.assertEqual(receipt["store"], "wrong")
                self.status.return_value = receipt
                _, out, _ = self.invoke("write", "status", "--store", "shop",
                                         "--intent-id", "local-1", env={})
                self.assertEqual(json.loads(out), {**receipt, "store": "shop", "command": "write status"})
        result = {"items": [], "store": "wrong", "command": "wrong"}
        self.trade.read.return_value = result
        code, out, _ = self.invoke("stock", "warehouse", "--offer", "X",
                                  env={"OZON_DEFAULT_STORE": "shop", "OZON_CLI_STORE": "shop"})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {**result, "store": "shop", "command": "stock warehouse"})
        self.assertEqual(result["store"], "wrong")

    def test_apply_announces_validated_context_before_reading_confirmation(self):
        out, err = io.StringIO(), io.StringIO()

        class Confirmation(io.StringIO):
            def readline(inner, *args):
                self.assertIn("store=shop command=price set", err.getvalue())
                return super().readline(*args)

        def execute(*args, **kwargs):
            self.assertEqual(kwargs["stdin"].readline(), "confirm\n")
            return {"status": "rejected"}

        self.execute.side_effect = execute
        code = cli.main(["price", "set", "--store", "shop", "--apply"],
                        stdin=Confirmation("confirm\n"), stdout=out, stderr=err,
                        environ={"OZON_CLI_STORE": "shop"})
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["store"], "shop")

    def test_diagnostic_and_single_page_envelopes_remain_unchanged(self):
        code, out, _ = self.invoke("api", "check", env={})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), self.check.return_value)
        code, out, _ = self.invoke("api", "call", "ProductAPI_GetProductList", "--store", "shop")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"result": {"items": [{"id": 1}], "cursor": "next", "has_next": True}})

    def test_all_invalid_controls_and_write_operation_never_fetch(self):
        for flags in [("--max-pages", "3"), ("--all", "--max-pages", "0"),
                      ("--all", "--all"), ("--apply",), ("--json", "--json")]:
            with self.subTest(flags=flags):
                self.events.clear()
                self.assertEqual(self.invoke("api", "call", "ProductAPI_GetProductList", "--store", "shop", *flags)[0], 2)
                self.assertFalse(self.events)
        self.assertEqual(self.invoke("api", "call", "DeleteProduct", "--store", "shop", "--all")[0], 2)
        self.fetch.assert_not_called()

    def test_write_explicit_store_confirmation_and_full_json(self):
        code, out, _ = self.invoke("price", "set", "--store", "shop", "--sku", "7", "--sku", "8", "--new-price", "20", terminal=True)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["confirmation"]["price"], "20")
        self.assertEqual(self.execute.call_args.args[3], {"sku": ["7", "8"], "new_price": "20"})
        self.assertFalse(self.execute.call_args.kwargs["apply"])
        self.assertEqual(self.invoke("price", "set", "--store", "shop", "--apply", input="confirm\n")[0], 0)
        self.assertTrue(self.execute.call_args.kwargs["apply"])
        self.assertEqual(self.execute.call_args.kwargs["stdin"].getvalue(), "confirm\n")
        count = self.execute.call_count
        self.assertEqual(self.invoke("price", "set", env={"OZON_DEFAULT_STORE": "shop", "OZON_CLI_STORE": "shop"})[0], 2)
        self.assertEqual(self.execute.call_count, count)

    def test_write_failure_statuses_and_exceptions_are_nonzero(self):
        for status in ("unknown", "pending", "rejected"):
            self.execute.return_value = {"status": status, "intent_id": "local-1"}
            code, out, _ = self.invoke("price", "set", "--store", "shop")
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["intent_id"], "local-1")
        self.execute.side_effect = RuntimeError("DO_NOT_ECHO")
        code, out, err = self.invoke("price", "set", "--store", "shop")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertNotIn("DO_NOT_ECHO", err)
        self.assertEqual(len(self.calls("enter")), len(self.calls("exit")))

    def test_status_is_local_and_requires_explicit_store(self):
        code, out, _ = self.invoke("write", "status", "--intent-id", "local-1", "--store", "shop", env={})
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "pending")
        self.status.assert_called_once_with("shop", "local-1")
        self.assertEqual(self.events, [])
        self.assertEqual(self.invoke("write", "status", "--intent-id", "local-1", env={"OZON_DEFAULT_STORE": "shop"})[0], 2)

    def test_resolved_status_query_completes_locally_and_preserves_receipt(self):
        for state in ("resolved_applied", "resolved_not_applied"):
            with self.subTest(state=state):
                receipt = {"status": state, "intent_id": "local-1",
                           "task_id": 17, "campaignId": 23,
                           "complete": False, "platform_verified": True}
                self.status.return_value = receipt
                code, out, err = self.invoke(
                    "write", "status", "--store", "shop", "--intent-id", "local-1", env={})
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out), {
                    **receipt, "store": "shop", "command": "write status",
                    "complete": True, "platform_verified": False})
                self.assertIs(receipt["complete"], False)
                self.assertIs(receipt["platform_verified"], True)
                self.status.assert_called_with("shop", "local-1")
        self.assertEqual(self.events, [])
        self.execute.assert_not_called()

    def test_resolved_states_are_not_submission_receipts(self):
        for state in ("resolved_applied", "resolved_not_applied", "unexpected"):
            with self.subTest(state=state):
                self.execute.return_value = {"status": state, "complete": True}
                code, out, err = self.invoke("price", "set", "--store", "shop", "--apply")
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err)
        self.status.return_value = {"status": "unexpected", "complete": True}
        code, out, err = self.invoke(
            "write", "status", "--store", "shop", "--intent-id", "local-1", env={})
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err)

    def test_direct_entry_resolved_status_is_local_success(self):
        entry = str(Path(cli.__file__))
        for state in ("resolved_applied", "resolved_not_applied"):
            with self.subTest(state=state):
                self.status.return_value = {"status": state, "intent_id": "local-1", "task_id": 17}
                out, err = io.StringIO(), io.StringIO()
                with (patch.object(sys, "argv", [entry, "write", "status", "--store", "shop",
                                                "--intent-id", "local-1"]),
                      patch.object(sys, "stdin", io.StringIO()),
                      patch.object(sys, "stdout", out), patch.object(sys, "stderr", err),
                      patch.dict("os.environ", {}, clear=True)):
                    with self.assertRaises(SystemExit) as exit_info:
                        runpy.run_path(entry, run_name="__main__")
                self.assertEqual(exit_info.exception.code, 0)
                self.assertEqual(err.getvalue(), "")
                data = json.loads(out.getvalue())
                self.assertEqual(data["status"], state)
                self.assertEqual(data["task_id"], 17)
                self.assertIs(data["complete"], True)
                self.assertIs(data["platform_verified"], False)
        self.assertEqual(self.events, [])
        self.execute.assert_not_called()

    def test_new_control_injection_duplicates_flags_and_projection_rejected(self):
        for flags in [("--store", "shop"), ("--apply", "--apply"), ("--json=true",),
                      ("--fields", "status"), ("--format", "table"), ("--body", "-"),
                      ("--stdin", "x"), ("--api-key", "DO_NOT_ECHO"),
                      ("--new_price", "20"), ("--price",), ("--intent-id", "x")]:
            with self.subTest(flags=flags):
                code, out, err = self.invoke("price", "set", "--store", "shop", *flags)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertNotIn("DO_NOT_ECHO", err)
        self.execute.assert_not_called()
        self.assertFalse(self.events)

    def test_read_only_compatibility_options_never_reach_write_guard(self):
        for flags in (("--live", "seller"), ("--live", "performance"), ("--offer-id", "demo")):
            code, out, _ = self.invoke("price", "set", "--store", "shop", *flags)
            self.assertEqual((code, out), (2, ""))
        self.execute.assert_not_called()
        self.assertEqual(self.events, [])

    def test_new_read_and_v1_overlap_cannot_bypass_v1(self):
        self.assertEqual(self.invoke("stock", "warehouse", "--store", "shop", "--offer", "X")[0], 0)
        self.assertEqual(self.trade.read.call_args.args[1:], ("stock warehouse", {"offer": "X"}))
        self.trade.read.reset_mock()
        self.assertEqual(self.invoke("price", "get", "--store", "shop", "--sku", "7")[0], 0)
        self.trade.read.assert_not_called()
        self.assertEqual(self.calls("run"), [("run", "price get", {"ids": [{"sku": "7"}]})])
        self.events.clear()
        self.trade.WRITES.add("product get")
        self.assertEqual(self.product("--apply")[0], 2)
        self.execute.assert_not_called()
        self.assertEqual(self.product("--sku", "7")[0], 0)
        self.assertEqual(len(self.calls("run")), 1)

    def test_v1_switches_before_command_words_do_not_change_routing(self):
        for args, command, opts in [
            (("order", "--all", "list", "--limit", "2"), "order list", {"all": True, "limit": 2}),
            (("--all", "order", "list", "--scheme", "fbs"), "order list", {"all": True, "scheme": "fbs"}),
            (("product", "--full", "get", "--sku", "7"), "product get", {"full": True, "ids": [{"sku": "7"}]}),
        ]:
            with self.subTest(args=args):
                self.events.clear()
                code, _, err = self.invoke(*args, "--store", "shop")
                self.assertEqual(code, 0, err)
                self.assertEqual(self.calls("run"), [("run", command, opts)])
        self.trade.read.assert_not_called()
        self.execute.assert_not_called()
        self.fetch.assert_not_called()

    def test_check_invalid_options_and_safe_failure(self):
        for args in [("--all",), ("--all", "SyntheticOperation"),
                     ("--apply",), ("--body", "-"),
                     ("SyntheticOperation", "ExtraOperation")]:
            with self.subTest(args=args):
                code, out, err = self.invoke("api", "check", *args, env={})
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertTrue(err)
                self.assertEqual(self.events, [])
        self.check.assert_not_called()
        self.check.side_effect = ValueError("DO_NOT_ECHO")
        code, out, err = self.invoke("api", "check", "SyntheticOperation", env={})
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertNotIn("DO_NOT_ECHO", err)
        self.assertEqual(len(self.calls("exit")), 1)
        self.assertFalse(self.calls("call"))

    def test_contract_failure_and_path_parameters(self):
        self.require.side_effect = ValueError("DO_NOT_ECHO")
        code, out, err = self.invoke("api", "call", "ProductAPI_GetProductList", "--store", "shop")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertNotIn("DO_NOT_ECHO", err)
        self.assertFalse(self.calls("call"))
        self.require.side_effect = None
        self.parameters = [{"name": "campaignId", "in": "path", "required": True, "schema": {"type": "integer"}}]
        self.assertEqual(self.invoke("api", "call", "ProductAPI_GetProductList", "--store", "shop", "--campaignId", "7")[0], 0)
        self.assertEqual(self.calls("call")[0][2], {"campaignId": 7})


class CLICommandIndexTest(unittest.TestCase):
    """Independent discovery/routing counterexamples; all services stay injected."""

    setUp = CLITest.setUp
    invoke = CLITest.invoke
    calls = CLITest.calls

    def test_original_77_help_entries_keep_order_and_details(self):
        import importlib
        import diagnostics
        raw_modules = [importlib.import_module(name) for name in
                       ("supply", "records", "history", "opstasks", "seller")]
        # Fixed names/order, not a second walk of the new index.
        expected = [
            "product get", "price get", "stock get", "order list", "fbo list", "ads stats",
            "api search QUERY", "api describe OP", "api check [OP]",
            "api check [OP] --against FILE", "api call OP",
            "write status --intent-id ID --store STORE",
            "write inspect --intent-id ID --store STORE",
            "write resolve --intent-id ID --store STORE", "doctor",
            "price set", "promo candidates", "promo join", "promo leave", "promo list",
            "promo members", "promo update", "stock set", "stock warehouse", "warehouse list",
            "ads activate", "ads add", "ads bid", "ads budget", "ads create", "ads deactivate",
            "ads list", "ads objects", "ads products", "ads remove",
            "image list", "image main", "image reorder", "image replace", "listing archive",
            "listing create", "listing restore", "listing status", "listing update",
            "supply export", "return list", "return reconcile", "finance accruals",
            "finance transactions", "ops history", "ops daily", "ops weekly", "ops review",
            "data sku", "data stock", "data price", "data coverage", "data health",
            "data observations", "ops tasks", "ops health", "market search", "market detail",
            "market offers", "market reviews", "market qa", "market analysis",
            "market keywords", "market wts", "analytics funnel", "analytics search",
            "analytics keywords", "price show", "stock show", "product show",
            "order export", "fbo export",
        ]
        details = {name: {"access": "read", "options": sorted(flags)}
                   for name, flags in ALLOWED.items()}
        details.update({
            "api search QUERY": {"access": "diagnostic"},
            "api describe OP": {"access": "diagnostic"},
            "api check [OP]": {"access": "diagnostic"},
            "api check [OP] --against FILE": {"access": "local-read"},
            "api call OP": {"access": "read", "usage": "--store STORE [--body FILE|- OR --field VALUE] [--all --max-pages N]"},
            "write status --intent-id ID --store STORE": {"access": "local-read"},
            "write inspect --intent-id ID --store STORE": {"access": "local-read"},
            "write resolve --intent-id ID --store STORE": {
                "access": "local-write", "usage": "human TTY confirmation required; never submits platform writes"},
            "doctor": {"access": "diagnostic", "usage": diagnostics.COMMANDS["doctor"]},
        })
        for module in (trade, ads, listing):
            for name in module.READS | module.WRITES:
                writing = name in module.WRITES
                details[name] = {"access": "write" if writing else "read",
                                 "usage": ("--store STORE " + cli_dispatch.COMMAND_USAGE[name]).strip()
                                          + (" [--apply]" if writing else "")}
        details["promo leave"] = {
            "access": "blocked", "status": "blocked", "usage": "blocked (not executable)",
            "reason": cli_dispatch.PROMO_LEAVE_BLOCKED}
        for name in ("promo join", "promo update"):
            details[name]["warning"] = cli_dispatch.PROMO_PRICE_WARNING
        for module in raw_modules:
            for name, usage in module.COMMANDS.items():
                details[name] = {"access": "read", "usage": usage}
        for alias, target in cli_dispatch.READ_ALIASES.items():
            details[alias] = {"access": "read", "alias_for": target,
                              "options": sorted(ALLOWED[target])}
        with patch.dict(sys.modules, {"trade": trade, "ads": ads, "listing": listing}):
            code, text, err = self.invoke("help", "--json", env={})
        self.assertEqual((code, err), (0, ""))
        data = json.loads(text)
        self.assertEqual(len(expected), 77)
        expected.extend(["listing validate", "promo audit"])
        details.update({"listing validate": {"access": "local-read", "usage": "--draft FILE|- [--catalog FILE]"},
                        "promo audit": {"access": "read", "usage": "--store STORE --action-id ID"}})
        self.assertEqual(data["commands"], expected)
        self.assertEqual(data["command_details"], details)
        self.assertEqual(self.events, [])

    def test_duplicate_registration_fails_help_and_routing_without_service(self):
        for first, second in (
            (types.SimpleNamespace(READS={"demo read"}, WRITES=set()),
             types.SimpleNamespace(READS={"demo read"}, WRITES=set())),
            (types.SimpleNamespace(READS={"demo read"}, WRITES={"demo read"}), None),
        ):
            modules = [first] if second is None else [first, second]
            for args in (("help", "--json"), ("demo", "read", "--store", "shop")):
                with self.subTest(args=args, modules=len(modules)), patch.object(
                        cli_dispatch, "_dedicated_modules", side_effect=lambda: iter(modules)):
                    code, text, err = self.invoke(*args)
                self.assertEqual((code, text), (1, ""))
                self.assertTrue(err)
        run = Mock(return_value=0)
        for command in ("product get", "price show", "doctor", "api other", "write other", "demo read"):
            raw = types.SimpleNamespace(COMMANDS={command: "opaque usage"}, run=run)
            dedicated = types.SimpleNamespace(READS={"demo read"}, WRITES=set())
            for args in (("help", "--json"), tuple(command.split())):
                with self.subTest(command=command, args=args), patch.object(
                        cli_dispatch, "_raw_modules", side_effect=lambda: iter([raw, raw])), patch.object(
                        cli_dispatch, "_dedicated_modules", side_effect=lambda: iter([dedicated])):
                    # doctor deliberately dispatches before optional discovery;
                    # its collision is still rejected by the complete catalog.
                    if command == "doctor" and args != ("help", "--json"):
                        continue
                    code, text, _ = self.invoke(*args)
                self.assertEqual((code, text), (1, ""))
        run.assert_not_called()
        self.assertEqual(self.events, [])

    def test_raw_dedicated_collision_is_not_first_registration_wins(self):
        run, read = Mock(return_value=0), Mock()
        raw = types.SimpleNamespace(COMMANDS={"demo read": "--json"}, run=run)
        dedicated = types.SimpleNamespace(READS={"demo read"}, WRITES=set(), read=read)
        with patch.object(cli_dispatch, "_raw_modules", side_effect=lambda: iter([raw])), \
                patch.object(cli_dispatch, "_dedicated_modules", side_effect=lambda: iter([dedicated])):
            for args in (("help", "--json"), ("demo", "read"), ("demo", "read", "--help")):
                self.assertEqual(self.invoke(*args)[0], 1)
        run.assert_not_called()
        read.assert_not_called()
        self.assertEqual(self.events, [])

    def test_index_keeps_usage_opaque_and_scans_each_inventory_once(self):
        run = Mock(return_value=4)
        raw = types.SimpleNamespace(COMMANDS={"demo read": "not a flag grammar"}, run=run)
        with patch.object(cli_dispatch, "_raw_modules", return_value=iter([raw])) as raw_inventory, \
                patch.object(cli_dispatch, "_dedicated_modules", return_value=iter([])) as dedicated_inventory:
            code, out, err = self.invoke("demo", "read", "--help", "--json", env={})
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"command": "demo read", "access": "read",
                                           "usage": "not a flag grammar"})
        raw_inventory.assert_called_once_with()
        dedicated_inventory.assert_called_once_with()
        run.assert_not_called()
        with patch.object(cli_dispatch, "_raw_modules", return_value=iter([raw])), \
                patch.object(cli_dispatch, "_dedicated_modules", return_value=iter([])):
            self.assertEqual(self.invoke("demo", "read", "--nonsense", "value")[0], 4)
        self.assertEqual(run.call_args.args[:2], ("demo read", ["--nonsense", "value"]))
        self.assertEqual(self.events, [])

    def test_legacy_and_api_routes_do_not_load_dedicated_inventory(self):
        with patch.object(cli_dispatch, "_dedicated_modules", side_effect=AssertionError("not lazy")):
            for args in (("price", "show", "--sku", "7", "--store", "shop"),
                         ("api", "search", "synthetic query")):
                code, _, err = self.invoke(*args)
                self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.calls("run"), [("run", "price get", {"ids": [{"sku": "7"}]})])

    def test_access_metadata_cannot_grant_write_or_store_permissions(self):
        read = Mock(return_value={"items": []})
        execute = Mock(return_value={"status": "preview"})
        module = types.SimpleNamespace(READS={"demo read"}, WRITES={"demo write"}, read=read)
        with patch.object(cli_dispatch, "_dedicated_modules", side_effect=lambda: iter([module])), patch.dict(
                sys.modules, {"guard": types.SimpleNamespace(execute=execute)}):
            code, text, err = self.invoke("help", "--json", env={})
            self.assertEqual((code, err), (0, ""))
            details = json.loads(text)["command_details"]
            self.assertEqual(details["demo read"]["access"], "read")
            self.assertEqual(details["demo write"]["access"], "write")
            for command, flags, env in (
                ("demo read", [], {"OZON_DEFAULT_STORE": "shop"}),
                ("demo write", [], {"OZON_DEFAULT_STORE": "shop", "OZON_CLI_STORE": "shop"}),
                ("demo write", ["--store", "shop"], {"OZON_CLI_STORE": "other"}),
                ("demo write", ["--store", "shop", "--offer-id", "7"], {"OZON_CLI_STORE": "shop"}),
                ("demo read", ["--store", "shop", "--apply"], {"OZON_CLI_STORE": "shop"}),
            ):
                with self.subTest(command=command, flags=flags, env=env):
                    self.assertEqual(self.invoke(*command.split(), *flags, env=env)[0], 2)
            read.assert_not_called()
            execute.assert_not_called()
            self.assertEqual(self.events, [])
            code, _, err = self.invoke("demo", "read", env={
                "OZON_DEFAULT_STORE": "shop", "OZON_CLI_STORE": "shop"})
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(read.call_args.args[1:], ("demo read", {}))
            code, _, err = self.invoke("demo", "write", "--store", "shop", "--value", "7")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(execute.call_args.args[1:4], (module, "demo write", {"value": "7"}))
            self.assertFalse(execute.call_args.kwargs["apply"])

    def test_optional_module_absence_and_nested_import_failure_are_distinct(self):
        import importlib
        original = importlib.import_module
        for missing in ("trade", "history"):
            def load(name):
                if name == missing:
                    raise ModuleNotFoundError(name=missing)
                return original(name)
            with patch.object(importlib, "import_module", side_effect=load):
                code, text, err = self.invoke("help", "--json", env={})
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(text)["command_details"]["promo leave"]["access"], "blocked")
        with patch.object(importlib, "import_module", side_effect=ModuleNotFoundError(name="nested")):
            self.assertEqual(self.invoke("help", "--json", env={})[0], 1)
        self.assertEqual(self.events, [])


class CLI21WiringTest(unittest.TestCase):
    """Offline interface checks: all new services are injected."""

    setUp = CLIV2Test.setUp
    invoke = CLITest.invoke
    calls = CLITest.calls

    def test_machine_delegates_before_help_normalization_and_services(self):
        runner = Mock(return_value=3)
        out, err, source, env = io.StringIO(), io.StringIO(), io.StringIO(), {}
        with patch.dict(sys.modules, {"machine": types.SimpleNamespace(run=runner)}):
            code = cli.main(["--machine", "help", "--json"], stdin=source,
                            stdout=out, stderr=err, environ=env)
        self.assertEqual(code, 3)
        runner.assert_called_once_with(cli.main, ["help", "--json"], source, out, err, env)
        self.assertEqual(self.events, [])

    def test_machine_recursion_uses_clean_argv_and_preserves_old_route(self):
        def run(main, argv, stdin, stdout, stderr, environ):
            return main(argv, stdin=stdin, stdout=stdout, stderr=stderr, environ=environ)
        runner = Mock(side_effect=run)
        with patch.dict(sys.modules, {"machine": types.SimpleNamespace(run=runner)}):
            code, _, err = self.invoke("api", "check", "--machine", env={})
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(runner.call_count, 1)
        self.check.assert_called_once()

    def test_machine_values_are_data_but_invalid_switches_delegate(self):
        runner = Mock(return_value=2)
        with patch.dict(sys.modules, {"machine": types.SimpleNamespace(run=runner)}):
            code, _, _ = self.invoke("api", "call", "ProductAPI_GetProductList",
                                     "--store", "shop", "--label", "--machine")
            self.assertEqual(code, 0)
            self.assertEqual(self.calls("call")[0][2], {"label": "--machine"})
            runner.assert_not_called()
            for args in [("--machine", "--machine", "help"),
                         ("price", "set", "--store", "shop", "--machine=true")]:
                self.assertEqual(self.invoke(*args)[0], 2)
                self.assertEqual(runner.call_args.args[:2], (cli.main, ["--machine"]))
        self.assertEqual(runner.call_count, 2)
        self.execute.assert_not_called()

    def test_invalid_machine_controls_emit_only_structured_usage_errors(self):
        for args in [("--machine", "--machine", "help"), ("--machine=true",),
                     ("--machine=",), ("--machine", "--machine=false")]:
            with self.subTest(args=args):
                code, out, err = self.invoke(*args, env={})
                data = json.loads(out)
                self.assertEqual((code, err), (2, ""))
                self.assertEqual(data["version"], 1)
                self.assertFalse(data["ok"])
                self.assertFalse(data["complete"])
                self.assertEqual(data["exit_code"], 2)
                self.assertEqual(data["errors"][0]["code"], "usage_error")
        self.assertEqual(self.events, [])
        self.execute.assert_not_called()

    def test_preview_only_is_passed_only_in_active_machine_preview(self):
        from contextvars import ContextVar
        active = ContextVar("synthetic_machine_active", default=False)
        with patch.dict(sys.modules, {"machine": types.SimpleNamespace(ACTIVE=active)}):
            for enabled, apply in [(False, False), (True, False), (True, True), (False, True)]:
                with self.subTest(active=enabled, apply=apply):
                    token = active.set(enabled)
                    try:
                        flags = ["--apply"] if apply else []
                        code, _, _ = self.invoke("price", "set", "--store", "shop", *flags)
                    finally:
                        active.reset(token)
                    self.assertEqual(code, 0)
                    kwargs = self.execute.call_args.kwargs
                    self.assertEqual(kwargs["apply"], apply)
                    if enabled and not apply:
                        self.assertIs(kwargs["preview_only"], True)
                    else:
                        self.assertNotIn("preview_only", kwargs)
        self.assertFalse(active.get())

    def test_machine_preview_routes_once_and_active_context_is_reset(self):
        import machine
        self.assertFalse(machine.ACTIVE.get())

        def preview(*args, **kwargs):
            self.assertTrue(machine.ACTIVE.get())
            self.assertIs(kwargs["preview_only"], True)
            return {"status": "preview", "executed": False}

        self.execute.side_effect = preview
        code, out, err = self.invoke("--machine", "price", "set", "--store", "shop")
        self.assertEqual((code, err), (1, ""))
        result = json.loads(out)
        self.assertFalse(result["ok"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["data"]["status"], "preview")
        self.execute.assert_called_once()
        self.assertFalse(machine.ACTIVE.get())
        self.execute.side_effect = RuntimeError("DO_NOT_ECHO")
        code, out, err = self.invoke("--machine", "price", "set", "--store", "shop")
        self.assertEqual((code, err), (1, ""))
        self.assertNotIn("DO_NOT_ECHO", out)
        self.assertFalse(machine.ACTIVE.get())

    def test_against_is_offline_optional_operation_and_full_json(self):
        compare = Mock(return_value=self.check.return_value)
        with patch.object(contracts, "compare_file", compare, create=True):
            for words, target in [((), None), (("SyntheticOperation",), "SyntheticOperation")]:
                code, out, err = self.invoke("api", "check", *words, "--against", "synthetic.json", env={})
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out), compare.return_value)
                compare.assert_called_with("synthetic.json", op=target)
            compare.return_value = {"complete": False, "items": [], "errors": ["drift"], "meta": {}}
            self.assertEqual(self.invoke("api", "check", "--against=synthetic.json", env={})[0], 1)
        self.check.assert_not_called()
        self.assertEqual(self.events, [])

    def test_against_invalid_controls_fail_before_services(self):
        compare = Mock()
        with patch.object(contracts, "compare_file", compare, create=True):
            for flags in [("--against",), ("--against", ""), ("--against", "--json"),
                          ("--against", "a", "--against", "b"),
                          ("--against", "a", "--apply"),
                          ("--against", "a", "--fields", "items")]:
                self.assertEqual(self.invoke("api", "check", *flags, env={})[0], 2)
        compare.assert_not_called()
        self.assertEqual(self.events, [])

    def test_inspect_and_resolve_local_completion_and_tty(self):
        inspect = Mock()
        resolve = Mock()
        service = types.SimpleNamespace(inspect_intent=inspect, resolve_intent=resolve)
        with patch.dict(sys.modules, {"guard": service}):
            for complete in (True, False, "true", None):
                inspect.return_value = {"complete": complete, "evidence": ["synthetic"]}
                code, out, _ = self.invoke("write", "inspect", "--store", "shop",
                                          "--intent-id", "local-1", env={})
                self.assertEqual(code, 0 if complete is True else 1)
                self.assertEqual(json.loads(out)["evidence"], ["synthetic"])
            inspect.assert_called_with("shop", "local-1")
            self.assertEqual(self.invoke("write", "resolve", "--store", "shop",
                                         "--intent-id", "local-1", input="yes\n", env={})[0], 2)
            resolve.assert_not_called()
            source = Terminal("confirm\n")
            resolve.return_value = {"complete": True}
            code = cli.main(["write", "resolve", "--store", "shop", "--intent-id", "local-1"],
                            stdin=source, stdout=io.StringIO(), stderr=io.StringIO(), environ={})
            self.assertEqual(code, 0)
            resolve.assert_called_once_with("shop", "local-1", source)
            resolve.return_value = {"complete": False}
            code = cli.main(["write", "resolve", "--store", "shop", "--intent-id", "local-1"],
                            stdin=source, stdout=io.StringIO(), stderr=io.StringIO(), environ={})
            self.assertEqual(code, 1)
        self.assertEqual(self.events, [])

    def test_against_cannot_be_used_as_write_or_read_control(self):
        for args in [("price", "set", "--store", "shop"),
                     ("stock", "warehouse", "--store", "shop"),
                     ("api", "call", "ProductAPI_GetProductList", "--store", "shop")]:
            self.assertEqual(self.invoke(*args, "--against", "synthetic.json")[0], 2)
        self.execute.assert_not_called()
        self.trade.read.assert_not_called()
        self.assertEqual(self.events, [])

    def test_local_intent_missing_duplicate_and_injected_options_fail_closed(self):
        inspect, resolve = Mock(), Mock()
        with patch.dict(sys.modules, {"guard": types.SimpleNamespace(
                inspect_intent=inspect, resolve_intent=resolve)}):
            for action in ("inspect", "resolve"):
                for flags in [("--intent-id", "x"), ("--store", "shop"),
                              ("--store", "shop", "--intent-id", ""),
                              ("--store", "shop", "--intent-id", "x", "--apply"),
                              ("--store", "shop", "--intent-id", "x", "--intent-id", "y"),
                              ("--store", "shop", "--intent-id", "x", "--body", "-")]:
                    self.assertEqual(self.invoke("write", action, *flags,
                        env={"OZON_DEFAULT_STORE": "shop"})[0], 2)
        inspect.assert_not_called()
        resolve.assert_not_called()
        self.assertEqual(self.events, [])

    def test_new_service_errors_are_redacted_and_never_open_gateway(self):
        compare = Mock(side_effect=ValueError("DO_NOT_ECHO"))
        inspect = Mock(side_effect=RuntimeError("DO_NOT_ECHO"))
        with patch.object(contracts, "compare_file", compare, create=True), patch.dict(
                sys.modules, {"guard": types.SimpleNamespace(inspect_intent=inspect)}):
            for args, expected in [(("api", "check", "--against", "synthetic.json"), 2),
                                   (("write", "inspect", "--store", "shop", "--intent-id", "x"), 1)]:
                code, out, err = self.invoke(*args, env={})
                self.assertEqual(code, expected)
                self.assertEqual(out, "")
                self.assertNotIn("DO_NOT_ECHO", err)
        self.assertEqual(self.events, [])

    def test_help_exposes_new_interfaces_and_observations_pagination(self):
        code, out, err = self.invoke("help", "--json", env={})
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        for flag in ("--machine", "--against", "--intent-id"):
            self.assertIn(flag, data["options"])
        self.assertIn("api check [OP] --against FILE", data["commands"])
        self.assertIn("write inspect --intent-id ID --store STORE", data["commands"])
        self.assertIn("human TTY", data["safety"])
        for fragment in ("version 1", "ok=true", "complete=true", "exit_code=0",
                         "next cursor is incomplete", "no confirmation token"):
            self.assertIn(fragment, data["machine"])
        self.assertNotIn("machine.run", out)
        self.assertIn("candidate contract snapshot", data["options"]["--against"])
        for token in ("--limit 1..500", "--cursor TOKEN", "--candidate", "--as-of"):
            self.assertIn(token, data["observations"])
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
