"""Parse CLI options and bounded input without dispatching commands."""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 4096
ID_FLAGS = {"--sku": "sku", "--offer": "offer", "--offer-id": "offer", "--product-id": "product_id"}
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
    "--against": "candidate contract snapshot FILE (api check or doctor --contracts; local comparison, no gateway)",
    "--machine": "version 1 structured JSON output; standalone global switch",
}
CREDENTIAL_KEYS = frozenset({
    "authorization", "apikey", "clientid", "clientsecret", "password", "secret", "token",
    "accesstoken", "refreshtoken", "ozonclientid", "ozonapikey",
    "ozonperformanceclientid", "ozonperformanceclientsecret",
})
API_RESERVED = {"--store", "--fields", "--json", "--format", "--body", "--all", "--max-pages", "--apply", "--intent-id", "--against"}
LEGACY_SWITCHES = ("--json", "--full", "--all", "--apply")
RAW_SWITCHES = {*LEGACY_SWITCHES, "--allow-network", "--allow-browser", "--confirm-report-access",
                "--collect", "--contracts", "--text", "--candidate", "--help", "-h"}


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
    for flag in LEGACY_SWITCHES:
        p.add_argument(flag, action="store_true")
    for flag, dest in ID_FLAGS.items():
        p.add_argument(flag, dest=dest, action="append")
    return p


def _is_api_call(argv):
    return any(argv[i:i + 2] == ["api", "call"] for i in range(len(argv) - 1))


def parse_legacy(argv):
    # Separate request fields before argparse; business flag names such as --sku
    # and --limit are request fields in api call, never business options.
    api_call = _is_api_call(argv)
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
            if "=" not in arg and base not in LEGACY_SWITCHES:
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


def _tokens(argv, switches):
    """Yield command words and options with their positions, skipping option values."""
    i = 0
    while i < len(argv):
        token = argv[i]
        yield i, token
        if token.startswith("--") and "=" not in token and token not in switches:
            i += 1
        i += 1


def machine_args(argv):
    """Recognize standalone control tokens, never option values or after --."""
    positions = []
    for i, token in _tokens(argv, RAW_SWITCHES | {"--machine"}):
        if token == "--":
            break
        if token.startswith("--machine="):
            raise UsageError("--machine does not accept a value.")
        if token == "--machine":
            positions.append(i)
    if len(positions) > 1:
        raise UsageError("Repeated --machine is ambiguous.")
    return None if not positions else [arg for i, arg in enumerate(argv) if i != positions[0]]


def resolve_store(store, environ):
    if store is None:
        return None
    try:
        import stores
    except ModuleNotFoundError as exc:
        if exc.name != "stores":
            raise
        return store
    return stores.resolve(store, environ)["store"]


def normalize_stores(argv, environ):
    # Pass only actual control tokens to the alias module. In particular, an
    # api field's string value may itself be '--store' or '--store=alias'.
    try:
        import stores
    except ModuleNotFoundError as exc:
        if exc.name != "stores":
            raise
        return argv, environ
    positions = []
    switches = {"--json", "--all", "--apply"} if _is_api_call(argv) else RAW_SWITCHES
    for i, token in _tokens(argv, switches):
        if token == "--":
            break
        if token == "--store" or token.startswith("--store="):
            positions.append(i)
            if token == "--store" and i + 1 < len(argv):
                positions.append(i + 1)
    selected = [argv[index] for index in positions]
    normalized = stores.normalize(selected, environ)
    if len(normalized) != len(selected):
        raise RuntimeError("Invalid store normalization")
    result = list(argv)
    for index, value in zip(positions, normalized):
        result[index] = value
    return result, environ


def raw_positions(argv):
    # Locate only the command words, without parsing or rewriting module flags.
    # The owning module validates every option, duplicate and source selection.
    positions = []
    for i, token in _tokens(argv, RAW_SWITCHES):
        if not token.startswith("--"):
            positions.append(i)
            if len(positions) == 2 or token == "doctor":
                return positions
    return None


def split_dedicated(argv):
    words, entries = [], []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("--"):
            flag, sep, value = token.partition("=")
            # Preserve v1 switches while probing for a v2 command: they must
            # never consume the following command word or option.
            if flag in LEGACY_SWITCHES:
                entries.append((flag, value if sep else None))
            else:
                if not sep:
                    i += 1
                    value = argv[i] if i < len(argv) else None
                entries.append((flag, value))
        else:
            words.append(token)
        i += 1
    return words, entries


def dedicated_options(command, entries, *, writing, local, diagnostic):
    controls, opts = {}, {}
    reserved = {"store", "apply", "json", "intent_id", "format", "fields", "body", "all", "max_pages", "against"}
    allowed = {"store", "json"}
    if writing:
        allowed.add("apply")
    if local:
        allowed.add("intent_id")
    if diagnostic:
        allowed.add("against")
    for flag, value in entries:
        if not re.fullmatch(r"--[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*", flag):
            raise UsageError("Use --key VALUE options (hyphens, not underscores).")
        key = flag[2:].replace("-", "_")
        if writing and key in {"live", "offer_id"}:
            raise UsageError("Read-only compatibility options cannot be used for writes.")
        if key in reserved:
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
    if command == "promo audit" and (set(opts) != {"action_id"} or
              not isinstance(opts["action_id"], str) or not re.fullmatch("[1-9][0-9]{0,18}", opts["action_id"])):
        raise UsageError("Specify one positive --action-id.")
    if command != "listing validate" and "live" in opts:
        sources = {
            "ads list": "performance", "ads products": "performance", "ads objects": "performance",
            "warehouse list": "seller", "stock warehouse": "seller",
            "promo list": "seller", "promo candidates": "seller", "promo members": "seller",
            "listing status": "seller", "image list": "seller",
        }
        if writing or command not in sources or opts["live"] != sources[command]:
            raise UsageError("The live source does not match this read command.")
        del opts["live"]
    return controls, opts


def listing_input(controls, opts, stdin):
    if (set(controls) - {"json"} or set(opts) - {"draft", "catalog"} or not opts.get("draft")
            or any(not isinstance(v, str) or not v for v in opts.values())
            or opts.get("catalog") == "-"):
        raise UsageError("Use --draft FILE|- [--catalog FILE].")
    draft = _json(_read(opts["draft"], stdin))
    catalog = _json(_read(opts["catalog"], stdin)) if "catalog" in opts else None
    if type(draft) is not dict or ("catalog" in opts and type(catalog) is not dict):
        raise UsageError("Expected JSON objects.")
    return draft, catalog


def output_options(command, ns, stdout):
    if command == "api call" and ("fields" in ns or ns.get("format", "json") != "json"):
        raise UsageError("api call returns one raw JSON page only; --fields and non-JSON formats are not supported; pagination is not followed.")
    fmt = ns.get("format")
    if fmt is not None and fmt not in {"csv", "json", "table"}:
        raise UsageError("--format must be csv, json, or table.")
    if ns.get("json") and fmt not in {None, "json"}:
        raise UsageError("Conflicting output formats.")
    fmt = "json" if ns.get("json") else fmt or ("table" if getattr(stdout, "isatty", lambda: False)() else "json")
    return fmt, _fields(ns.get("fields"))


def _fields(value):
    if value is None:
        return None
    fields = value.split(",")
    if len(fields) > 100 or len(set(fields)) != len(fields) or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", field) for field in fields):
        raise UsageError("Invalid --fields list.")
    return fields


def _date(value):
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.combine(date.fromisoformat(value), datetime.min.time()).replace(tzinfo=timezone.utc)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)", value):
            raise ValueError
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise UsageError("Dates must be ISO dates or UTC ISO timestamps.") from None


def business_options(command, ns, stdin):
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


def api_body(ns, extra, stdin):
    """Check the request before opening a gateway, reading --body only once."""
    if "body" in ns:
        if extra:
            raise UsageError("--body and field arguments cannot be combined.")
        body_params = _json(_read(ns["body"], stdin))
        if not isinstance(body_params, dict):
            raise UsageError("API body must be a JSON object.")
        _no_credentials(body_params)
        return body_params
    for flag in extra[::2]:
        if _sensitive(flag):
            raise UsageError("Credential input is forbidden.")
    return None


def api_params(description, body_params, extra):
    schema = _request_schema(description)
    if body_params is not None:
        _validate(body_params, schema)
        return body_params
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
