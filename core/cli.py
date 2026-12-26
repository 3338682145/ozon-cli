"""Registry driven integration. No network, transport or credential access."""
from __future__ import annotations

import csv
import importlib
import io
import json
import math
import os
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VERSION = "0.1.0"
PACKAGES = ("api", "catalog", "media", "trade", "orders", "growth", "finance")
STATUSES = {"ok", "preview", "partial", "blocked", "pending", "failed", "skipped"}
FLAGS = {"help", "apply", "simulate", "confirm-stdin"}
PUBLIC = set("help fixture state-dir out format input apply plan confirm-stdin simulate live store sku offer-id product-id from to tz as-of include limit max-pages cursor timeout interval baseline-from baseline-to".split())
SINGLE = PUBLIC - {"store", "sku", "offer-id", "product-id", "include"}
CONTROL = {s.replace("-", "_") for s in "help fixture state-dir out format input apply plan confirm-stdin simulate live".split()}


class UsageError(ValueError):
    pass


def load_registry(packages=PACKAGES):
    registry, gaps = {}, {}
    for name in packages:
        try:
            module = importlib.import_module(name)
        except ImportError as exc:
            gaps[name] = f"module_unavailable: {type(exc).__name__}"
            continue
        commands, handler = getattr(module, "COMMANDS", None), getattr(module, "handle", None)
        if not isinstance(commands, dict) or not callable(handler):
            gaps[name] = "invalid_module_contract"
            continue
        for command, spec in commands.items():
            if (not isinstance(command, str) or len(command.split()) != 2
                    or " ".join(command.split()) != command or not isinstance(spec, dict)
                    or spec.get("mode") not in {"R", "P", "W"}
                    or not isinstance(spec.get("id"), str) or not isinstance(spec.get("help"), str)
                    or not isinstance(spec.get("options"), list)
                    or any(not isinstance(s, str) or not s or s.startswith("-") or "_" in s or " " in s
                           for s in spec.get("options", []))):
                raise UsageError(f"invalid command registry: {name}/{command!r}")
            if command in registry:
                raise UsageError(f"duplicate command registration: {command}")
            registry[command] = {**spec, "module": name, "handle": handler}
    return registry, gaps


def parse(argv, registry):
    if not argv or argv in (["--help"], ["help"]):
        return None, {"help": True}
    if len(argv) == 2 and argv[1] == "--help":
        return None, {"help": True, "domain": argv[0]}
    if len(argv) < 2 or any(s.startswith("-") for s in argv[:2]):
        raise UsageError("需要二词命令；参数放在命令后，例如 product show --sku 001")
    command = " ".join(argv[:2])
    if command not in registry:
        raise UsageError(f"未知或未安装命令: {command}")
    allowed, options, i = PUBLIC | set(registry[command]["options"]), {}, 2
    if command in {"product show", "product resolve"}:
        allowed.add("source")
    while i < len(argv):
        token = argv[i]
        if not token.startswith("--") or token == "--":
            raise UsageError(f"仅接受长参数: {token}")
        name, sep, value = token[2:].partition("=")
        if name not in allowed:
            raise UsageError(f"不支持 --{name}")
        key = name.replace("-", "_")
        if name in FLAGS:
            if sep:
                raise UsageError(f"--{name} 是开关，不接受值")
            value = True
        elif not sep:
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 1
                value = argv[i]
            elif name not in PUBLIC:
                value = True  # module-defined switches are validated by the module
            else:
                raise UsageError(f"--{name} 缺少值")
        if name in SINGLE and key in options:
            raise UsageError(f"--{name} 不可重复")
        if key in options:
            if not isinstance(options[key], list):
                options[key] = [options[key]]
            options[key].append(value)
        else:
            options[key] = value
        i += 1
    return command, options


def _stamp(value):
    if not isinstance(value, str) or "T" not in value:
        raise UsageError("时间必须为带时区 RFC3339")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise UsageError("无效 RFC3339 时间") from exc
    if parsed.tzinfo is None:
        raise UsageError("RFC3339 缺少时区")
    return parsed.astimezone(timezone.utc)


def _day(value):
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise UsageError("日期必须为 YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise UsageError("日期必须为 YYYY-MM-DD")
    return parsed


def default_timezone(command, options):
    if options.get("live") == "seller" and command in {
            "finance accruals", "finance transactions", "finance export"}:
        return "Europe/Moscow"
    return "UTC"


def validate_common(options, *, default_tz="UTC"):
    if options.get("format", "json") not in {"json", "jsonl", "csv"}:
        raise UsageError("--format 只支持 json|jsonl|csv")
    for key in ("limit", "max_pages"):
        if key in options:
            value = options[key]
            if not isinstance(value, str) or not value.isascii() or not value.isdigit() or int(value) < 1:
                raise UsageError(f"{key} 必须为正整数")
    for key in ("timeout", "interval"):
        if key in options:
            try:
                value = float(options[key])
            except (ValueError, TypeError) as exc:
                raise UsageError(f"{key} 必须为正秒数") from exc
            if not math.isfinite(value) or value <= 0:
                raise UsageError(f"{key} 必须为有限正秒数")
    for key in ("store", "sku", "offer_id", "product_id"):
        if key in options:
            values = options[key] if isinstance(options[key], list) else [options[key]]
            if not values or any(not isinstance(v, str) or not v.strip() for v in values):
                raise UsageError(f"{key} 必须为非空字符串，JSON 标识不得使用数值")
    try:
        zone = ZoneInfo(options.get("tz", default_tz))
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise UsageError("--tz 必须为可用 IANA 时区") from exc
    window = {"tz": str(zone), "business_days_inclusive": True}
    for start, end, prefix in (("from", "to", ""), ("baseline_from", "baseline_to", "baseline_")):
        if (start in options) != (end in options):
            raise UsageError(f"{start}/{end} 必须成对提供")
        if start in options:
            first, last = _day(options[start]), _day(options[end])
            if last < first:
                raise UsageError("结束日期早于开始日期")
            try:
                exclusive = last + timedelta(days=1)
            except OverflowError as exc:
                raise UsageError("结束日期越界") from exc
            window[prefix + "start_inclusive"] = datetime.combine(first, time(), zone).astimezone(timezone.utc).isoformat()
            window[prefix + "end_exclusive"] = datetime.combine(exclusive, time(), zone).astimezone(timezone.utc).isoformat()
    if "as_of" in options:
        window["as_of"] = _stamp(options["as_of"]).isoformat()
    return window


def _json(text):
    def reject(value):
        raise ValueError(f"非法 JSON 数值 {value}")
    return json.loads(text, parse_float=str, parse_constant=reject)


def _load_json(path):
    try:
        return _json(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError) as exc:
        raise UsageError(f"无法读取 JSON 文件: {path} ({type(exc).__name__})") from exc


def load_fixture(path=None):
    result = {} if path is None else _load_json(path)
    if not isinstance(result, dict):
        raise UsageError("--fixture 顶层必须为 JSON 对象")
    return result


def read_rows(path):
    file = Path(path)
    try:
        if file.suffix.lower() == ".csv":
            with file.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                headers = reader.fieldnames
                if not headers or any(not h for h in headers) or len(set(headers)) != len(headers):
                    raise UsageError("CSV 表头为空或重复")
                rows = list(reader)
                if any(None in r or any(v is None for v in r.values()) for r in rows):
                    raise UsageError("CSV 行列数不一致")
        elif file.suffix.lower() == ".jsonl":
            rows = []
            for number, line in enumerate(file.read_text(encoding="utf-8-sig").splitlines(), 1):
                if line.strip():
                    try:
                        rows.append(_json(line))
                    except ValueError as exc:
                        raise UsageError(f"JSONL 第 {number} 行无效") from exc
        elif file.suffix.lower() == ".json":
            rows = _load_json(file)
            if isinstance(rows, dict):
                rows = [rows]
        else:
            raise UsageError("--input 仅支持 .json/.jsonl/.csv")
    except (OSError, UnicodeError) as exc:
        raise UsageError(f"无法读取输入: {type(exc).__name__}") from exc
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise UsageError("输入必须为对象或对象数组；JSONL 每行必须为对象")
    return rows


def prepare_rows(options):
    raw = read_rows(options["input"]) if "input" in options else [{}]
    result = []
    identifiers = ("sku", "offer_id", "product_id")
    for index, record in enumerate(raw, 1):
        normalized = {}
        for key, value in record.items():
            if not isinstance(key, str):
                raise UsageError("行参数名必须为字符串")
            key = key.replace("-", "_")
            if key in normalized:
                raise UsageError("行参数名重复（连字符/下划线）")
            if key in CONTROL or key.startswith("_"):
                raise UsageError(f"行不得覆盖控制参数: {key}")
            if key in identifiers and value == "":
                continue
            normalized[key] = value
        row = {**options, **normalized}
        if "store" in normalized and "store" in options:
            approved = options["store"] if isinstance(options["store"], list) else [options["store"]]
            if normalized["store"] not in approved:
                row["_store_mismatch"] = True
        source_values = normalized.get("source", [])
        source_values = source_values if isinstance(source_values, list) else [source_values]
        if "mcp" in source_values and options.get("source") != "mcp":
            row["_source_mismatch"] = True
        row.setdefault("row_id", str(index))
        if not isinstance(row["row_id"], (str, int)) or isinstance(row["row_id"], bool):
            raise UsageError("row_id 必须为字符串或整数")
        dimensions = {k: row[k] for k in identifiers if isinstance(row.get(k), list)}
        lengths = {len(v) for v in dimensions.values()}
        if len(lengths) > 1 or 0 in lengths:
            raise UsageError("重复商品标识必须等长，按位置配对")
        expanded = [{**row, **{k: values[n] for k, values in dimensions.items()}}
                    for n in range(next(iter(lengths), 1))]
        stores = row.get("store")
        if isinstance(stores, list):
            if not stores:
                raise UsageError("store 列表不能为空")
            result.extend({**entry, "store": store} for entry in expanded for store in stores)
        else:
            result.extend(expanded)
    return result


def filter_history(data, options):
    """Only the common history list is filtered; domain windows remain module-owned."""
    if "as_of" not in options:
        return data, None
    cutoff = _stamp(options["as_of"])
    if not isinstance(data.get("history"), list):
        return data, {"status": "delegated", "scope": "common_history_only", "reason": "domain_history_validation_owned_by_module"}
    kept, excluded = [], Counter()
    for record in data["history"]:
        if not isinstance(record, dict):
            excluded["invalid_record"] += 1
            continue
        try:
            if _stamp(record.get("observed_at")) > cutoff:
                excluded["observed_after_cutoff"] += 1
                continue
            win = record.get("window", {})
            end = record.get("window_end", record.get("end_at"))
            if isinstance(win, dict):
                end = win.get("end_exclusive", win.get("end", end))
            if end is not None and _stamp(end) > cutoff:
                excluded["window_after_cutoff"] += 1
                continue
        except ValueError:
            excluded["missing_or_invalid_timestamp"] += 1
            continue
        kept.append(record)
    return {**data, "history": kept}, {"status": "ok" if kept else "history_unavailable", "kept": len(kept), "excluded": dict(excluded), "scope": "history_only; domain snapshots require module validation"}


def aggregate(items):
    states = {item.get("status", "failed") for item in items}
    for status in ("blocked", "pending", "failed", "partial"):
        if status in states:
            return status
    return "preview" if "preview" in states else "ok"


def exit_code(status):
    return {"ok": 0, "preview": 0, "skipped": 0, "blocked": 3, "partial": 4, "pending": 5, "failed": 6}.get(status, 6)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _result(row, payload):
    identity = {key: row[key] for key in ("store", "sku", "offer_id", "product_id") if key in row}
    return {**payload, "row_id": row.get("row_id"), **identity}


def _blocked(rows, reason):
    return {"status": "blocked", "items": [_result(row, {"status": "blocked", "missing_reasons": [reason]}) for row in rows], "missing_reasons": [reason]}


def execute(command, spec, options, rows, data, state_dir):
    mode = spec["mode"]
    if "live" in options:
        from .live_reads import guard
        for row in rows:
            validate_common(row, default_tz=default_timezone(command, options))
        reason = guard(command, mode, options, rows, data)
        if reason:
            return _blocked(rows, reason)
    if (options.get("apply") or options.get("confirm_stdin")) and mode != "W":
        return _blocked(rows, "R/P 不允许执行或确认")
    if options.get("apply"):
        if not options.get("simulate"):
            return _blocked(rows, "仅允许显式 --simulate 模拟；本版本无真实发送入口")
        if not options.get("plan") or not options.get("confirm_stdin"):
            return _blocked(rows, "模拟 apply 仍需 --plan 文件和 --confirm-stdin")
        if not Path(options["plan"]).is_file():
            raise UsageError("--plan 文件不存在")
    if mode == "W" and rows:
        stores = [row.get("store") for row in rows]
        if any(not isinstance(s, str) or not s.strip() for s in stores) or len(set(stores)) != 1:
            return _blocked(rows, "写入批次必须明确且只限一个店铺")
    if any(row.get("_source_mismatch") for row in rows):
        return _blocked(rows, "MCP 来源只能由显式命令行 --source mcp 开启")
    cli_sources = options.get("source", [])
    cli_sources = cli_sources if isinstance(cli_sources, list) else [cli_sources]
    if "mcp" in cli_sources and options.get("source") != "mcp":
        return _blocked(rows, "MCP 来源不可与其他来源或重复来源混用")
    if options.get("source") == "mcp":
        from .live_reads import has_local_read_options
        forbidden = ("as_of", "from", "to", "baseline_from", "baseline_to", "apply", "simulate", "confirm_stdin")
        if (command not in {"product show", "product resolve", "api call"} or mode != "R"
                or any(k in options for k in forbidden) or data
                or has_local_read_options(options, allow_source=True)
                or any(any(k in row for k in forbidden)
                       or has_local_read_options(row, allow_source=True)
                       or row.get("source") != "mcp" for row in rows)
                or any(token.strip() in {"history", "keywords"} for row in rows
                       for value in (row.get("include", []) if isinstance(row.get("include", []), list) else [row.get("include")])
                       for token in str(value).split(","))
                or len({row.get("store") for row in rows}) != 1
                or not rows or not isinstance(rows[0].get("store"), str)
                or not rows[0]["store"].strip()
                or not isinstance(options.get("store"), str) or not options["store"].strip()
                or any(row.get("_store_mismatch") for row in rows)):
            return _blocked(rows, "MCP 仅限显式单店商品或 api call 当前只读，禁止夹具、历史和行级来源混用")
    if spec.get("module") == "catalog" and (
            "as_of" in options or any("as_of" in row for row in rows)):
        return _blocked(rows, "catalog 不支持 as-of 历史回放，不能以当前快照或预览代替历史观测")
    if command in {"product show", "product resolve"} and options.get("live") != "ozondata" and (
            "as_of" in options or any("as_of" in row for row in rows)):
        return _blocked(rows, "product show/resolve 不支持 as-of 历史回放，不能以当前商品代替历史观测")
    if spec.get("module") == "growth" and (
            ("fixture" in options and "snapshot" in options)
            or any("fixture" in row and "snapshot" in row for row in rows)):
        return _blocked(rows, "growth 的 fixture 与 snapshot 是互斥主数据来源，不可同时提供")
    fingerprints, targets, conflicts = [], {}, set()
    for i, row in enumerate(rows):
        fp = _canonical({k: v for k, v in row.items() if k not in CONTROL | {"row_id"}})
        fingerprints.append(fp)
        for key in ("sku", "offer_id", "product_id"):
            value = row.get(key)
            if isinstance(value, str) and value:
                matches = [p for p in data.get("products", []) if isinstance(p, dict)
                           and p.get("store") == row.get("store") and p.get(key) == value]
                identity = tuple((k, str(matches[0][k])) for k in ("product_id", "sku", "offer_id") if matches[0].get(k)) if len(matches) == 1 else ((key, value),)
                scope = tuple((k, _canonical(row.get(k))) for k in ("warehouse_id", "scheme", "action_id", "campaign_id", "auto_add_date"))
                target = (str(row.get("store")), command, identity, scope)
                intent = _canonical({k: v for k, v in row.items() if k not in CONTROL | {"row_id", "sku", "offer_id", "product_id"}})
                if target in targets and targets[target][1] != intent:
                    conflicts.update((i, targets[target][0]))
                else:
                    targets[target] = (i, intent)
    items, seen, indices, plans = [], {}, [], []
    allowed = {s.replace("-", "_") for s in PUBLIC | set(spec["options"])} | {"row_id"}
    if command in {"product show", "product resolve"}:
        allowed.add("source")
    for i, row in enumerate(rows):
        fp = fingerprints[i]
        if row.get("_store_mismatch"):
            items.append(_result(row, {"status": "blocked", "missing_reasons": ["CLI 店铺范围与输入行不符"]}))
            continue
        if mode == "W" and i in conflicts:
            items.append(_result(row, {"status": "blocked", "missing_reasons": ["conflicting_rows"]}))
            continue
        if fp in seen:
            original = seen[fp]
            items.append(_result(row, {"status": "skipped", "reason": "duplicate_row", "duplicate_of": rows[original]["row_id"], "duplicate_index": original + 1}))
            continue
        seen[fp] = i
        read_meta = None
        try:
            if set(row) - allowed:
                raise ValueError("输入行包含不支持的参数: " + ", ".join(sorted(set(row) - allowed)))
            validate_common(row, default_tz=default_timezone(command, options))
            effective = {**options, **row}
            local_data = data
            read_meta = None
            if "live" in options:
                from .live_reads import collect
                local_data, read_meta = collect(command, effective, dict(row))
                if read_meta["status"] in {"blocked", "failed"}:
                    items.append(_result(row, {"status": read_meta["status"],
                                              "read_meta": read_meta,
                                              "missing_reasons": read_meta["missing_reasons"]}))
                    continue
                local_data, history_meta = filter_history(local_data, effective)
                if history_meta and history_meta.get("status") == "history_unavailable":
                    read_meta = {**read_meta, "status": "partial", "missing_reasons":
                                 list(dict.fromkeys(read_meta["missing_reasons"] + ["history_unavailable"]))}
            collect_product = options.get("source") == "mcp" and command in {"product show", "product resolve"}
            if collect_product:
                try:
                    collected = importlib.import_module("readonly_mcp").collect(command, effective, dict(row))
                    if isinstance(collected, tuple):
                        if len(collected) != 2:
                            raise ValueError("invalid read adapter result")
                        local_data, read_meta = collected
                        if (not isinstance(read_meta, dict)
                                or read_meta.get("status") not in {"ok", "partial", "blocked", "failed"}
                                or not isinstance(read_meta.get("missing_reasons"), list)
                                or any(not isinstance(v, str) for v in read_meta["missing_reasons"])):
                            raise ValueError("invalid read adapter metadata")
                        if read_meta["missing_reasons"] and read_meta["status"] == "ok":
                            read_meta = {**read_meta, "status": "partial"}
                        if read_meta["status"] in {"blocked", "failed"}:
                            items.append(_result(row, {"status": read_meta["status"],
                                                      "source": {"kind": "mcp"}, "read_meta": read_meta,
                                                      "missing_reasons": read_meta["missing_reasons"]}))
                            continue
                    else:
                        local_data = collected  # legacy dict contract
                    from .mcp_data import normalize
                    local_data = normalize(local_data)
                    if not local_data["products"]:
                        raise ValueError("no usable product data")
                except Exception:
                    items.append(_result(row, {"status": "partial", "source": {"kind": "mcp"}, "missing_reasons": ["readonly_mcp_unavailable_or_failed"]}))
                    continue
            handler_row = dict(row)
            if "live" in options and options["live"] == "seller" and read_meta is not None:
                from .live_reads import SELLER_REMOTE_PAGINATION
                if command in SELLER_REMOTE_PAGINATION:
                    # collect already applied the remote cursor. Domain handlers
                    # merge options and row, so remove it from BOTH copies only.
                    effective = {k: v for k, v in effective.items() if k != "cursor"}
                    handler_row.pop("cursor", None)
            payload = spec["handle"](command, effective, handler_row, local_data)
            if collect_product:
                payload = {**payload, "source": {"kind": "mcp", "sources": local_data.get("sources", {})},
                           "missing_reasons": list(dict.fromkeys(payload.get("missing_reasons", []) + local_data.get("missing_reasons", [])))}
                if (local_data.get("status") in {"partial", "blocked", "failed"}
                        or local_data.get("missing_reasons")) and payload.get("status") in {"ok", "skipped"}:
                    payload["status"] = "partial"
            if not isinstance(payload, dict) or payload.get("status") not in STATUSES:
                raise RuntimeError("invalid_handle_result")
            if read_meta is not None:
                from .live_reads import merge
                payload = merge(payload, read_meta)
            if mode == "W" and payload["status"] == "ok":
                raise RuntimeError("W_handler_must_preview")
            if mode == "W" and payload["status"] == "preview":
                if any(k not in payload for k in ("before", "after", "impact", "request")) or not isinstance(payload["request"], dict) or not payload["request"]:
                    raise RuntimeError("invalid_write_preview")
            _canonical(payload)
        except ValueError as exc:
            payload = {"status": "failed", "error_type": "parameter_error", "missing_reasons": [str(exc)]}
        except Exception as exc:
            payload = {"status": "failed", "error_type": type(exc).__name__, "missing_reasons": ["module_contract_or_execution_error"]}
        if read_meta is not None and "read_meta" not in payload:
            payload["read_meta"] = read_meta
        items.append(_result(row, payload))
        if mode == "W" and payload.get("status") == "preview":
            indices.append(i)
            plans.append(payload)
    result = {"status": aggregate(items), "items": items}
    if any(item.get("error_type") == "parameter_error" for item in items):
        result["parameter_errors"] = True
    if mode != "W" or not plans or not all(item["status"] in {"preview", "skipped"} for item in items):
        return result
    try:
        run = getattr(importlib.import_module("safety"), "run")
    except (ImportError, AttributeError):
        result.update(safety_available=False, missing_reasons=["safety_module_unavailable; preview is not authorization"])
        if options.get("apply"):
            result["status"] = "blocked"
        return result
    try:
        checked = run(command, dict(options), [rows[i] for i in indices], plans, state_dir)
        if not isinstance(checked, dict) or checked.get("status") not in STATUSES or not isinstance(checked.get("items"), list):
            raise RuntimeError("invalid_safety_result")
        outcomes = checked["items"]
        if checked["status"] == "blocked" and not outcomes:
            reasons = checked.get("missing_reasons")
            if (not isinstance(reasons, list) or not reasons
                    or any(not isinstance(reason, str) or not reason.strip() for reason in reasons)):
                reason = checked.get("reason")
                reasons = [reason] if isinstance(reason, str) and reason.strip() else ["safety_blocked"]
            outcomes = [{"status": "blocked", "missing_reasons": list(reasons)} for _ in indices]
        if len(outcomes) != len(indices) or any(not isinstance(v, dict) or v.get("status") not in STATUSES for v in outcomes):
            raise RuntimeError("invalid_safety_items")
        _canonical(checked)
    except Exception as exc:
        return {"status": "blocked", "items": items, "missing_reasons": ["safety_failed_closed"], "error_type": type(exc).__name__}
    final = list(items)
    for index, outcome in zip(indices, outcomes):
        final[index] = _result(rows[index], outcome)
    # Duplicate rows stay visible and are never sent to safety a second time.
    return {**checked, "status": aggregate([{"status": checked["status"]}, *final]), "items": final, "previews": items}


def help_text(registry, command=None, domain=None, gaps=None):
    lines = ["Ozon CLI 0.1.0 · 本地快照 / 显式只读适配 / 模拟；无生产写入入口", "用法: python3.12 -m core <域> <动作> [--参数 值]", "权限: R 只读，P 仅预览，W 默认预览；apply 仅显式 simulate。", ""]
    for key in sorted(registry):
        if (command and key != command) or (domain and key.split()[0] != domain):
            continue
        spec = registry[key]
        lines.extend([f"{key} [{spec['id']} {spec['mode']}] {spec['help']}", "  专用参数: " + " ".join("--" + s for s in spec["options"])])
    lines.extend(["", "公共参数（命令之后）:",
        "  --store 字符串，可重复；显式 CLI 店铺限制行范围。商品标识重复按位置配对，保留前导零。", 
        "  --fixture JSON对象文件 默认空夹具（非平台实测）；--input JSON/JSONL/CSV。",
        "  --format json|jsonl|csv 默认json；--out 文件 默认stdout；--help 开关。",
        "  --from/--to YYYY-MM-DD 成对、含首尾日；--tz IANA 默认UTC；live seller finance accruals/transactions/export 默认Europe/Moscow。",
        "  --as-of 带时区RFC3339 截止观测；真实 catalog 注册模块全部命令（含预览）不支持历史回放，含全局、行级及行覆盖；不得用当前快照替代历史。",
        "  product show/resolve 的非历史来源同样拒绝 as-of；ozondata 仍须通过历史适配器命令白名单，不因 as-of 获得支持。",
        "  --baseline-from/--baseline-to 对照日；growth 的 --snapshot 与 --fixture 是互斥主来源（含行级）；对照等不同用途参数仍可组合。",
        "  --live seller|ozondata|performance 显式单店单行只读；禁止离线文件/source，ozondata 必须 as-of。",
        "  live 的来源、身份和查询参数必须来自 CLI；input 单行仅可重复相同参数或设置 row_id。",
        "  api doctor --api seller --store demo --live seller：固定 seller/info 探针，仅支持额外 --format；不接受路径、输入、时间或 method。",
        "  --source mcp 商品 show/resolve 的兼容只读入口；须显式单店，禁止夹具与历史混用。",
        "  --include 来源字符串，可重复；业务模块解释；live 仅调用白名单 COMMAND_SET 适配器。", 
        "  --limit/--max-pages 正整数；--cursor 字符串；默认值由业务模块规定。",
        "  --timeout/--interval 有限正秒数；core 不轮询、不创建后台任务。",
        "  --plan 文件路径（亦可用于只读核验）；core 不解析业务计划。",
        "  --apply --simulate --plan 文件 --confirm-stdin 均必需才可交 safety 模拟。",
        "  --state-dir 本地目录 默认 .ozon-cli-state；仅 safety 可创建/写入。",
        "  文件参数无网络解析；不接收凭证；不支持 --yes。",
        "示例: python3.12 -m core product show --store demo --sku 001 --fixture demo.json"])
    if gaps:
        lines.append("未安装/无有效注册表: " + ", ".join(sorted(gaps)))
    return "\n".join(lines) + "\n"


def render(result, fmt):
    if fmt == "json":
        return json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    common = {k: v for k, v in result.items() if k != "items"}
    rows = [{"envelope": common, **item} for item in result.get("items", [])]
    if not rows:
        rows = [{"envelope": common, "status": result["status"]}]
    if fmt == "jsonl":
        return "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows)
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=sorted({k for row in rows for k in row}), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: json.dumps(v, ensure_ascii=False, allow_nan=False) if isinstance(v, (dict, list, bool)) or v is None else v for k, v in row.items()})
    return stream.getvalue()


def _output_target(options, state_dir):
    if not options.get("out"):
        return None
    target = Path(options["out"]).resolve()
    file_keys = {"input", "fixture", "plan", "patch", "snapshot", "draft", "base_snapshot", "baseline", "expected", "mapping", "manifest", "evidence", "assets", "costs", "rates", "rules", "statement", "scenarios", "actual", "file", "files", "inbound_plan", "refs", "facts", "params_file", "basis", "form", "fx_source"}
    inputs = []

    def protect_files(values):
        for key, value in values.items():
            key = key.replace("-", "_")
            if key in file_keys or key.endswith("_file"):
                for item in value if isinstance(value, list) else [value]:
                    if isinstance(item, str) and item:
                        inputs.append(Path(item).resolve())

    protect_files(options)
    if "input" in options:
        for row in read_rows(options["input"]):
            protect_files(row)
    config = os.environ.get("OZON_CLI_CONFIG")
    if config:
        inputs.append(Path(config).resolve())
    if target in inputs or any(target.exists() and p.exists() and target.samefile(p) for p in inputs) or target.is_relative_to(state_dir.resolve()):
        raise UsageError("--out 不得覆盖输入/计划或安全状态目录")
    if not target.parent.is_dir() or target.is_dir():
        raise UsageError("--out 必须指向已存在目录中的文件")
    return target


def main(argv=None, *, stdout=None, stderr=None, registry=None):
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    command, options = None, {}
    try:
        if registry is None:
            registry, gaps = load_registry()
        else:
            gaps = {}
        command, options = parse(list(sys.argv[1:] if argv is None else argv), registry)
        if options.get("help"):
            stdout.write(help_text(registry, command, options.get("domain"), gaps))
            return 0
        if command == 'api doctor' and 'live' in options:
            # Reject user paths/input before any local file can be opened.
            from .seller_doctor_reads import validate
            reason = validate(command, registry[command]['mode'], options, [dict(options)], {})
            if reason:
                raise UsageError(reason)
        window = validate_common(options, default_tz=default_timezone(command, options))
        data, history = filter_history(load_fixture(options.get("fixture")), options)
        rows = prepare_rows(options)
        state_dir = Path(options.get("state_dir", ".ozon-cli-state"))
        target = _output_target(options, state_dir)  # fail before invoking any handler/safety
        result = execute(command, registry[command], options, rows, data, state_dir)
        result.update(command=command, version=VERSION, mode=registry[command]["mode"], window=window,
                      observed_at=datetime.now(timezone.utc).isoformat(),
                      source={"kind": options["live"] if "live" in options else "mcp" if options.get("source") == "mcp" else "local_snapshot" if registry[command].get("module") == "growth" and ("snapshot" in options or any("snapshot" in row for row in rows)) else "local_fixture" if options.get("fixture") else "module_sources", "platform_verified": False})
        result["complete"] = result["status"] in {"ok", "preview", "skipped"}
        if history is not None:
            result["history_filter"] = history
        if not rows:
            result.update(status="partial", complete=False, missing_reasons=["empty_input"])
        code = exit_code(result["status"])
        if result.get("parameter_errors") and code != 3:
            code = 2
        text = render(result, options.get("format", "json"))
        if target:
            target.write_text(text, encoding="utf-8")
        else:
            stdout.write(text)
        return code
    except (UsageError, OSError, UnicodeError) as exc:
        stderr.write(f"参数或本地文件错误: {exc}\n")
        stdout.write(json.dumps({"status": "failed", "command": command, "items": [], "error_type": "parameter_error"}, ensure_ascii=False) + "\n")
        return 2
