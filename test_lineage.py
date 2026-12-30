"""Exercise the real doctor entry point with synthetic, isolated v1 snapshots."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import check_lineage
import cli
import contracts
import diagnostics
import gateway
import lineage

PRODUCT = "ProductAPI_GetProductAttributesV4"
SUPPLY = "SupplyOrderGet"


class LineageTests(unittest.TestCase):
    def setUp(self):
        self.methods = contracts._baseline()
        self.index = lineage.load()

    def test_inventory_and_reader_registration(self):
        self.assertEqual(set(self.index), contracts.METHODS.keys())
        self.assertEqual(len(self.index), 44)
        self.assertEqual(sum(bool(r["workflows"]) for r in self.index.values()), 28)
        self.assertEqual(self.index["GetCampaignDailyStats"]["workflow_api_id"], "50")
        self.assertEqual(self.index["GetCampaignDailyStats"]["workflows"], ["WF11"])
        self.assertEqual(check_lineage.script_gaps(Path(__file__).resolve().parent, self.index), [])
        for op in ("AddProducts", "UpdateProducts", "DeleteProducts", "GetCampaignDailyStats"):
            self.assertTrue(self.index[op]["unverified_fields"])

    def test_contracts_only_skips_unrelated_paths(self):
        with patch.dict(os.environ, {"OZON_DATA_BIN": "relative", "OZON_OPS_DB": "relative"}):
            out = io.StringIO()
            code = cli.main(["--machine", "doctor", "--contracts", "--against",
                             str(Path(__file__).with_name("contracts.json"))],
                            stdout=out, stderr=io.StringIO(), environ={})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["data"]["mcp"]["checked"], 44)

    def test_new_reader_and_invalid_paths_are_detected(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / "new.py").write_text("OP = 'SupplyOrderGet'\n")
            (Path(home) / "test_fake.py").write_text("OP = 'SupplyOrderGet'\n")
            gaps = check_lineage.script_gaps(Path(home), self.index)
            self.assertEqual([g for g in gaps if "missing reader" in g], [SUPPLY + " missing reader new.py"])
        self.index[PRODUCT]["consumers"][0]["required_fields"].append("result[].made_up")
        with self.assertRaises(ValueError):
            lineage.validate(self.index, self.methods)

    def test_all_operation_removals_reach_registered_consumers(self):
        report = {"items": [{"operation_id": op, "status": "incompatible",
                             "changes": [{"kind": "operation_removed", "scope": "operation",
                                          "field": "", "breaking": True}]} for op in self.index],
                  "errors": []}
        impact = lineage.impact(report, self.index)
        self.assertEqual(impact["blocked_operations"], sorted(contracts.METHODS))
        for change in impact["changes"]:
            row = self.index[change["operation_id"]]
            self.assertEqual([c["script"] for c in change["consumers"]],
                             [r["script"] for r in row["consumers"]])
            self.assertEqual(change["workflows"], row["workflows"])


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.methods = contracts._baseline()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "DO_NOT_PRINT.json"
        self.enterContext(patch.object(diagnostics, "_paths", return_value=(False, {})))
        self.gateway = self.enterContext(patch.object(diagnostics, "Gateway"))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["doctor", "--contracts", *args], stdin=io.StringIO(),
                        stdout=out, stderr=err, environ={})
        self.assertNotIn("DO_NOT_PRINT", out.getvalue() + err.getvalue())
        return code, out.getvalue()

    def offline(self, *args, expected=1):
        self.path.write_text(json.dumps({"version": 1, "methods": self.methods}))
        code, output = self.run_cli("--against", str(self.path), *args)
        self.gateway.assert_not_called()
        self.assertEqual(code, expected, output[:300])
        if "--text" in args:
            return output
        data = json.loads(output)
        if "--machine" in args:
            self.assertEqual(data["complete"], expected == 0)
            self.assertEqual(data["exit_code"], expected)
            data = data["data"]
        return data["mcp"]

    def test_nested_field_impacts_do_not_spread_to_siblings(self):
        fields = self.methods[PRODUCT]["response_schemas"]["200"]["properties"]["result"]["items"]["properties"]
        del fields["attributes"]["items"]["properties"]["id"]
        fields["id"]["type"] = "string"
        fields["offer_id"]["type"] = "integer"
        fields["id"]["description"] = "DO_NOT_PRINT"
        report = self.offline("--machine")
        self.assertEqual(report["blocked_operations"], [PRODUCT])
        self.assertEqual(report["affected_workflows"], ["WF02"])
        self.assertEqual(report["affected_scripts"], ["business.py", "listing.py"])
        changes = {c["field"]: c for c in report["changes"]}
        self.assertEqual(changes["result[].id"]["before"], "integer")
        self.assertEqual(changes["result[].id"]["after"], "string")
        item = changes["result[].attributes[].id"]
        self.assertEqual(item["workflow_api_id"], "08")
        self.assertEqual(item["kind"], "removed_fields")
        self.assertEqual([r["script"] for r in item["consumers"]], ["listing.py"])
        self.assertEqual({c["dependency"] for c in changes["result[].offer_id"]["consumers"]},
                         {"required", "optional"})
        text = self.offline("--text")
        for word in ("[BREAKING]", PRODUCT, "listing.py (required)", "integer -> string", "WF02"):
            self.assertIn(word, text)

    def test_request_and_operation_changes(self):
        request = self.methods[SUPPLY]["request_schema"]
        request["properties"]["extra"] = {"type": "string"}
        request["required"].append("extra")
        request["properties"]["order_ids"]["items"]["type"] = "integer"
        del self.methods["AddProducts"]
        report = self.offline("--json")
        self.assertEqual(report["blocked_operations"], ["AddProducts", SUPPLY])
        self.assertEqual(report["affected_workflows"], ["WF13"])
        self.assertIn("supply export", report["affected_commands"])
        for item in report["changes"]:
            if item["operation_id"] == SUPPLY:
                self.assertEqual({r["script"] for r in item["consumers"]}, {"business.py", "supply.py", "gateway.py"})
        self.assertEqual({c["kind"] for c in report["changes"]},
                         {"new_required_params", "operation_removed", "type_changed"})

    def test_special_gateway_validation_without_false_business_hit(self):
        method = self.methods["GetCampaignDailyStats"]
        method["parameters"] = [p for p in method["parameters"] if p["name"] != "campaignIds"]
        report = self.offline()
        self.assertEqual(report["affected_scripts"], ["gateway.py"])
        self.assertEqual(report["affected_commands"], ["api call"])
        self.assertEqual(report["affected_workflows"], ["WF11"])
        self.assertEqual(report["changes"][0]["field"], "campaignIds")

    def test_unread_field_blocks_contract_but_not_a_named_reader(self):
        fields = self.methods[SUPPLY]["response_schemas"]["200"]["properties"]["orders"]["items"]["properties"]
        del fields["data_filling_deadline_utc"]
        report = self.offline()
        self.assertEqual(report["blocked_operations"], [SUPPLY])
        self.assertEqual(report["affected_scripts"], [])

    def test_optional_only_and_baseline(self):
        report = self.offline(expected=0)
        self.assertEqual((report["checked"], report["changes"]), (44, []))
        self.assertIn("GetCampaignDailyStats", report["unverified_operations"])
        self.methods[SUPPLY]["response_schemas"]["200"]["properties"]["extra"] = {"type": "string"}
        report = self.offline("--machine", expected=0)
        self.assertEqual(report["changes"][0]["kind"], "optional_added")
        self.assertEqual(report["affected_workflows"], [])

    def test_missing_snapshot_or_bad_lineage_cannot_pass(self):
        code, output = self.run_cli("--against", str(self.path))
        self.assertEqual(code, 1)
        self.assertEqual(len(json.loads(output)["mcp"]["blocked_operations"]), 44)
        with patch.object(lineage, "load", side_effect=ValueError("DO_NOT_PRINT")):
            self.assertEqual(self.offline()["failure"], "lineage_invalid")

    def test_new_required_in_added_allof(self):
        schema = self.methods["SupplyOrderBundle"]["request_schema"]
        schema["allOf"] = [{"required": ["query"]}]
        report = self.offline()
        self.assertIn(("new_required_params", "query"),
                      [(c["kind"], c["field"]) for c in report["changes"]])
        self.assertIn("supply export", report["affected_commands"])

    def test_new_conjunct_on_existing_nested_filter(self):
        schema = self.methods["SupplyOrderList"]["request_schema"]
        schema["allOf"] = [{"properties": {"filter": {"required": ["warehouse_id"]}}}]
        report = self.offline()
        differences = {(c["kind"], c["field"]) for c in report["changes"]}
        self.assertIn(("new_required_params", "filter.warehouse_id"), differences)
        self.assertNotIn(("optional_added", "filter"), differences)

    def test_exact_supply_requirements(self):
        self.assertEqual(contracts._EXACT_REQUIRED, set(gateway._SUPPLY))
        self.methods[SUPPLY]["request_schema"]["required"] = []
        report = self.offline()
        self.assertEqual(report["blocked_operations"], [SUPPLY])
        self.assertEqual(report["affected_commands"], ["supply export"])

    def test_malformed_optional_addition_is_not_compatible(self):
        self.methods[SUPPLY]["request_schema"]["properties"]["extra"] = 123
        gw = self.gateway.return_value.__enter__.return_value
        gw.describe.side_effect = self.methods.__getitem__
        code, output = self.run_cli("--json")
        self.assertEqual(code, 1)
        report = json.loads(output)["mcp"]
        self.assertEqual(report["unavailable_operations"], [SUPPLY])
        self.assertEqual(report["changes"], [])

    def test_description_failure_is_not_removal(self):
        def describe(op):
            if op == SUPPLY:
                raise OSError("DO_NOT_PRINT")
            return self.methods[op]
        gateway = self.gateway.return_value.__enter__.return_value
        gateway.describe.side_effect = describe
        code, output = self.run_cli("--json")
        self.assertEqual(code, 1)
        report = json.loads(output)["mcp"]
        self.assertEqual(report["changes"], [])
        self.assertEqual(report["unavailable_operations"], [SUPPLY])
        self.assertEqual(gateway.describe.call_count, 44)
        self.gateway.assert_called_once_with(None)

    def test_invalid_options(self):
        for flags in [("--against",), ("--against", "--json"), ("--json", "--text"),
                      ("--text", "--machine"), ("--against=a", "--against=b"),
                      ("--store", "demo", "--sku", "1")]:
            self.assertEqual(self.run_cli(*flags)[0], 2, flags)
        self.gateway.assert_not_called()
