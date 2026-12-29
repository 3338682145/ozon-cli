"""Ozon CLI entry point (Python 3.12+, standard library)."""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 4096
ID_FLAGS = {"--sku": "sku", "--offer": "offer", "--offer-id": "offer", "--product-id": "product_id"}
READ_ALIASES = {
    "price show": "price get", "stock show": "stock get",
    "product show": "product get", "order export": "order list",
    "fbo export": "order list",
}
OPTIONS = {
    "--store": "string", "--fields": "string", "--json": "boolean",
    "--format": "csv|json|table", "--sku": "string (repeatable)",
    "--offer": "string (repeatable)", "--product-id": "string (repeatable)",
    "--input": "CSV/JSON path or -", "--full": "boolean", "--include": "comma-separated strings",
    "--days": "integer 1..366", "--limit": "integer 1..1000", "--from": "ISO date or UTC timestamp",
    "--to": "ISO date or UTC timestamp", "--status": "string", "--scheme": "fbs|fbo",
    "--cursor": "string", "--all": "boolean", "--body": "JSON object file or -",
    "--max-pages": "positive integer page bound (api call requires --all)",
    "--offer-id": "read-only alias for --offer (repeatable)",
    "--live": "explicit read source: seller or performance",
    "--tz": "IANA timezone (default Europe/Moscow)",
    "--complete-days": "integer 1..366; complete calendar days",
    "--as-of": "timezone-aware RFC3339 replay cutoff",
    "--apply": "confirm a dedicated write through stdin (explicit --store required)",
    "--intent-id": "local write intent ID (write status/inspect/resolve)",
    "--against": "candidate contract snapshot FILE (api check only; local comparison, no gateway)",
    "--machine": "version 1 structured JSON output; standalone global switch",
}
CREDENTIAL_KEYS = frozenset({
    "authorization", "apikey", "clientid", "clientsecret", "password", "secret", "token",
    "accesstoken", "refreshtoken", "ozonclientid", "ozonapikey",
    "ozonperformanceclientid", "ozonperformanceclientsecret",
})
API_RESERVED = {"--store", "--fields", "--json", "--format", "--body", "--all", "--max-pages", "--apply", "--intent-id", "--against"}
RAW_SWITCHES = {"--json", "--apply", "--all", "--full", "--allow-network", "--allow-browser",
                "--confirm-report-access", "--collect", "--contracts", "--candidate", "--help", "-h"}


class UsageError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse messages may quote arbitrary input, including secrets.
        raise UsageError("Invalid or inapplicable arguments; see --help.")


def _json(text):
    def pairs(entries):
        out = {}
        for key, value in entries:
            if key in out:
                raise UsageError("Duplicate JSON keys are not allowed.")
            out[key] = value
        return out

    def constant(_):
        raise UsageError("Non-finite JSON numbers are not allowed.")

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, UsageError):
            raise
        raise UsageError("Invalid JSON input.") from None


def _read(path, stdin):
    try:
        if path == "-":
            data = stdin.read(MAX_BYTES + 1)
        else:
            with Path(path).open("rb") as handle:
                data = handle.read(MAX_BYTES + 1)
        if isinstance(data, bytes):
            if len(data) > MAX_BYTES:
                raise UsageError("Input exceeds the 2 MiB limit.")
            data = data.decode("utf-8-sig")
        elif len(data.encode("utf-8")) > MAX_BYTES:
            raise UsageError("Input exceeds the 2 MiB limit.")
        return data.lstrip("\ufeff")
    except (OSError, UnicodeError):
        raise UsageError("Cannot read UTF-8 input.") from None


def _identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise UsageError("Identifiers must be nonempty strings or integers.")
    text = str(value).strip()
    if not text or len(text) > 256 or any(ord(c) < 32 for c in text):
        raise UsageError("Invalid identifier.")
    return text


def _ids(ns, stdin):
    from business import MAX_IDS
    kinds = [key for key in ("sku", "offer", "product_id") if key in ns]
    if len(kinds) > 1 or (kinds and "input" in ns):
        raise UsageError("Use one identifier kind, or --input, not both.")
    rows = []
    if kinds:
        key = kinds[0]
        rows = [{key: _identifier(value)} for value in ns[key]]
    elif "input" in ns:
        text = _read(ns["input"], stdin)
        if text.lstrip().startswith(("[", "{")):
            data = _json(text)
            if not isinstance(data, list):
                raise UsageError("JSON identifier input must be an array of single-key objects.")
            if len(data) > MAX_IDS:
                raise UsageError("Too many identifiers.")
            for row in data:
                if not isinstance(row, dict) or len(row) != 1 or next(iter(row)) not in {"sku", "offer", "product_id"}:
                    raise UsageError("Each input row must contain exactly one sku, offer, or product_id.")
                key, value = next(iter(row.items()))
                rows.append({key: _identifier(value)})
        else:
            try:
                reader = csv.reader(io.StringIO(text), strict=True)
                header = next(reader, None)
                if header is None or len(header) != 1 or header[0].strip() not in {"sku", "offer", "product_id"}:
                    raise UsageError("CSV needs one header: sku, offer, or product_id.")
                key = header[0].strip()
                for row in reader:
                    if len(row) != 1:
                        raise UsageError("Each CSV row must contain exactly one identifier.")
                    rows.append({key: _identifier(row[0])})
                    if len(rows) > MAX_IDS:
                        raise UsageError("Too many identifiers.")
            except csv.Error:
                raise UsageError("Invalid CSV input.") from None
    if not rows or len(rows) > MAX_IDS:
        raise UsageError(f"Supply between 1 and {MAX_IDS} identifiers.")
    if len({next(iter(row)) for row in rows}) != 1:
        raise UsageError("Identifier kinds cannot be mixed.")
    seen = set()
    unique = []
    for row in rows:
        item = next(iter(row.items()))
        if item not in seen:
            seen.add(item)
            unique.append(row)
    return unique


def _parser():
    p = Parser(add_help=False, argument_default=argparse.SUPPRESS, allow_abbrev=False)
    p.add_argument("words", nargs="*")
    for flag in ("--store", "--fields", "--format", "--input", "--include", "--from", "--to", "--status", "--scheme", "--cursor", "--body", "--live", "--tz", "--as-of"):
        p.add_argument(flag)
    p.add_argument("--intent-id")
    for flag in ("--days", "--complete-days", "--limit", "--max-pages"):
        p.add_argument(flag, type=int)
    for flag in ("--json", "--full", "--all", "--apply"):
        p.add_argument(flag, action="store_true")
    for flag, dest in ID_FLAGS.items():
        p.add_argument(flag, dest=dest, action="append")
    return p


PROMO_LEAVE_BLOCKED = (
    "promo leave is blocked: v1 is disabled; v2 supports promo codes only, "
    "and ordinary promotion exit semantics are unresolved. No request was sent."
)
PROMO_PRICE_WARNING = "May change the product card price limit."


# Dedicated modules own validation; these are discovery hints, not a second
# parser or permission registry. Only registered commands are shown below.
COMMAND_USAGE = {
    "warehouse list": "",
    "stock warehouse": "--offer OFFER",
    "promo list": "",
    "promo candidates": "--action-id ID",
    "promo members": "--action-id ID",
    "price set": "--product-id ID --price 100.00 --currency RUB [--old-price 120.00] [--min-price 90.00]",
    "stock set": "--product-id ID --warehouse-id ID --quantity 10",
    "promo join": "--product-id ID --action-id ID --price 100.00 --currency RUB [--stock 10]",
    "promo update": "--product-id ID --action-id ID --price 100.00 --currency RUB [--stock 10]",
    "promo leave": "blocked (not executable)",
    "ads list": "",
    "ads products": "--campaign-id ID",
    "ads objects": "--campaign-id ID",
    "ads create": "--title TITLE --placement PLACEMENT_SEARCH_AND_CATEGORY --strategy TARGET_BIDS --daily-budget 1000",
    "ads add": "--campaign-id ID --sku SKU [--sku SKU] [--bid 10]",
    "ads remove": "--campaign-id ID --sku SKU [--sku SKU]",
    "ads bid": "--campaign-id ID --sku SKU [--sku SKU] --bid 10",
    "ads budget": "--campaign-id ID --daily-budget 1000 OR --weekly-budget 7000 (strategy-dependent)",
    "ads activate": "--campaign-id ID",
    "ads deactivate": "--campaign-id ID",
    "listing status": "--task-id ID",
    "image list": "--offer OFFER",
    "listing create": "--offer OFFER --name NAME --price 100 --currency RUB --category-id ID --type-id ID --weight 100 --width 10 --height 10 --depth 10 --vat 0 --image HTTPS_URL [--image HTTPS_URL] [--attributes-file FILE]",
    "listing update": "--offer OFFER --name NAME --price 100 --currency RUB --category-id ID --type-id ID --weight 100 --width 10 --height 10 --depth 10 --vat 0 --image HTTPS_URL [--image HTTPS_URL] [--attributes-file FILE]",
    "listing archive": "--product-id ID",
    "listing restore": "--product-id ID",
    "image main": "--offer OFFER --image EXISTING_HTTPS_URL",
    "image reorder": "--offer OFFER --image HTTPS_URL [--image HTTPS_URL] (all existing images in desired order)",
    "image replace": "--offer OFFER --image HTTPS_URL [--image HTTPS_URL]",
}


class _CommandIndex:
    """Per-invocation discovery, with lazy service-module registration.

    Names, access and ownership live here; usage remains opaque module text.
    Legacy names deliberately shadow dedicated registrations, never vice versa.
    """

    def __init__(self):
        from business import ALLOWED
        self.allowed = ALLOWED
        self.routes = {}
        self.details = {}
        self.base = []
        self.dedicated = None
        self.raw = None
        for command, flags in ALLOWED.items():
            if command != "promo leave":
                self._add(command, "business", "read", options=sorted(flags))
            self.base.append(command)
        specials = (
            ("api search", "api search QUERY", "legacy-api", "diagnostic", {}),
            ("api describe", "api describe OP", "legacy-api", "diagnostic", {}),
            ("api check", "api check [OP]", "check", "diagnostic", {}),
            (None, "api check [OP] --against FILE", "check", "local-read", {}),
            ("api call", "api call OP", "legacy-api", "read", {"usage": "--store STORE [--body FILE|- OR --field VALUE] [--all --max-pages N]"}),
            ("write status", "write status --intent-id ID --store STORE", "intent", "local-read", {}),
            ("write inspect", "write inspect --intent-id ID --store STORE", "intent", "local-read", {}),
            ("write resolve", "write resolve --intent-id ID --store STORE", "intent", "local-write", {"usage": "human TTY confirmation required; never submits platform writes"}),
            ("doctor", "doctor", "doctor", "diagnostic", {}),
        )
        for command, display, kind, access, detail in specials:
            self._add(command, kind, access, display=display, **detail)
            self.base.append(display)
        self._add("listing validate", "preflight", "local-read", usage="--draft FILE|- [--catalog FILE]")
        self._add("promo audit", "preflight", "read", usage="--store STORE --action-id ID")
        for alias, target in READ_ALIASES.items():
            self._add(alias, "alias", "read", alias_for=target,
                      options=sorted(ALLOWED[target]))
        self._add("promo leave", "blocked", "blocked", status="blocked",
                  usage="blocked (not executable)", reason=PROMO_LEAVE_BLOCKED)

    def _add(self, command, kind, access, *, display=None, owner=None, **detail):
        display = command if display is None else display
        if display in self.details or command is not None and command in self.routes:
            raise RuntimeError("Ambiguous command registration")
        self.details[display] = {"access": access, **detail}
        if command is not None:
            self.routes[command] = {"kind": kind, "owner": owner, "display": display,
                                    "access": access}

    def load_dedicated(self):
        if self.dedicated is not None:
            return
        self.dedicated = []
        seen = set()
        for module in _modules():
            reads, writes = set(module.READS), set(module.WRITES)
            if reads & writes:
                raise RuntimeError("Ambiguous command registration")
            for command in sorted(reads | writes):
                if command in seen:
                    raise RuntimeError("Ambiguous command registration")
                seen.add(command)
                existing = self.routes.get(command)
                if existing is not None:
                    if existing["kind"] not in {"business", "blocked"}:
                        raise RuntimeError("Ambiguous command registration")
                    if existing["kind"] == "blocked" and command not in self.base:
                        self.dedicated.append(command)
                    continue
                writing = command in writes
                usage = ("--store STORE " + COMMAND_USAGE.get(command, "--key VALUE")).strip()
                if writing:
                    usage += " [--apply]"
                detail = {"usage": usage}
                if command in {"promo join", "promo update"}:
                    detail["warning"] = PROMO_PRICE_WARNING
                self._add(command, "dedicated", "write" if writing else "read",
                          owner=module, **detail)
                self.dedicated.append(command)

    def load_raw(self):
        if self.raw is not None:
            return
        self.raw = []
        for module in _command_modules():
            for command, usage in module.COMMANDS.items():
                if command.startswith(("api ", "write ")):
                    raise RuntimeError("Ambiguous command registration")
                self._add(command, "raw", "read", owner=module, usage=usage)
                self.raw.append(command)

    def catalog(self):
        self.load_dedicated()
        self.load_raw()
        import diagnostics
        self.details["doctor"]["usage"] = diagnostics.COMMANDS["doctor"]
        commands = self.base + self.dedicated + self.raw + list(READ_ALIASES)
        if "promo leave" not in commands:
            commands.append("promo leave")
        commands.extend(["listing validate", "promo audit"])
        return commands, {command: self.details[command] for command in commands}


def _help(stdout, as_json, index=None):
    index = _CommandIndex() if index is None else index
    ALLOWED = index.allowed
    commands, details = index.catalog()
    data = {
        "name": "ozon-cli", "entry": "ozon", "python_entry": "python -B cli.py",
        "commands": commands,
        "v2": "Trade, ads and listing commands support dedicated reads and writes. Use --key VALUE; repeated keys become lists. Writes require explicit --store, preview by default; --apply reads human confirmation from stdin. Preview/receipt are always full JSON; unknown/pending/rejected exit nonzero.",
        "options": OPTIONS, "business_options": {key: sorted(value) for key, value in ALLOWED.items()},
        "identifier_input": "Repeat one of --sku/--offer/--product-id, or --input CSV/JSON/-; CSV has one named header; JSON is an array of single-key objects. One identifier kind only; duplicates removed.",
        "store": "--store or explicit OZON_DEFAULT_STORE; a valid matching OZON_CLI_STORE binding is required, not used as a default. Search/describe/check need no store or binding; writes never use a default store.",
        "api": "Read-only approved operations only. api call OP --body FILE|- OR --field VALUE; field types come from describe.request_schema or query parameters; Requests receive operation-specific validation. CLI --store/--fields/--json/--format/--body are reserved; use --body for colliding request names. One raw JSON page by default; --all [--max-pages N] uses approved read-only pagination. api call rejects --fields and explicit non-JSON formats.",
        "machine": "For automation use standalone --machine for a version 1 JSON envelope: exit 0 means complete success, 1 incomplete/runtime failure, 2 usage error (legacy exits 3/4 normalize to 1). Success requires ok=true, complete=true and exit_code=0. A page with a next cursor is incomplete; request the next page explicitly. Write previews are incomplete and issue no confirmation token or intent lock; use the normal human confirmation workflow to apply. Option values are not global switches.",
        "observations": "data observations: --store STORE --kind order|ads|stock|price --from YYYY-MM-DD --to YYYY-MM-DD --as-of RFC3339 [--sku SKU] [--candidate] [--limit 1..500] [--cursor TOKEN]. Go --capabilities reports version 2 and pagination; results carry status, items and next_cursor.",
        "output": "TTY table, otherwise JSON; --json or --format csv/json/table overrides. --fields selects comma-separated dot paths. Diagnostics on stderr. Legacy mode: exit 0 does not guarantee completeness; write previews and historical partial results may exit 0, no_data may exit 4, and incomplete FBO results may exit 3. Other partial/runtime failures exit 1; usage errors exit 2. For automation use --machine and its exit codes and success conditions, not legacy exit 0.",
        "safety": "Read commands never submit writes. api call is approved read-only only: --body and --all cannot authorize mutations. Dedicated writes require explicit --store and matching OZON_CLI_STORE; default is preview with live read checks, not an offline simulation. --apply requires human confirmation on stdin and OZON_LITE_ENABLE_WRITES exactly 1, checked before submission. One submission, no retry; missing/asynchronous/uncertain read-back is not verified success. Do not pass credentials as arguments or body fields. write status/inspect/resolve are local-only, require explicit --store and --intent-id, and need no platform binding; inspect/resolve exit 0 only for complete=true. Resolve requires human TTY confirmation. api check --against FILE compares the candidate contract snapshot FILE against local contracts without a gateway. Examples use synthetic targets; they do not grant authorization.",
        "write_options": "Use --key VALUE; underscores become hyphens in flags. Repetition is accepted only where the business command allows it. Trade targets use --product-id, not --sku. Ads amounts are ordinary currency units (converted internally); TARGET_BIDS uses --daily-budget and manual --bid, automatic strategies use --weekly-budget and reject manual bids. Listing sizes are mm and weight is g; create/update require the full listed fields, not a partial patch. Image URLs must be public HTTPS; image main selects an existing image, reorder supplies the entire existing set, replace supplies the new set.",
        "examples": [
            "ozon api check",
            "ozon api call ProductAPI_GetProductList --store demo --filter '{\"visibility\":\"ALL\"}' --limit 10 --all --max-pages 2",
            "ozon price set --store demo --product-id 7 --price 100.00 --currency RUB",
            "ozon stock set --store demo --product-id 7 --warehouse-id 8 --quantity 10",
            "ozon ads budget --store demo --campaign-id 9 --daily-budget 1000",
            "ozon listing archive --store demo --product-id 7",
            "ozon price set --store demo --product-id 7 --price 100.00 --currency RUB --apply",
            "ozon write status --store demo --intent-id ID",
        ],
    }
    data["command_details"] = details
    if as_json:
        _dump(data, stdout)
    else:
        stdout.write("Ozon CLI\nUsage: ozon COMMAND [OPTIONS]\n   or: python -B cli.py COMMAND [OPTIONS]\n\n")
        for command in data["commands"]:
            detail = details[command]
            stdout.write(f"  [{detail['access']}] {command} {detail.get('usage', '')}".rstrip() + "\n")
            for key in ("reason", "warning"):
                if key in detail:
                    stdout.write("    " + detail[key] + "\n")
        stdout.write("\n")
        for key, value in OPTIONS.items():
            stdout.write(f"  {key:16} {value}\n")
        for key in ("identifier_input", "store", "api", "v2", "write_options", "safety", "machine", "observations", "output"):
            stdout.write("\n" + data[key] + "\n")
        stdout.write("\nExamples (synthetic targets; writes preview unless --apply):\n")
        stdout.write("\n".join("  " + example for example in data["examples"]) + "\n")
    return 0


def _dump(data, stream):
    stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


def _fields(value):
    if value is None:
        return None
    fields = value.split(",")
    if len(fields) > 100 or len(set(fields)) != len(fields) or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", field) for field in fields):
        raise UsageError("Invalid --fields list.")
    return fields


def _path(row, field):
    value = row
    for part in field.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _cell(value, csv_mode=False):
    if value is None:
        return ""
    text = json.dumps(value, ensure_ascii=False, allow_nan=False) if not isinstance(value, str) else value
    text = "".join(c if ord(c) >= 32 and not 127 <= ord(c) <= 159 else " " for c in text)
    if csv_mode and text.lstrip().startswith(("=", "+", "-", "@")):
        text = "'" + text
    return text


def _output(data, fmt, fields, stdout, business=False):
    if business:
        if fields:
            data = {**data, "meta": {**data["meta"], "projected": True}}
        rows = data["items"]
    elif isinstance(data, list):
        rows = data
    elif isinstance(data, dict) and isinstance(data.get("items"), list):
        rows = data["items"]
    else:
        rows = [data]
    rows = [row if isinstance(row, dict) else {"value": row} for row in rows]
    if fields:
        rows = [{field: _path(row, field) for field in fields} for row in rows]
    if fmt == "json":
        if fields:
            data = {**data, "items": rows} if business else rows
        _dump(data, stdout)
        return
    columns = fields or list(dict.fromkeys(key for row in rows for key in row))
    if fmt == "table" and business:
        stdout.write(f"Store: {_cell(data['store'])}  Command: {_cell(data['command'])}\n")
        if not data["complete"] or data["errors"]:
            stdout.write("Partial result; inspect metadata for continuation.\n")
        if data["meta"]:
            stdout.write("Meta: " + _cell(data["meta"]) + "\n")
    if fmt == "csv":
        writer = csv.writer(stdout, lineterminator="\n")
        writer.writerow([_cell(col, True) for col in columns])
        writer.writerows([_cell(row.get(col), True) for col in columns] for row in rows)
    elif columns:
        cells = [[_cell(row.get(col))[:200] for col in columns] for row in rows]
        headers = [_cell(col)[:200] for col in columns]
        widths = [max([len(headers[i])] + [len(row[i]) for row in cells]) for i in range(len(columns))]
        stdout.write("  ".join(col.ljust(width) for col, width in zip(headers, widths)) + "\n")
        for row in cells:
            stdout.write("  ".join(value.ljust(width) for value, width in zip(row, widths)) + "\n")


def _date(value):
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.combine(date.fromisoformat(value), datetime.min.time()).replace(tzinfo=timezone.utc)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)", value):
            raise ValueError
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise UsageError("Dates must be ISO dates or UTC ISO timestamps.") from None


def _business_options(command, ns, stdin):
    from business import ALLOWED
    allowed = ALLOWED[command]
    if command == "order list" and ns.get("live") == "seller" and "as_of" in ns:
        raise UsageError("Live Seller orders do not support --as-of; use Go history replay.")
    if "live" in ns:
        expected = "performance" if command == "ads stats" else "seller"
        if ns["live"] != expected:
            raise UsageError("The live source does not match this read command.")
    supplied = set(ns) - {"store", "fields", "format", "json", "live"}
    id_keys = {"sku", "offer", "product_id", "input"}
    if "ids" in allowed:
        normalized = (supplied - id_keys) | ({"ids"} if supplied & id_keys else set())
    else:
        normalized = (supplied - {"offer"}) | ({"offer_id"} if "offer" in supplied else set())
    if normalized - allowed:
        raise UsageError("Option does not apply to this command.")
    opts = {key: value for key, value in ns.items() if key in allowed and key not in {"ids", "live"}}
    if "ids" in allowed:
        opts["ids"] = _ids(ns, stdin)
    else:
        for key, dest in (("offer", "offer_id"), ("sku", "sku")):
            if key in ns:
                if len(ns[key]) != 1:
                    raise UsageError("List filters require a single identifier per kind.")
                opts[dest] = _identifier(ns[key][0])
    if "include" in opts:
        parts = opts["include"].split(",")
        if len(parts) > 50 or len(set(parts)) != len(parts) or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in parts):
            raise UsageError("Invalid --include list.")
        opts["include"] = parts
    for key, maximum in (("days", 366), ("complete_days", 366), ("limit", 1000)):
        if key in opts and not 1 <= opts[key] <= maximum:
            raise UsageError("Numeric option outside permitted range.")
    if "max_pages" in opts and opts["max_pages"] < 1:
        raise UsageError("--max-pages must be positive.")
    if command in {"order list", "fbo list"} and "max_pages" in opts:
        opts["all"] = True
    if "scheme" in opts and opts["scheme"] not in {"fbs", "fbo"}:
        raise UsageError("--scheme must be fbs or fbo.")
    if "days" in opts and ({"from", "to"} & opts.keys()):
        raise UsageError("--days cannot be combined with --from/--to.")
    dates = {key: _date(opts[key]) for key in ("from", "to") if key in opts}
    if len(dates) == 2 and dates["from"] > dates["to"]:
        raise UsageError("--from must not be after --to.")
    return opts


def _sensitive(key):
    return re.sub(r"[^a-z0-9]", "", key.lower()) in CREDENTIAL_KEYS


def _no_credentials(value, depth=0):
    if depth > 32:
        raise UsageError("JSON nesting exceeds the limit.")
    if isinstance(value, dict):
        for key, child in value.items():
            if _sensitive(key):
                raise UsageError("Credential input is forbidden.")
            _no_credentials(child, depth + 1)
    elif isinstance(value, list):
        from business import MAX_IDS
        if len(value) > MAX_IDS:
            raise UsageError("JSON array exceeds the limit.")
        for child in value:
            _no_credentials(child, depth + 1)


def _request_schema(description):
    if not isinstance(description, dict):
        raise UsageError("Description has no usable request_schema.")
    if "request_schema" in description:
        schema = description["request_schema"]
        if isinstance(schema, dict) and schema.get("type") == "object":
            # Path/query arguments live beside body properties in shared params.
            props = dict(schema.get("properties", {}))
            required = list(schema.get("required", []))
            for parameter in description.get("parameters", []):
                if not isinstance(parameter, dict) or parameter.get("in") not in {"query", "path"}:
                    raise UsageError("Unsupported parameter description.")
                name = parameter.get("name")
                spec = parameter.get("schema", parameter)
                if not isinstance(name, str) or not name or not isinstance(spec, dict):
                    raise UsageError("Invalid parameter description.")
                if name in props and props[name] != spec:
                    raise UsageError("Ambiguous parameter description.")
                props[name] = spec
                if parameter.get("required") and name not in required:
                    required.append(name)
            return {**schema, "properties": props, "required": required} if description.get("parameters") else schema
        if schema is None:
            props, required = {}, []
            parameters = description.get("parameters", [])
            if not isinstance(parameters, list):
                raise UsageError("Invalid parameter description.")
            for parameter in parameters:
                if not isinstance(parameter, dict) or parameter.get("in") not in {"query", "path"}:
                    raise UsageError("Unsupported parameter description.")
                name = parameter.get("name")
                spec = parameter.get("schema", parameter)
                if not isinstance(name, str) or not name or name in props or not isinstance(spec, dict):
                    raise UsageError("Invalid parameter description.")
                props[name] = spec
                if parameter.get("required"):
                    required.append(name)
            return {"type": "object", "properties": props, "required": required}
        raise UsageError("Description has no explicit object request_schema.")
    for key in ("structuredContent", "result"):
        if isinstance(description.get(key), dict):
            return _request_schema(description[key])
    content = description.get("content")
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict) and content[0].get("type") == "text":
        return _request_schema(_json(content[0].get("text", "")))
    raise UsageError("Description has no usable request_schema.")


def _validate(value, schema):
    # Only check the described argument surface here. MCP/Gateway owns schema
    # constraints, nested validation, and operation-specific business rules.
    if not isinstance(value, dict):
        raise UsageError("API body must be a JSON object.")
    props = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(props, dict) or not isinstance(required, list):
        raise UsageError("Invalid request description.")
    if set(value) - props.keys() or set(required) - value.keys():
        raise UsageError("Unknown or missing request fields.")


def _api_params(extra, ns, schema, stdin):
    if "body" in ns:
        if extra:
            raise UsageError("--body and field arguments cannot be combined.")
        params = _json(_read(ns["body"], stdin))
    else:
        params = {}
        props = schema.get("properties", {})
        if not isinstance(props, dict) or len(extra) > 200:
            raise UsageError("Invalid request fields.")
        if len(extra) % 2:
            raise UsageError("API fields require --field VALUE pairs.")
        for index in range(0, len(extra), 2):
            flag, text = extra[index:index + 2]
            if not re.fullmatch(r"--[A-Za-z_][A-Za-z0-9_-]*", flag):
                raise UsageError("API fields require --field VALUE pairs.")
            key = flag[2:]
            if _sensitive(key):
                raise UsageError("Credential input is forbidden.")
            if key in params or key not in props:
                raise UsageError("Duplicate or unknown API field.")
            spec = props[key]
            if not isinstance(spec, dict):
                raise UsageError("Unsupported request field schema.")
            kind = spec.get("type")
            if kind == "string":
                value = text
            elif kind == "integer":
                if not re.fullmatch(r"-?(?:0|[1-9][0-9]*)", text):
                    raise UsageError("Expected an unambiguous integer.")
                try:
                    value = int(text)
                except ValueError:
                    raise UsageError("Integer exceeds resource limits.") from None
            elif kind in {"number", "boolean", "array", "object", "null"}:
                value = _json(text)
            else:
                raise UsageError("Field type is ambiguous or unsupported.")
            params[key] = value
    _no_credentials(params)
    _validate(params, schema)
    return params


def _parse(argv):
    # Separate request fields before argparse; business flag names such as --sku
    # and --limit are request fields in api call, never business options.
    api_call = any(argv[i:i + 2] == ["api", "call"] for i in range(len(argv) - 1))
    known = API_RESERVED if api_call else set(OPTIONS)
    extra, clean, seen = [], [], set()
    i = 0
    while i < len(argv):
        arg = argv[i]
        base = arg.split("=", 1)[0]
        if api_call and arg.startswith("--") and base not in known:
            if "=" in arg or i + 1 >= len(argv):
                raise UsageError("API fields require --field VALUE pairs.")
            extra.extend([arg, argv[i + 1]])
            i += 2
            continue
        if base in known:
            if base in seen and base not in ID_FLAGS:
                raise UsageError("Repeated non-identifier options are ambiguous.")
            seen.add(base)
            clean.append(arg)
            if "=" not in arg and base not in {"--json", "--full", "--all", "--apply"}:
                if i + 1 >= len(argv):
                    raise UsageError("Missing option value.")
                value = argv[i + 1]
                if base == "--store" and value.startswith("-") and not value.startswith("--"):
                    clean[-1] = "--store=" + value
                else:
                    clean.append(value)
                i += 2
                continue
        else:
            clean.append(arg)
        i += 1
    return vars(_parser().parse_intermixed_args(clean)), extra


def _result(data):
    if (not isinstance(data, dict) or type(data.get("complete")) is not bool
            or not isinstance(data.get("items"), list)
            or not isinstance(data.get("errors"), list)
            or not isinstance(data.get("meta"), dict)):
        raise RuntimeError("Invalid result envelope")


def _resolve_store(store, environ):
    if store is None:
        return None
    try:
        import stores
    except ModuleNotFoundError as exc:
        if exc.name != "stores":
            raise
        return store
    return stores.resolve(store, environ)["store"]


def _normalize_stores(argv, environ):
    # Pass only actual control tokens to the alias module. In particular, an
    # api field's string value may itself be '--store' or '--store=alias'.
    try:
        import stores
    except ModuleNotFoundError as exc:
        if exc.name != "stores":
            raise
        return argv, environ
    positions = []
    api_call = any(argv[i:i + 2] == ["api", "call"] for i in range(len(argv) - 1))
    switches = {"--json", "--all", "--apply"} if api_call else RAW_SWITCHES
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == "--":
            break
        if token.startswith("--"):
            flag, sep, _ = token.partition("=")
            if flag == "--store":
                positions.append(i)
                if not sep and i + 1 < len(argv):
                    positions.append(i + 1)
            if not sep and flag not in switches:
                i += 1
        i += 1
    selected = [argv[index] for index in positions]
    normalized = stores.normalize(selected, environ)
    if len(normalized) != len(selected):
        raise RuntimeError("Invalid store normalization")
    result = list(argv)
    for index, value in zip(positions, normalized):
        result[index] = value
    return result, environ


def _command_modules():
    """Raw-argv read integrations publish their own parsing and help contract."""
    import importlib
    for name in ("supply", "records", "history", "opstasks", "seller"):
        try:
            yield importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise


def _registered(argv, stdin, stdout, stderr, environ, index=None):
    # Locate only the command words, without parsing or rewriting module flags.
    # The owning module validates every option, duplicate and source selection.
    positions = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("--"):
            flag, sep, _ = token.partition("=")
            if not sep and flag not in RAW_SWITCHES:
                i += 1
        else:
            positions.append(i)
            if len(positions) == 2 or token == "doctor":
                break
        i += 1
    if len(positions) != 2 and not (len(positions) == 1 and argv[positions[0]] == "doctor"):
        return None
    command = " ".join(argv[i] for i in positions)
    index = _CommandIndex() if index is None else index
    entry = index.routes.get(command)
    # The local block wins even when optional registrations are broken.
    if entry is not None and entry["kind"] == "blocked":
        return None
    if entry and entry["kind"] == "preflight":
        if "--help" not in argv and "-h" not in argv:
            return None
    elif command == "doctor":
        import diagnostics
        module = diagnostics
    else:
        index.load_raw()
        entry = index.routes.get(command)
        if entry is None or entry["kind"] != "raw":
            return None
        index.load_dedicated()
        module = entry["owner"]
    args = [arg for position, arg in enumerate(argv) if position not in positions]
    if "--help" in args or "-h" in args:
        detail = index.details[entry["display"]]
        usage = module.COMMANDS[command] if entry["kind"] == "doctor" else detail["usage"]
        if "--json" in args:
            _dump({"command": command, "usage": usage, "access": detail["access"]}, stdout)
        else:
            stdout.write(f"Usage: ozon {command} {usage}\n")
        return 0
    code = module.run(command, args, stdin, stdout, stderr, environ)
    if type(code) is not int or code not in {0, 1, 2, 3, 4}:
        raise RuntimeError("Invalid command exit code")
    return code


def _modules():
    # Do not import business modules for v1 or generic API calls.
    import importlib
    for name in ("trade", "ads", "listing"):
        try:
            yield importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise


def _v2(argv, stdin, stdout, stderr, environ, index=None):
    words, entries = [], []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("--"):
            flag, sep, value = token.partition("=")
            # Preserve v1 switches while probing for a v2 command: they must
            # never consume the following command word or option.
            if flag in {"--json", "--apply", "--all", "--full"}:
                entries.append((flag, value if sep else None))
            else:
                if not sep:
                    i += 1
                    value = argv[i] if i < len(argv) else None
                entries.append((flag, value))
        else:
            words.append(token)
        i += 1
    command = " ".join(words[:2])
    # CLI policy must win over both legacy and dedicated registrations, before
    # store resolution, input reads, Gateway construction, or guard preparation.
    index = _CommandIndex() if index is None else index
    entry = index.routes.get(command)
    if entry is not None and entry["kind"] == "blocked":
        _dump({"command": command, "status": "blocked", "error": PROMO_LEAVE_BLOCKED}, stdout)
        stderr.write(PROMO_LEAVE_BLOCKED + "\n")
        return 2
    # Legacy commands retain their parser without importing dedicated modules.
    if entry is not None and entry["kind"] in {"business", "alias", "legacy-api"}:
        return None
    if entry is None:
        index.load_dedicated()
        entry = index.routes.get(command)
    if entry is None or entry["kind"] not in {"check", "intent", "dedicated", "preflight"}:
        return None
    diagnostic = entry["kind"] == "check"
    status = command == "write status"
    local_intent = entry["kind"] == "intent" and not status
    local = entry["kind"] == "intent"
    module, writing = entry["owner"], entry["access"] == "write"
    if len(words) != 2 and not (diagnostic and len(words) == 3):
        raise UsageError("Specify a two-word command; api check accepts one optional operation.")
    controls, opts = {}, {}
    reserved = {"store", "apply", "json", "intent_id", "format", "fields", "body", "all", "max_pages", "against"}
    for flag, value in entries:
        if not re.fullmatch(r"--[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*", flag):
            raise UsageError("Use --key VALUE options (hyphens, not underscores).")
        key = flag[2:].replace("-", "_")
        if writing and key in {"live", "offer_id"}:
            raise UsageError("Read-only compatibility options cannot be used for writes.")
        if key in reserved:
            allowed = {"store", "json"} | ({"apply"} if writing else set()) | ({"intent_id"} if local else set()) | ({"against"} if diagnostic else set())
            if key not in allowed or key in controls:
                raise UsageError("Duplicate or inapplicable control option.")
            if key in {"apply", "json"}:
                if value is not None:
                    raise UsageError("Control switches do not accept values.")
                controls[key] = True
            else:
                if value is None or value.startswith("--"):
                    raise UsageError("Missing control option value.")
                if key == "against" and (not value or len(value) > MAX_TEXT or any(ord(c) < 32 for c in value)):
                    raise UsageError("Specify a valid --against file path.")
                controls[key] = value
            continue
        if diagnostic or local or value is None or value.startswith("--"):
            raise UsageError("This command requires --key VALUE pairs.")
        if _sensitive(key) or key in {"stdin", "environ", "gateway", "module", "command"}:
            raise UsageError("Control and credential injection is forbidden.")
        if key in opts:
            opts[key] = opts[key] + [value] if isinstance(opts[key], list) else [opts[key], value]
        else:
            opts[key] = value
    if command == "listing validate":
        from preflight import validate
        if (set(controls) - {"json"} or set(opts) - {"draft", "catalog"} or not opts.get("draft")
                or any(not isinstance(v, str) or not v for v in opts.values())
                or opts.get("catalog") == "-"):
            raise UsageError("Use --draft FILE|- [--catalog FILE].")
        draft = _json(_read(opts["draft"], stdin))
        catalog = _json(_read(opts["catalog"], stdin)) if "catalog" in opts else None
        if type(draft) is not dict or ("catalog" in opts and type(catalog) is not dict):
            raise UsageError("Expected JSON objects.")
        data = validate(draft, catalog)
        _dump({**data, "command": command}, stdout)
        return 0 if data.get("complete") is True and not data.get("errors") else 1
    if command == "promo audit" and (set(opts) != {"action_id"} or
              not isinstance(opts["action_id"], str) or not re.fullmatch("[1-9][0-9]{0,18}", opts["action_id"])):
        raise UsageError("Specify one positive --action-id.")
    if "live" in opts:
        sources = {
            "ads list": "performance", "ads products": "performance", "ads objects": "performance",
            "warehouse list": "seller", "stock warehouse": "seller",
            "promo list": "seller", "promo candidates": "seller", "promo members": "seller",
            "listing status": "seller", "image list": "seller",
        }
        if writing or command not in sources or opts["live"] != sources[command]:
            raise UsageError("The live source does not match this read command.")
        del opts["live"]
    store = controls.get("store")
    if not writing and not local:
        store = store if store is not None else environ.get("OZON_DEFAULT_STORE")
    store = _resolve_store(store, environ)
    if store is not None and (not isinstance(store, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", store)):
        raise UsageError("Invalid store identifier.")
    if not diagnostic:
        if not store:
            raise UsageError("Specify explicit --store for writes/status/inspect/resolve; reads may use OZON_DEFAULT_STORE.")
        # Local intent queries/resolution need no credentials or platform binding.
        if not local and environ.get("OZON_CLI_STORE") != store:
            from machine import report_failure
            report_failure("store_mismatch")
            raise UsageError("A matching OZON_CLI_STORE binding is required.")
    target = words[2] if diagnostic and len(words) == 3 else None
    if target is not None and (not target or len(target) > MAX_TEXT or any(ord(c) < 32 for c in target)):
        raise UsageError("Invalid operation.")
    if local:
        intent_id = controls.get("intent_id")
        if not intent_id or len(intent_id) > MAX_TEXT or any(ord(c) < 32 for c in intent_id):
            raise UsageError("Specify a valid --intent-id.")
        if status:
            from guard import status as query_status
            data = query_status(store, intent_id)
        elif command == "write inspect":
            from guard import inspect_intent
            data = inspect_intent(store, intent_id)
        else:
            if not getattr(stdin, "isatty", lambda: False)():
                raise UsageError("write resolve requires human TTY confirmation on stdin.")
            from guard import resolve_intent
            data = resolve_intent(store, intent_id, stdin)
    elif diagnostic and "against" in controls:
        from contracts import compare_file
        data = compare_file(controls["against"], op=target)
    else:
        from gateway import Gateway
        with Gateway(store) as gateway:
            if diagnostic:
                from contracts import check
                data = check(gateway, target)
            elif command == "promo audit":
                from preflight import audit
                data = audit(gateway, opts)
            elif writing:
                from guard import execute
                if controls.get("apply", False):
                    stderr.write(f"Confirm target: store={store} command={command}\n")
                from machine import ACTIVE
                preview = {"preview_only": True} if ACTIVE.get() and not controls.get("apply", False) else {}
                data = execute(gateway, module, command, opts, store=store,
                               apply=controls.get("apply", False), stdin=stdin, **preview)
            else:
                data = module.read(gateway, command, opts)
    if diagnostic:
        _result(data)
        code = 0 if data["complete"] and not data["errors"] else 1
        if code:
            from machine import report_failure
            report_failure('contract_mismatch')
    elif local_intent:
        if not isinstance(data, dict):
            raise RuntimeError("Invalid local intent result")
        code = 0 if data.get("complete") is True else 1
    elif status and isinstance(data, dict) and data.get("status") in {"resolved_applied", "resolved_not_applied"}:
        # A completed local query is not evidence of platform verification.
        # Keep these states out of the submission receipt whitelist below.
        data = {**data, "complete": True, "platform_verified": False}
        code = 0
    elif writing or status:
        if not isinstance(data, dict) or data.get("status") not in {"preview", "verified", "unknown", "pending", "rejected"}:
            raise RuntimeError("Invalid write receipt")
        code = 0 if data["status"] in {"preview", "verified"} else 1
        if data["status"] == "unknown" and data.get("intent_id"):
            from machine import report_failure
            report_failure("write_unknown")
    else:
        if not isinstance(data, dict):
            raise RuntimeError("Invalid read result")
        code = 1 if data.get("complete") is False or data.get("errors") else 0
    if not diagnostic:
        data = {**data, "store": store, "command": command}
    # Never project confirmation details or receipts, including on a terminal.
    _dump(data, stdout)
    if code:
        if diagnostic:
            stderr.write("api check: contract checks incomplete or failed; inspect JSON errors and metadata.\n")
        else:
            stderr.write("Result is incomplete or unverified; inspect the JSON details.\n")
    return code


def _machine_args(argv):
    """Recognize standalone control tokens, never option values or after --."""
    positions = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == "--":
            break
        if token.startswith("--machine="):
            raise UsageError("--machine does not accept a value.")
        if token == "--machine":
            positions.append(i)
        elif token.startswith("--") and "=" not in token and token not in RAW_SWITCHES:
            i += 1
        i += 1
    if len(positions) > 1:
        raise UsageError("Repeated --machine is ambiguous.")
    return None if not positions else [arg for i, arg in enumerate(argv) if i != positions[0]]


def main(argv=None, *, stdin=None, stdout=None, stderr=None, environ=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    environ = os.environ if environ is None else environ
    try:
        if len(argv) > 20_100 or sum(len(arg) for arg in argv) > MAX_BYTES:
            raise UsageError("Arguments exceed resource limits.")
        try:
            machine_argv = _machine_args(argv)
        except UsageError:
            # The adapter rejects this sentinel before invoking main, keeping
            # malformed machine controls inside the structured usage contract.
            machine_argv = ["--machine"]
        if machine_argv is not None:
            import machine
            code = machine.run(main, machine_argv, stdin, stdout, stderr, environ)
            if type(code) is not int:
                raise RuntimeError("Invalid machine exit code")
            return code
        index = _CommandIndex()
        if not argv or "--help" in argv or "-h" in argv or argv[0] == "help":
            if argv and argv[0] != "help" and ("--help" in argv or "-h" in argv):
                routed = _registered(argv, stdin, stdout, stderr, environ, index)
                if routed is not None:
                    return routed
            return _help(stdout, "--json" in argv, index)
        argv, environ = _normalize_stores(argv, environ)
        routed = _registered(argv, stdin, stdout, stderr, environ, index)
        if routed is not None:
            return routed
        routed = _v2(argv, stdin, stdout, stderr, environ, index)
        if routed is not None:
            return routed
        ns, extra = _parse(argv)
        words = ns.pop("words", [])
        if len(words) < 2:
            raise UsageError("Specify a command; see --help.")
        command = " ".join(words[:2])
        if command == "fbo export":
            if ns.get("scheme", "fbo") != "fbo":
                raise UsageError("fbo export requires --scheme fbo.")
            ns["scheme"] = "fbo"
        entry = index.routes.get(command)
        if entry is not None and entry["kind"] == "alias":
            command = index.details[entry["display"]]["alias_for"]
            entry = index.routes[command]
        is_api = entry is not None and entry["kind"] == "legacy-api"
        if not is_api and (entry is None or entry["kind"] != "business" or len(words) != 2):
            raise UsageError("Unknown command; see --help.")
        if is_api and len(words) != 3:
            raise UsageError("API commands require exactly one query or operation argument.")
        if command == "api call" and ("fields" in ns or ns.get("format", "json") != "json"):
            raise UsageError("api call returns one raw JSON page only; --fields and non-JSON formats are not supported; pagination is not followed.")
        fmt = ns.get("format")
        if fmt is not None and fmt not in {"csv", "json", "table"}:
            raise UsageError("--format must be csv, json, or table.")
        if ns.get("json") and fmt not in {None, "json"}:
            raise UsageError("Conflicting output formats.")
        fmt = "json" if ns.get("json") else fmt or ("table" if getattr(stdout, "isatty", lambda: False)() else "json")
        fields = _fields(ns.get("fields"))
        store = _resolve_store(ns.get("store", environ.get("OZON_DEFAULT_STORE")), environ)
        if store is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", store):
            raise UsageError("Invalid store identifier.")
        if command not in {"api search", "api describe"}:
            if not store:
                raise UsageError("Specify --store or OZON_DEFAULT_STORE.")
            binding = environ.get("OZON_CLI_STORE")
            if not isinstance(binding, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", binding):
                raise UsageError("A valid OZON_CLI_STORE binding matching the selected store is required.")
            if store != binding:
                from machine import report_failure
                report_failure("store_mismatch")
                raise UsageError("Store does not match the OZON_CLI_STORE environment binding.")
        if is_api:
            allowed = {"store", "fields", "format", "json"} | ({"body", "all", "max_pages"} if command == "api call" else set())
            if "max_pages" in ns and (not ns.get("all") or ns["max_pages"] < 1):
                raise UsageError("--max-pages requires --all and a positive integer.")
            if set(ns) - allowed:
                raise UsageError("Option does not apply to this API command.")
            target = words[2]
            if not target or len(target) > MAX_TEXT or any(ord(c) < 32 for c in target):
                raise UsageError("Invalid query or operation.")
            if command == "api call":
                from gateway import approved
                if not approved(target):
                    raise UsageError("Operation is not approved for read-only access.")
            body_params = None
            if command == "api call":
                if "body" in ns:
                    if extra:
                        raise UsageError("--body and field arguments cannot be combined.")
                    body_params = _json(_read(ns["body"], stdin))
                    if not isinstance(body_params, dict):
                        raise UsageError("API body must be a JSON object.")
                    _no_credentials(body_params)
                for flag in extra[::2]:
                    if _sensitive(flag):
                        raise UsageError("Credential input is forbidden.")
            opts = None
        else:
            opts = _business_options(command, ns, stdin)
        from gateway import Gateway
        with Gateway(store) as gateway:
            if command == "api search":
                data = gateway.search(target)
            elif command == "api describe":
                data = gateway.describe(target)
            elif command == "api call":
                # Generic calls deliberately preserve the raw JSON page.
                fmt, fields = "json", None
                description = gateway.describe(target)
                from contracts import require
                require(target, description)
                schema = _request_schema(description)
                if body_params is not None:
                    _validate(body_params, schema)
                    params = body_params
                else:
                    params = _api_params(extra, ns, schema, stdin)
                if ns.get("all"):
                    from paging import fetch
                    data = fetch(gateway, target, params, max_pages=ns.get("max_pages", 20))
                    _result(data)
                else:
                    data = gateway.call(target, params)
                    stderr.write("api call: raw single-page response; pagination is not followed.\n")
                if not isinstance(data, dict):
                    raise RuntimeError("Invalid gateway response")
            else:
                from business import run
                data = run(gateway, command, opts)
                if (not isinstance(data, dict) or not isinstance(data.get("items"), list)
                        or type(data.get("complete")) is not bool
                        or not isinstance(data.get("errors"), list)
                        or not all(isinstance(error, str) for error in data["errors"])
                        or not isinstance(data.get("meta"), dict)):
                    raise RuntimeError("Invalid business response")
                data = {**data, "store": store, "command": command}
        if not is_api and command in {"order list", "ads stats", "stock get", "price get"}:
            data = {**data, "capturedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")}
            # Completion describes the requested query, not full-window coverage.
            # A resumed or filtered query must not become a full snapshot.
            if command == "order list" and {"sku", "offer_id", "cursor", "status"} & opts.keys():
                data = {**data, "meta": {**data["meta"], "projected": True}}
        _output(data, fmt, fields, stdout, business=not is_api)
        if (not is_api or ns.get("all")) and (not data["complete"] or data["errors"]):
            stderr.write("Partial result: incomplete or failed items; available results retained.\n")
            return 1
        return 0
    except UsageError as exc:
        stderr.write(str(exc) + "\n")
        return 2
    except ValueError:
        stderr.write("Invalid request parameters; no complete result is available.\n")
        return 2
    except (BrokenPipeError, KeyboardInterrupt):
        return 1
    except Exception:
        stderr.write("Request failed safely; no complete result is available.\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
