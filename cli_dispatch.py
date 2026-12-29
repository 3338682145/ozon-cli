"""Discover commands, route to their owners, and render CLI results."""
from __future__ import annotations

import csv
import importlib
import json
import re
from datetime import datetime, timezone

import cli_args
from cli_args import MAX_TEXT, OPTIONS, UsageError

READ_ALIASES = {
    "price show": "price get", "stock show": "stock get",
    "product show": "product get", "order export": "order list",
    "fbo export": "order list",
}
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


def _optional_modules(names):
    for name in names:
        try:
            yield importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise


def _raw_modules():
    return _optional_modules(("supply", "records", "history", "opstasks", "seller"))


def _dedicated_modules():
    return _optional_modules(("trade", "ads", "listing"))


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
        for module in _dedicated_modules():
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
        for module in _raw_modules():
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


def _help(stdout, as_json, index):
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


def _result(data):
    if (not isinstance(data, dict) or type(data.get("complete")) is not bool
            or not isinstance(data.get("items"), list)
            or not isinstance(data.get("errors"), list)
            or not isinstance(data.get("meta"), dict)):
        raise RuntimeError("Invalid result envelope")


def _registered(argv, stdin, stdout, stderr, environ, index):
    positions = cli_args.raw_positions(argv)
    if positions is None:
        return None
    command = " ".join(argv[i] for i in positions)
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


def _dedicated(argv, stdin, stdout, stderr, environ, index):
    words, entries = cli_args.split_dedicated(argv)
    command = " ".join(words[:2])
    # CLI policy must win over both legacy and dedicated registrations, before
    # store resolution, input reads, Gateway construction, or guard preparation.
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
    controls, opts = cli_args.dedicated_options(
        command, entries, writing=writing, local=local, diagnostic=diagnostic)
    if command == "listing validate":
        from preflight import validate
        draft, catalog = cli_args.listing_input(controls, opts, stdin)
        data = validate(draft, catalog)
        _dump({**data, "command": command}, stdout)
        return 0 if data.get("complete") is True and not data.get("errors") else 1
    store = controls.get("store")
    if not writing and not local:
        store = store if store is not None else environ.get("OZON_DEFAULT_STORE")
    store = cli_args.resolve_store(store, environ)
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


def _legacy(argv, stdin, stdout, stderr, environ, index):
    ns, extra = cli_args.parse_legacy(argv)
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
    fmt, fields = cli_args.output_options(command, ns, stdout)
    store = cli_args.resolve_store(ns.get("store", environ.get("OZON_DEFAULT_STORE")), environ)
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
            body_params = cli_args.api_body(ns, extra, stdin)
    else:
        opts = cli_args.business_options(command, ns, stdin)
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
            params = cli_args.api_params(description, body_params, extra)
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


def dispatch(argv, stdin, stdout, stderr, environ):
    index = _CommandIndex()
    if not argv or argv[0] == "help":
        return _help(stdout, "--json" in argv, index)
    help_requested = "--help" in argv or "-h" in argv
    if not help_requested:
        argv, environ = cli_args.normalize_stores(argv, environ)
    routed = _registered(argv, stdin, stdout, stderr, environ, index)
    if routed is not None:
        return routed
    if help_requested:
        return _help(stdout, "--json" in argv, index)
    routed = _dedicated(argv, stdin, stdout, stderr, environ, index)
    if routed is not None:
        return routed
    return _legacy(argv, stdin, stdout, stderr, environ, index)
