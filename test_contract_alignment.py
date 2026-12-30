"""Offline regressions for parity between doctor, snapshots and the gateway."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cli
import contracts
import lineage
from gateway import Gateway

ADS = "GetCampaignDailyStats"
BUNDLE = "SupplyOrderBundle"
PRODUCT = "ProductAPI_GetProductAttributesV4"


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.methods = contracts._baseline()
        self.file = Path(self.enterContext(TemporaryDirectory())) / "candidate.json"
        self.source = self.enterContext(patch.object(Gateway, "describe",
                                                    side_effect=self.methods.__getitem__))

    def doctor(self, offline, expected, text=False):
        argv = ["doctor", "--contracts", "--text" if text else "--machine"]
        if offline:
            self.file.write_text(json.dumps({"version": 1, "methods": self.methods}))
            argv.extend(["--against", str(self.file)])
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(argv, stdin=io.StringIO(), stdout=out, stderr=err, environ={})
        self.assertNotIn("PRIVATE_MARKER", out.getvalue() + err.getvalue())
        self.assertEqual(code, expected, out.getvalue()[:240])
        if text:
            return out.getvalue()
        result = json.loads(out.getvalue())
        self.assertEqual(result["complete"], code == 0)
        return result["data"]["mcp"]

    def test_header_and_unknown_path_cannot_pass_as_optional(self):
        for location, name in (("header", "X-Locale"), ("path", "region"), ("cookie", "lang")):
            with self.subTest(location=location):
                meta = {"name": name, "in": location, "required": False, "schema": {"type": "string"}}
                self.methods[ADS]["parameters"].append(meta)
                try:
                    with self.assertRaises(ValueError):
                        Gateway._split_params(self.methods[ADS], {})
                    for offline in (False, True):
                        report = self.doctor(offline, 1)
                        self.assertEqual(report["blocked_operations"], [ADS])
                        self.assertIn("ads stats", report["affected_commands"])
                        self.assertEqual(report["changes"][0]["kind"], "unsupported_parameter")
                finally:
                    self.methods[ADS]["parameters"].pop()
        self.methods[ADS]["parameters"].append({"in": "query", "name": "lang", "required": False})
        self.assertEqual(self.doctor(False, 0)["blocked_operations"], [])

    def test_query_name_cannot_shadow_a_path_parameter(self):
        op = "GetProductsV2"
        self.methods[op]["parameters"].append(
            {"in": "query", "name": "campaignId", "required": False, "schema": {"type": "string"}})
        with self.assertRaises(ValueError):
            Gateway._split_params(self.methods[op], {"campaignId": "123"})
        self.assertEqual(self.doctor(True, 1)["blocked_operations"], [op])

    def test_query_cannot_steal_required_or_optional_body_fields(self):
        for op, name, params in [
            (BUNDLE, "limit", {"limit": 100, "bundle_ids": ["demo"]}),
            ("PatchProductCampaign", "dailyBudget", {"campaignId": "1", "dailyBudget": 150}),
        ]:
            with self.subTest(op=op):
                row = self.methods[op]
                row["parameters"].append({"name": name, "in": "query", "required": False,
                                          "schema": {"type": "integer"}})
                for offline in (True, False):
                    report = self.doctor(offline, 1)
                    self.assertEqual(report["blocked_operations"], [op])
                    self.assertEqual(report["changes"][0]["kind"], "unsupported_parameter")
                with self.assertRaises(ValueError):
                    Gateway._split_params(row, params)
                row["parameters"].pop()

    def test_new_body_field_cannot_shadow_existing_path(self):
        row = self.methods["PatchProductCampaign"]
        row["request_schema"]["properties"]["campaignId"] = {"type": "string"}
        self.assertEqual(self.doctor(True, 1)["blocked_operations"], ["PatchProductCampaign"])

    def test_bad_path_does_not_hide_other_diagnostics(self):
        del self.methods["GetProductsV2"]["path"]
        report = self.doctor(False, 1)
        self.assertEqual(report["checked"], 44)
        self.assertEqual(report["blocked_operations"], ["GetProductsV2"])

    def test_new_required_response_field_also_asks_for_review(self):
        item = self.methods["returnsList"]["response_schemas"]["200"]["properties"]["returns"]["items"]
        item["properties"]["type"] = {"type": "string"}
        item.setdefault("required", []).append("type")
        for offline in (True, False):
            report = self.doctor(offline, 0)
            self.assertEqual(report["review_operations"], ["returnsList"])
            self.assertEqual(report["changes"][0]["consumers"][0]["script"], "records.py")
            self.assertFalse(report["changes"][0]["breaking"])

    def test_supply_reason_preserved_and_checked_without_echoing_prose(self):
        g = Mock()
        g.describe.side_effect = self.methods.__getitem__
        exported = contracts.snapshot(g)
        self.assertEqual(exported["methods"][BUNDLE]["safety_reason"],
                         "POST without read indicators (default-to-write)")
        for value in ("PRIVATE_MARKER", None):
            if value:
                self.methods[BUNDLE]["safety_reason"] = value
            else:
                self.methods[BUNDLE].pop("safety_reason")
            with self.assertRaises(ValueError):
                Gateway._supply_description(BUNDLE, self.methods[BUNDLE])
            candidate = contracts.snapshot(g)
            self.assertNotIn("PRIVATE_MARKER", json.dumps(candidate))
            self.assertNotEqual(candidate, exported)
            for offline in (True, False):
                report = self.doctor(offline, 1)
                self.assertEqual(report["blocked_operations"], [BUNDLE])
                self.assertEqual(report["affected_commands"], ["supply export"])
                self.assertEqual(report["affected_workflows"], ["WF13"])
                change, = report["changes"]
                self.assertEqual((change["kind"], change["field"]), ("permission_changed", "safety_reason"))

    def test_newly_declared_fields_are_reviewable_not_blocking(self):
        def fields(op):
            return self.methods[op]["response_schemas"]["200"]["properties"]
        accrual = fields("GetFinanceAccrualByDay")["accruals"]["items"]["properties"]
        products = accrual["posting"]["properties"]["products"]["items"]["properties"]
        products["quantity"] = {"type": "integer", "format": "int32"}
        fields("returnsList")["returns"]["items"]["properties"]["type"] = {"type": "string"}
        fields("returnsList")["other"] = {"type": "string"}
        for offline in (False, True):
            report = self.doctor(offline, 0)
            self.assertEqual(report["blocked_operations"], [])
            self.assertEqual(report["review_operations"], ["GetFinanceAccrualByDay", "returnsList"])
            changes = {c["field"]: c for c in report["changes"]}
            for field, command in (("accruals[].posting.products[].quantity", "finance accruals"),
                                   ("returns[].type", "return list")):
                item = changes[field]
                self.assertTrue(item["review_required"])
                self.assertFalse(item["breaking"])
                reader, = item["consumers"]
                self.assertEqual(reader["script"], "records.py")
                self.assertIn(command, reader["commands"])
            self.assertEqual(changes["other"]["consumers"], [])
        self.assertIn("[REVIEW]", self.doctor(True, 0, text=True))

    def test_unverified_request_does_not_hit_response_or_unrelated_consumers(self):
        method = self.methods["PostingFbsList"]
        method["request_schema"]["properties"]["filter"]["properties"]["status"] = {"type": "array"}
        method["response_schemas"]["200"]["properties"]["filter"] = {"type": "object"}
        changes = {c["scope"]: c for c in self.doctor(True, 0)["changes"]}
        self.assertEqual({r["script"] for r in changes["request"]["consumers"]}, {"business.py"})
        self.assertEqual(changes["response"]["consumers"], [])

    def test_baseline_read_once_per_invocation_and_not_cached_across_calls(self):
        with patch.object(contracts, "_read", wraps=contracts._read) as read:
            for offline in (True, False, False):
                read.reset_mock()
                self.assertEqual(self.doctor(offline, 0)["checked"], 44)
                self.assertEqual(sum(c.args == ("contracts.json",) for c in read.call_args_list), 1)
        self.assertEqual(self.source.call_count, 88)

    def test_execution_reads_a_fresh_baseline_after_diagnostics(self):
        self.doctor(False, 0)
        with patch.object(contracts, "_read", side_effect=OSError("unavailable")):
            with self.assertRaises(contracts.ContractError):
                contracts.require(ADS, self.methods[ADS])

    def test_orphaned_unverified_dependency_rejected(self):
        index = lineage.load()
        index["returnsList"]["consumers"][0]["unverified_response_fields"].remove("returns[].type")
        with self.assertRaises(ValueError):
            lineage.validate(index, self.methods)

    def test_union_type_rendering(self):
        fields = self.methods[PRODUCT]["response_schemas"]["200"]["properties"]["result"]["items"]["properties"]
        fields["id"]["type"] = ["integer", "null"]
        change, = self.doctor(True, 1)["changes"]
        self.assertEqual(change["before"], "integer")
        self.assertEqual(change["after"], ["integer", "null"])
        self.assertIn("integer -> integer | null", self.doctor(True, 1, text=True))
        fields["id"]["type"] = ["integer", "PRIVATE_MARKER"]
        self.doctor(False, 1)
        self.doctor(True, 1)
