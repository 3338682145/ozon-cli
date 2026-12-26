"""Offline business probes for every command registered by api.

Only synthetic files in a TemporaryDirectory are read. No live/source=mcp,
apply, credentials, user files or business transports are used. JSONL stdout
contains one measured result per registered command, including unknown additions.
These probes establish local behavior, not production replacement equivalence.
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

__all__ = ["main"]

STAMP = "2026-02-01T00:00:00Z"


def _require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def _seed(root):
    (root / "data").mkdir()
    (root / "knowledge").mkdir()
    spec = {
        "swagger": "2.0", "info": {"version": "probe-synthetic-1"},
        "paths": {
            "/v4/product/info/attributes": {"post": {
                "operationId": "ProbeAttributes", "summary": "synthetic attributes",
                "x-restrictions": ["synthetic read only"],
                "x-alternatives": ["ProbeAlternative"],
                "parameters": [{"in": "body", "name": "body", "required": True,
                                "schema": {"type": "object", "required": ["ids"]}}]}},
            "/api/client/statistics/{UUID}": {"get": {
                "operationId": "ProbeStatistics", "summary": "synthetic statistics",
                "parameters": [{"in": "path", "name": "UUID", "required": True},
                               {"in": "query", "name": "q", "required": True}]}},
            "/probe/write": {"post": {"operationId": "ProbeWrite", "x-cli-mode": "W"}},
        },
    }
    for name in ("seller_swagger.json", "perf_swagger.json"):
        (root / "data" / name).write_text(json.dumps(spec), encoding="utf-8")
    (root / "knowledge" / "workflows.yaml").write_text(
        "- name: probe\n  description: synthetic-only workflow\n"
        "- name: probe_extra\n  description: must not leak into selection\n", encoding="utf-8")
    reasons = ["missing_credentials", "store_mismatch", "subscription_insufficient", "version_unsupported"]
    fixture = {
        "synthetic": True,
        "reports": [
            {"store": "demo", "type": "sales", "report_id": "001", "state": "ready",
             "filters": {"period": "2026-01"}, "observed_at": STAMP,
             "content": [{"sku": "001", "units": "2"}]},
            {"store": "demo", "type": "sales", "report_id": "002", "state": "expired"},
            {"store": "other", "type": "sales", "report_id": "999", "state": "ready"},
        ],
        "api_diagnostics": [
            {"store": "demo", "api": "seller", "reason": reason,
             "observed_at": STAMP, "token": "SYNTHETIC_REDACTION_SENTINEL"}
            for reason in reasons
        ] + [{"store": "demo", "api": "seller", "status_code": 429}],
    }
    path = root / "fixture.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")
    return path


def _payload(result):
    rows = result.get("items")
    _require(isinstance(rows, list) and len(rows) == 1, "未返回唯一业务行")
    _require(isinstance(rows[0], dict), "业务行不是对象")
    return rows[0]


def _discovery(p, result):
    _require(p.get("status") == "ok", "发现未成功")
    items = p.get("items", [])
    _require(len(items) == 1, "定位结果不唯一")
    op = items[0]
    _require(op.get("operation_id") == "ProbeAttributes", "方法标识错位")
    _require(op.get("path") == "/v4/product/info/attributes" and op.get("http_method") == "POST", "路径或HTTP动词错误")
    _require(op.get("safe_readonly") is True, "未识别语义只读方法")
    _require(op.get("schema", {}).get("parameters", [{}])[0].get("schema", {}).get("required") == ["ids"], "必填体结构丢失")
    _require(op.get("restrictions") == ["synthetic read only"] and op.get("alternatives") == ["ProbeAlternative"], "限制或替代项丢失")
    _require(p.get("version") == "probe-synthetic-1" and p.get("network_requests") == 0, "版本或零请求证据缺失")


def _workflow(p, result):
    _require(p.get("status") == "ok" and p.get("selector") == "probe", "流程选择错误")
    _require("synthetic-only workflow" in p.get("content", "") and "probe_extra" not in p.get("content", ""), "流程块边界错误")
    _require(p.get("executable") is False and p.get("execution_reason") == "documentation_only_no_workflow_executor", "文档流程未明确禁止执行")


def _post(p, result):
    req = p.get("request", {})
    _require(p.get("status") == "partial" and p.get("missing_reason") == "transport_unavailable" and p.get("pages") == 0, "离线传输缺口未明确")
    _require(req.get("api") == "seller" and req.get("store") == "demo", "请求归属错误")
    _require(req.get("method") == "POST" and req.get("path") == "/v4/product/info/attributes", "POST请求目标错误")
    _require(req.get("body") == {"ids": ["001"]} and req.get("query") == {}, "请求体或前导零丢失")


def _get(p, result):
    req = p.get("request", {})
    _require(p.get("missing_reason") == "transport_unavailable" and p.get("pages") == 0, "GET意外进入传输")
    _require(req.get("api") == "performance" and req.get("method") == "GET" and req.get("body") is None, "GET请求类型错误")
    _require(req.get("path") == "/api/client/statistics/a%2Fb%20%3F", "路径变量编码错误")
    _require(req.get("query") == {"q": ["a b", "x&y"], "zero": "001", "extra": "z"}, "查询参数丢失")
    _require("q=a+b&q=x%26y" in req.get("url", "") and "zero=001" in req.get("url", "") and "extra=z" in req.get("url", ""), "查询串编码错误")


def _doctor(p, result):
    _require(p.get("status") == "partial" and p.get("missing_reason") == "not_probed", "把合成诊断当作实测")
    _require([x.get("reason") for x in p.get("checks", [])] == ["missing_credentials", "store_mismatch", "subscription_insufficient", "version_unsupported", "rate_limited"], "诊断原因未区分")
    _require(all(x.get("live_probe") is False for x in p.get("checks", [])) and p.get("network_requests") == 0, "诊断缺少离线标记")
    _require("SYNTHETIC_REDACTION_SENTINEL" not in json.dumps(result), "诊断泄露非白名单字段")


def _report_list(p, result):
    _require(p.get("status") == "ok", "报表列表未成功")
    _require([r.get("report_id") for r in p.get("items", [])] == ["001", "002"], "报表店铺过滤或ID保留错误")
    _require(p.get("total") == 2 and p.get("total_basis") == "local_snapshot_only", "列表数量来源错误")


def _report_status(p, result):
    _require(p.get("report_id") == "001" and p.get("report", {}).get("state") == "ready", "状态未关联既有任务号")
    _require(p.get("report", {}).get("observed_at") == STAMP and p.get("status") == "ok", "回执观测时间或就绪态错误")


def _download(p, result):
    _require(p.get("status") == "ok" and p.get("report_id") == "001", "下载未复用任务号")
    _require(p.get("content") == [{"sku": "001", "units": "2"}] and p.get("network_requests") == 0, "本地下载内容或零请求错误")


def _expired(p, result):
    _require(p.get("status") == "pending" and p.get("report_id") == "002", "过期下载丢失任务号或误判失败")
    _require(p.get("missing_reason") == "download_expired_recheck_existing_id", "过期未指向原任务复查")


def _create(p, result):
    _require(result.get("status") == "preview", "创建未停留在预览")
    previews = result.get("previews")
    if isinstance(previews, list) and previews:
        p = previews[0]
    _require(p.get("status") == "preview", "业务预览不存在")
    _require(p.get("before", {}).get("existing_report_ids") == ["001", "002"], "创建去重前态不完整")
    _require(p.get("after") == {"type": "sales", "filters": {"period": "2026-02"}, "state": "requested"}, "创建目标值不匹配")
    _require(p.get("impact", {}).get("store") == "demo" and p.get("impact", {}).get("server_tasks_created") == 1, "创建影响不明确")
    _require(p.get("request") == {"action": "report.create", "store": "demo", "type": "sales", "filters": {"period": "2026-02"}}, "创建请求不确定或夹带动作")


def _cases(command):
    if command in ("api search", "api describe"):
        selectors = [["--query", "synthetic attributes"]] if command == "api search" else []
        selectors += [["--method", "ProbeAttributes"], ["--path", "/v4/product/info/attributes"]]
        return [(s, _discovery) for s in selectors], "按词/方法/路径定位并核结构、版本、限制及替代项", ""
    if command == "api workflow":
        return [(["--workflow", "probe"], _workflow)], "核流程精确块及不可执行说明", ""
    if command == "api call":
        return [(["--api", "seller", "--method", "ProbeAttributes", "--params", '{"ids":["001"]}'], _post),
                (["--api", "performance", "--method", "ProbeStatistics", "--path-params", '{"UUID":"a/b ?"}',
                  "--params", '{"q":["a b","x&y"],"zero":"001"}', "--query-params", '{"extra":"z"}'], _get)], "核Seller POST体和Performance GET路径编码、重复查询值及离线阻断", "仅核请求构造；无传输，实际HTTP捕获及平台权限未验证"
    if command == "api doctor":
        return [([], _doctor)], "核五类诊断分离、未探测及敏感字段不回显", "合成诊断，真实凭据/套餐/限流未探测"
    if command == "report list":
        return [(["--type", "sales"], _report_list)], "核店铺隔离、字符串任务号及快照计数", ""
    if command == "report status":
        return [(["--type", "sales", "--report-id", "001"], _report_status)], "核已有任务就绪状态及观测时间", ""
    if command == "report download":
        return [(["--type", "sales", "--report-id", "001"], _download),
                (["--type", "sales", "--report-id", "002"], _expired)], "核本地下载内容、零请求及过期保留任务号", ""
    if command == "report create":
        return [(["--type", "sales", "--filters", '{"period":"2026-02"}'], _create)], "核创建前后态、影响范围及单一确定性请求，仅预览", "生产创建及异步回读未验证；禁止发送"
    return [([], None)], "新增注册命令已调用但缺少专用业务断言", "未建立此命令合成输入与业务字段验收"


def _deny_network(*args, **kwargs):
    raise RuntimeError("offline_probe_network_forbidden")


def _run(command, registry, cli, root, fixture):
    cases, check, gap = _cases(command)
    measured = []
    failures = []
    failure_statuses = []
    for extra, validator in cases:
        argv = command.split() + ["--store", "demo", "--fixture", str(fixture),
                                  "--state-dir", str(root / "state")]
        if command.startswith("api "):
            argv += ["--mcp-root", str(root)]
        argv += extra
        stdout, stderr = io.StringIO(), io.StringIO()
        try:
            # Capture incidental print calls too, preserving strict JSONL externally.
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(argv, stdout=stdout, stderr=stderr, registry=registry)
            result = json.loads(stdout.getvalue())
            measured.append(result.get("status", "failed"))
            _require(code != 2 and not result.get("parameter_errors") and result.get("error_type") != "parameter_error", "参数错误，不能算通过")
            p = _payload(result)
            _require(p.get("error_type") != "parameter_error", "行参数错误，不能算通过")
            _require(validator is not None, "新增命令缺少专用核验")
            _require(not stderr.getvalue().strip(), "CLI产生诊断，需人工核对")
            validator(p, result)
        except AssertionError as exc:
            failures.append(str(exc))
            if measured:
                failure_statuses.append(measured[-1])
        except Exception as exc:
            failures.append("探针异常:" + type(exc).__name__)
    # Report an actual observed status, prioritizing a failing invocation if any.
    status = failure_statuses[0] if failure_statuses else (measured[0] if measured else "failed")
    return {"command": command, "status": status, "verified": not failures,
            "check": check, "reason": "；".join(failures + ([gap] if gap else []))}


def main():
    import sys
    from core import cli

    registry, gaps = cli.load_registry(packages=("api",))
    if not registry:
        # No invented command or invented measurement when the package is absent.
        sys.stderr.write("api 注册表不可用，未执行探针\n")
        return 1
    failed = False
    with tempfile.TemporaryDirectory(prefix="ozon-probe-api-") as directory:
        root = Path(directory)
        fixture = _seed(root)
        with contextlib.ExitStack() as stack:
            for name in ("socket.create_connection", "socket.socket.connect", "socket.socket.connect_ex", "socket.getaddrinfo"):
                stack.enter_context(patch(name, _deny_network))
            for command in sorted(registry):
                record = _run(command, registry, cli, root, fixture)
                failed |= not record["verified"]
                sys.stdout.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 1 if failed else 0
