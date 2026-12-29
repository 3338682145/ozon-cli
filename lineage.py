"""Reviewed CLI dependencies. Nothing from a candidate can grant API access."""
from __future__ import annotations

import re

import contracts


def _paths(schema, parent=""):
    """Enumerate declared fields, keeping array boundaries in descendant names."""
    if not isinstance(schema, dict):
        return
    for key, child in schema.get("properties", {}).items():
        path = f"{parent}.{key}" if parent else key
        yield path
        yield from _paths(child, path)
    if "items" in schema:
        yield parent + "[]"
        yield from _paths(schema["items"], parent + "[]")


def _strings(values, pattern=None):
    if (not isinstance(values, list) or any(not isinstance(v, str) or not v
            or (pattern and not re.fullmatch(pattern, v)) for v in values)
            or len(values) != len(set(values))):
        raise ValueError("Invalid lineage list")
    return set(values)


def validate(index, methods):
    if set(index) != methods.keys() or set(index) != contracts.METHODS.keys():
        raise ValueError("Operation inventory mismatch")
    ids = set()
    for op, row in index.items():
        baseline = methods[op]
        if (row["path"] != baseline["path"] or row["path"] != contracts.METHODS[op][2]
                or baseline["operation_id"] != op):
            raise ValueError(f"Invalid path or identity for {op}")
        workflows = _strings(row["workflows"], r"WF[0-9]{2}")
        number = row["workflow_api_id"]
        if number is not None:
            if not workflows or not re.fullmatch(r"[0-9]{2}", number) or number in ids:
                raise ValueError(f"Invalid Workflow reference for {op}")
            ids.add(number)
        elif workflows:
            raise ValueError(f"Unnumbered Workflow for {op}")
        unverified = _strings(row["unverified_fields"], r"[a-zA-Z0-9_.*\[\]-]+")
        response = set(_paths(baseline["response_schemas"].get("200")))
        request = set(_paths(baseline["request_schema"])) | {p["name"] for p in baseline["parameters"]}
        if not row["consumers"] or (not response and not unverified):
            raise ValueError(f"Incomplete lineage for {op}")
        seen = set()
        pending = set()
        for reader in row["consumers"]:
            script = reader["script"]
            if not re.fullmatch(r"(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+\.py", script):
                raise ValueError(f"Invalid script for {op}")
            commands = _strings(reader["commands"], r"[a-zA-Z0-9_ .-]+")
            pairs = {(script, cmd) for cmd in commands}
            if not pairs or seen & pairs:
                raise ValueError(f"Missing or duplicate command for {op}")
            seen.update(pairs)
            required = _strings(reader["required_fields"])
            optional = _strings(reader["optional_fields"])
            sent = _strings(reader["request_fields"])
            pending_response = _strings(reader.get("unverified_response_fields", []))
            pending_request = _strings(reader.get("unverified_request_fields", []))
            if pending_response & response or pending_request & request:
                raise ValueError(f"Already declared field marked unverified for {op}")
            pending.update(pending_response | pending_request)
            if required & optional or (required | optional) - response or sent - request:
                raise ValueError(f"Invalid dependency for {op} in {script}")
        if pending != unverified - {"*"}:
            raise ValueError(f"Unverified field mapping mismatch for {op}")


def load(methods=None):
    index = contracts._read("lineage.json")
    validate(index, contracts._baseline() if methods is None else methods)
    return index


def _dependency(change, consumer):
    scope, path = change["scope"], change["field"]
    if scope == "operation" or change["kind"] in {"new_required_params", "unsupported_parameter"}:
        return "operation"
    if scope == "response" and change.get("status_code") != "200":
        return None
    if change["kind"] in {"optional_added", "required_field_added"}:
        side = "response" if scope == "response" else "request"
        fields = consumer.get(f"unverified_{side}_fields", [])
        if any(dep == path or dep.startswith((path + ".", path + "[]")) for dep in fields):
            return "unverified"
        return None
    keys = ("required", "optional") if scope == "response" else ("request",)
    for key in keys:
        for dep in consumer[key + "_fields"]:
            # Deleting an array breaks use of a child. Depending on the array
            # does not establish a dependency on every sibling in its items.
            if not path or dep in (path, path.removesuffix("[]")) or dep.startswith((path + ".", path + "[]")):
                return key
    return None


def impact(report, index):
    """Separate direct field dependencies from strict whole-method blocking."""
    changes, scripts, commands, workflows = [], set(), set(), set()
    blocked, unavailable, review = set(), set(), set()
    errors = {e.get("operation_id") for e in report["errors"]}
    checked = set()
    for item in sorted(report["items"], key=lambda i: i["operation_id"]):
        op = item["operation_id"]
        if op not in index:  # No automatic registration of candidate methods.
            continue
        checked.add(op)
        row = index[op]
        details = item["changes"]
        if op in errors or item["status"] == "incompatible" or any(c["breaking"] for c in details):
            blocked.add(op)
            workflows.update(row["workflows"])
            if not any(c["breaking"] for c in details):
                unavailable.add(op)
        for change in details:
            consumers = []
            for reader in row["consumers"]:
                dependency = _dependency(change, reader)
                if dependency:
                    affected = reader["commands"]
                    if change.get("reason") == "supply_required_set":
                        # Generic reads do not run the dedicated supply guard.
                        affected = [cmd for cmd in affected if cmd == "supply export"]
                        if not affected:
                            continue
                    consumers.append({"script": reader["script"], "commands": affected,
                                      "dependency": dependency})
                    if change["breaking"]:
                        scripts.add(reader["script"])
                        commands.update(affected)
            if change["kind"] in {"optional_added", "required_field_added"} and consumers:
                review.add(op)
                change = {**change, "kind": "previously_unverified_field_added", "review_required": True}
            changes.append({**change, "operation_id": op, "path": row["path"],
                            "workflow_api_id": row["workflow_api_id"],
                            "workflows": row["workflows"], "consumers": consumers})
    unavailable.update(index.keys() - checked)
    blocked.update(unavailable)
    for op in unavailable:
        workflows.update(index[op]["workflows"])
    return {"changes": changes, "blocked_operations": sorted(blocked),
            "unavailable_operations": sorted(unavailable),
            "review_required": bool(review), "review_operations": sorted(review),
            "affected_scripts": sorted(scripts), "affected_commands": sorted(commands),
            "affected_workflows": sorted(workflows),
            "unverified_operations": {op: row["unverified_fields"] for op, row in sorted(index.items())
                                      if row["unverified_fields"]}}


def _type_label(value):
    return " | ".join(value) if isinstance(value, list) else value


def render(report):
    lines = [f'{report["status"].upper()}  checked={report["checked"]}  errors={report["error_count"]}']
    for change in report.get("changes", []):
        level = "BREAKING" if change["breaking"] else "INFO"
        if change.get("review_required"):
            level = "REVIEW"
        refs = " ".join([change["workflow_api_id"] or "", *change["workflows"]]).strip()
        lines.append(f'[{level}] {change["operation_id"]} ({change["path"]}) {refs}'.rstrip())
        scope = change["scope"] + (" " + change["status_code"] if "status_code" in change else "")
        detail = f'  {change["kind"]}  {scope}  {change["field"] or "(root)"}'
        if "before" in change and "after" in change:
            detail += f' ({_type_label(change["before"])} -> {_type_label(change["after"])})'
        lines.append(detail)
        for reader in change["consumers"]:
            lines.append(f'  {reader["script"]} ({reader["dependency"]})  {", ".join(reader["commands"])}')
    for op in report.get("unavailable_operations", []):
        lines.append(f"[UNAVAILABLE] {op}")
    for op in report.get("deprecated_operations", []):
        lines.append(f"[DEPRECATED] {op}")
    if report.get("unverified_operations"):
        count = len(report["unverified_operations"])
        lines.append(f"[UNVERIFIED] {count} operations have fields outside the baseline (see --json)")
    if report.get("failure"):
        lines.append(report["failure"])
    return "\n".join(lines) + "\n"
