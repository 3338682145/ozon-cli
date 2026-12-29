"""Lightweight read-only integration diagnostics; never execute version commands."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
import hashlib
import io
import importlib
import json
import os
from pathlib import Path

import runtime_config
import re
import stat

import contracts
from gateway import Gateway
import history
import lineage
import opstasks
import seller
from windows import window

COMMANDS = {"doctor": ("[--json] [--store STORE --sku SKU [--as-of RFC3339] [--complete-days N]]"
                       " | doctor --contracts [--against FILE] [--json | --text]")}
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}\Z")
_COUNT_KEYS = frozenset({"requestedDays", "presentDays", "missingDays"})


def _now():
    return datetime.now(timezone.utc)


class _Sink:
    def write(self, text):
        return len(text)

    def flush(self):
        pass


class _Capture(io.StringIO):
    def write(self, text):
        if self.tell() + len(text) > 4 * 1024 * 1024:
            raise ValueError("Diagnostic output limit")
        return super().write(text)


def _options(command, argv):
    if command != "doctor":
        raise ValueError()
    options = {}
    index = 0
    while index < len(argv):
        token = argv[index]
        if not isinstance(token, str) or not token.startswith("--"):
            raise ValueError()
        key, sep, value = token[2:].partition("=")
        if key not in {"json", "contracts", "against", "text", "store", "sku", "as-of", "complete-days"} or key in options:
            raise ValueError()
        if key in {"json", "contracts", "text"}:
            if sep:
                raise ValueError()
            options[key] = True
            index += 1
            continue
        if not sep:
            index += 1
            if index >= len(argv):
                raise ValueError()
            value = argv[index]
        if not isinstance(value, str) or not value or any(ord(c) < 32 for c in value):
            raise ValueError()
        options[key] = value
        index += 1
    if "text" in options and "json" in options:
        raise ValueError()
    if ("text" in options or "against" in options) and "contracts" not in options:
        raise ValueError()
    if options.get("against", "").startswith("-"):
        raise ValueError()
    scoped = options.keys() - {"json", "contracts", "text", "against"}
    if "contracts" in options and scoped:
        raise ValueError()
    if scoped:
        if not {"store", "sku"} <= options.keys():
            raise ValueError()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", options["store"]):
            raise ValueError()
        if not re.fullmatch(r"[0-9]{1,30}", options["sku"]):
            raise ValueError()
        options["cutoff-source"] = "explicit" if "as-of" in options else "decision_time"
        if "as-of" not in options:
            options["as-of"] = _now().isoformat(timespec="milliseconds").replace("+00:00", "Z")
        options["complete-days-explicit"] = "complete-days" in options
        options.setdefault("complete-days", "7")
        resolved = window({"as_of": options["as-of"], "complete_days": options["complete-days"]})
        return options, resolved
    return options, None


def _build(path, executable=False):
    """Hash a fixed regular file without launching it or following a final symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024 * 1024:
                raise ValueError()
            if executable and not info.st_mode & 0o111:
                raise ValueError()
            digest = hashlib.sha256()
            remaining = 64 * 1024 * 1024 + 1
            while remaining:
                chunk = source.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                digest.update(chunk)
            if remaining == 0:
                raise ValueError()
        return {"status": "available", "version": "sha256:" + digest.hexdigest()[:16]}
    except Exception:
        return {"status": "unavailable", "version": None}


def _mcp(*, detailed=False, against=None):
    failure = "lineage_invalid"
    try:
        with redirect_stdout(_Sink()), redirect_stderr(_Sink()):
            methods = contracts._baseline() if detailed else None
            if detailed:
                index = lineage.load(methods)
            if against is not None:
                failure = "snapshot_unavailable"
                report = contracts.compare_file(against, include_diff=True, _methods=methods)
            else:
                failure = "description_unavailable"
                with Gateway(None) as gateway:
                    report = contracts.check(gateway, include_diff=detailed, _methods=methods)
        items, errors = report["items"], report["errors"]
        if not isinstance(items, list) or not isinstance(errors, list):
            raise ValueError()
        def names(rows):
            return sorted({row["operation_id"] for row in rows
                           if isinstance(row, dict) and isinstance(row.get("operation_id"), str)
                           and _NAME.fullmatch(row["operation_id"])})
        complete = report.get("complete") is True and not errors
        deprecated = [i for i in items if isinstance(i, dict) and i.get("deprecated") is True]
        result = {"status": "ok" if complete else "failed", "checked": len(items),
                  "error_count": len(errors), "error_operations": names(errors),
                  "deprecated_operations": names(deprecated)}
        if detailed:
            failure = "impact_unavailable"
            result["source"] = "file" if against is not None else "mcp"
            result.update(lineage.impact(report, index))
            result["added_count"] = sum(i["status"] == "added" for i in items)
            result["checked"] -= result["added_count"]
            if not items:
                result["failure"] = "snapshot_invalid" if against is not None else "description_unavailable"
            if result["blocked_operations"]:
                result["status"] = "failed"
            if any(change["breaking"] for change in result["changes"]):
                from machine import report_failure
                report_failure("contract_mismatch")
        return result
    except Exception:
        result = {"status": "failed", "checked": 0, "error_count": 1,
                  "error_operations": [], "deprecated_operations": []}
        if detailed:
            result.update(failure=failure, changes=[], blocked_operations=sorted(contracts.METHODS),
                          unavailable_operations=sorted(contracts.METHODS))
        return result


def _counts(coverage):
    # Only day counts; Go date arrays are reduced, never forwarded.
    counts = {}
    for key in _COUNT_KEYS:
        if key not in coverage:
            continue
        value = coverage[key]
        if type(value) is int and 0 <= value <= 2**63 - 1:
            counts[key] = value
        elif key in {"presentDays", "missingDays"}:
            if value is None:
                counts[key] = 0  # Go nil slice
            elif isinstance(value, list) and all(
                isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                for day in value
            ):
                try:
                    for day in value:
                        date.fromisoformat(day)
                except ValueError:
                    continue
                counts[key] = len(value)
    return counts


def _coverage(options, resolved, stdin, environ):
    if "store" not in options:
        return {"status": "not_checked"}, 0
    try:
        captured = _Capture()
        argv = [part for key in ("store", "sku", "as-of", "complete-days")
                for part in ("--" + key, options[key])]
        with redirect_stdout(_Sink()), redirect_stderr(_Sink()):
            code = history.run("data coverage", argv, stdin, captured, _Sink(), environ)
        report = json.loads(captured.getvalue())
        status = report.get("status")
        if status not in ("ok", "partial", "no_data"):
            raise ValueError()
        coverage = report.get("coverage")
        if not isinstance(coverage, dict):
            raise ValueError()
        tool = report.get("tool", {})
        schema = tool.get("schemaVersion", tool.get("schema_version")) if isinstance(tool, dict) else None
        if schema is None:
            schema = report.get("schema_version", report.get("schemaVersion"))
        if type(schema) not in (str, int) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}", str(schema)):
            raise ValueError()
        # The validated requested window is authoritative; query/tool payloads
        # may evolve but are never copied into the diagnostic output.
        result = {"status": status, "coverage": _counts(coverage),
                  "schema_version": schema, "window": resolved,
                  "decision_cutoff": {"value": options["as-of"], "source": options["cutoff-source"]}}
        return result, 0 if code == 0 and status == "ok" else 1
    except Exception:
        return {"status": "failed", "window": resolved}, 1


def _paths(*, contracts_only=False):
    installed = runtime_config.managed_root() is not None
    if contracts_only:
        return installed, {}
    return installed, {
        "data_go": runtime_config.data_bin(),
        "ozon_ops": runtime_config.ops_paths()[0],
        "seller": runtime_config.seller_root() / "scripts/run.sh",
    }


def _check(action):
    # Neither child diagnostics nor exception text may escape this projection.
    try:
        with redirect_stdout(_Sink()), redirect_stderr(_Sink()):
            action()
        return {"status": "ok"}
    except Exception:
        return {"status": "failed"}


def _observations_capability():
    if history.probe_observations(candidate=False) is not True:
        raise ValueError("Observations capability not verified")


def _observation_tables(options, resolved, stdin, environ):
    # Probe every supported kind using a concrete bounded scope. Capability
    # discovery alone says nothing about initialized database tables.
    kinds = {}
    windows = {}
    snapshot_window = (window({"as_of": options["as-of"], "days": 8})
                       if not options.get("complete-days-explicit", True) else resolved)
    for kind in ("order", "ads", "stock", "price"):
        observed = snapshot_window if kind in ("stock", "price") else resolved
        windows[kind] = {**observed, "as_of": options["as-of"]}
        argv = ["--store", options["store"], "--kind", kind,
                "--from", observed["from"], "--to", observed["to"],
                "--as-of", options["as-of"], "--limit", "1"]
        if kind != "ads":
            argv += ["--sku", options["sku"]]
        try:
            captured = _Capture()
            with redirect_stdout(_Sink()), redirect_stderr(_Sink()):
                code = history.run("data observations", argv, stdin, captured, _Sink(), environ)
            payload = json.loads(captured.getvalue())
            if (not isinstance(payload, dict)
                    or type(payload.get("version")) is not int or payload["version"] != 2
                    or payload.get("status") not in ("ok", "uninitialized", "not_collected", "empty")
                    or not isinstance(payload.get("items"), list)
                    or len(payload["items"]) > 1
                    or "next_cursor" not in payload
                    or not (payload["next_cursor"] is None or (
                        isinstance(payload["next_cursor"], str) and payload["next_cursor"]))
                    or (payload["status"] != "ok" and (
                        payload["items"] or payload["next_cursor"] is not None))):
                raise ValueError("Invalid observation result")
            # Keep only the protocol state, never rows, cursors or identities.
            kinds[kind] = {"status": payload["status"]}
            if code != 0 and payload["status"] in ("ok", "empty"):
                kinds[kind]["status"] = "failed"
        except Exception:
            kinds[kind] = {"status": "failed"}
    return {"status": "ok" if all(item["status"] in ("ok", "empty")
                                     for item in kinds.values()) else "failed",
            "kinds": kinds, "windows": windows}


def _runtime_check(installed):
    return (_check(lambda: importlib.import_module("release").verify_runtime())
            if installed else {"status": "not_checked"})


def _unchecked_readiness(runtime_check):
    return {"runtime": runtime_check, **{name: {"status": "not_checked"} for name in (
        "profiles", "observations", "seller_dependencies", "ops", "sku_roster", "observation_tables")}}


def _readiness(options, resolved, stdin, environ, installed, runtime_check=None):
    def seller_ready():
        _, python, requirements = seller._paths()
        if installed:
            requirements = Path(__file__).resolve().parent / "deps/seller/requirements.txt"
        seller._ready(python, requirements)

    def roster():
        # Parsing is delegated to the authoritative adapter, not a mere stat.
        skus = history.table_skus(options["store"])
        if options["sku"] not in skus:
            raise ValueError("SKU absent from authoritative roster")

    def ops_ready():
        engine, database = opstasks._paths()
        if not engine.is_file() or not database.is_file():
            raise ValueError("Ops unavailable")
        if "store" in options:
            # Service readiness is current, not a historical task-data query.
            current = _now().astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            opstasks._inspect(engine, database, current)

    if runtime_check is None:
        runtime_check = _runtime_check(installed)
    if runtime_check["status"] == "failed":
        return _unchecked_readiness(runtime_check)
    checks = {
        "runtime": runtime_check,
        "profiles": (_check(lambda: seller._identity({"--store": options["store"]}, environ))
                     if "store" in options else {"status": "not_checked"}),
        "observations": _check(_observations_capability),
        "seller_dependencies": _check(seller_ready),
        "ops": _check(ops_ready),
        "sku_roster": {"status": "not_checked"},
        "observation_tables": {"status": "not_checked"},
    }
    checks["ops"]["database_checked"] = "store" in options and checks["ops"]["status"] == "ok"
    if "store" in options:
        checks["ops"]["time_scope"] = "current"
    if "store" in options:
        checks["sku_roster"] = _check(roster)
        checks["observation_tables"] = _observation_tables(options, resolved, stdin, environ)
    return checks


def run(command, argv, stdin, stdout, stderr, environ):
    try:
        options, resolved = _options(command, argv)
    except Exception:
        stderr.write("Invalid doctor options.\n")
        return 2
    installed, paths = _paths(contracts_only=bool(options.get("contracts")))
    runtime_check = _runtime_check(installed)
    if runtime_check["status"] == "failed":
        result = {"read_only": True, "status": "failed",
                  "mcp": {"status": "not_checked"},
                  "integrations": {name: {"status": "not_checked"} for name in paths},
                  "checks": _unchecked_readiness(runtime_check),
                  "data_coverage": {"status": "not_checked"}}
        if options.get("text"):
            stdout.write("FAILED  runtime verification failed\n")
        else:
            stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
        return 1
    if options.get("contracts"):
        mcp = _mcp(detailed=True, against=options.get("against"))
        failed = mcp["status"] != "ok"
        result = {"read_only": True, "mcp": mcp, "status": "failed" if failed else "ok"}
        if installed:
            result["checks"] = {"runtime": runtime_check}
        stdout.write(lineage.render(mcp) if options.get("text") else json.dumps(result) + "\n")
        return 1 if failed else 0
    mcp = _mcp()
    local = {name: _build(path, name != "ozon_ops") for name, path in paths.items()}
    checks = _readiness(options, resolved, stdin, environ, installed, runtime_check=runtime_check)
    coverage, code = _coverage(options, resolved, stdin, environ)
    result = {"read_only": True, "mcp": mcp, "integrations": local,
              "checks": checks, "data_coverage": coverage}
    infrastructure_failed = (mcp["status"] != "ok"
                             or any(v["status"] != "available" for v in local.values())
                             or any(v["status"] == "failed" for v in checks.values()))
    failed = code != 0 or infrastructure_failed
    result["status"] = ("failed" if infrastructure_failed else
                        coverage["status"] if coverage["status"] in ("partial", "no_data") else
                        "failed" if failed else "ok")
    stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
    return 1 if failed else 0
