"""Read-only Go replay adapter; no Seller credentials or live Seller calls."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

_HELP = "--live ozondata --store STORE --sku SKU --as-of RFC3339 [--from DATE --to DATE | --days N | --complete-days N] [--tz ZONE]"
COMMANDS = {
    "ops history": _HELP,
    "ops daily": _HELP + " [--include history,ops_metrics,keywords]",
    "ops weekly": _HELP + " [--include history,ops_metrics,keywords]",
    "ops review": "--store STORE [--sku SKU] [--as-of RFC3339] [--days N | --complete-days N]",
    **{f"data {name}": "--store STORE --sku SKU [--as-of RFC3339] [--days N | --complete-days N]"
       for name in ("sku", "stock", "price", "coverage", "health")},
}
for _command in ("ops daily", "ops weekly"):
    COMMANDS[_command] = "--store STORE [--sku SKU] [--as-of RFC3339] [--from DATE --to DATE | --days N | --complete-days N] [--tz ZONE] [--include history,ops_metrics,keywords]"
COMMANDS["data health"] = "[--store STORE --sku SKU]"
COMMANDS["data observations"] = "--store STORE --kind order|ads|stock|price --from YYYY-MM-DD --to YYYY-MM-DD --as-of RFC3339 [--sku SKU] [--candidate] [--limit 1..500] [--cursor TOKEN] (pagination object with limit/cursor; otherwise all pages as array)"


def _sku_table(module):
    root = Path(module).resolve().parent
    installed = root.parent.name == "releases" or (root / "release.json").exists()
    return (root / "deps/ops/operations/sku.md" if installed else
            Path.home() / "Workspace/OzonOps/operations/sku.md")


SKU_TABLE = _sku_table(__file__)
BINARY = Path.home() / "work/ozon-runtime/data/bin/ozondata"
CANDIDATE_BINARY = Path.home() / "Data/ozon-replay/cli-candidate/bin/ozondata"
MAX_OUTPUT = 4 * 1024 * 1024
MAX_OBSERVATION_OUTPUT = 16 * 1024 * 1024
MAX_OBSERVATION_PAGES = 1000
MAX_OBSERVATION_ROWS = 100000
MAX_CURSOR = 4096
REPORT_FIELDS = (
    "tool", "query", "status", "identity", "coverage", "daily", "windows",
    "inventory", "packReconciliation", "content", "keywords", "ads",
    "captureEvents", "gaps", "sources", "notes", "unavailable", "conflicts", "anomalies",
)
COMMON_FIELDS = ("tool", "query", "status", "identity", "coverage", "gaps", "sources", "notes", "unavailable", "conflicts", "anomalies")
METRIC_FIELDS = ("daily", "windows", "inventory", "packReconciliation", "ads")


class HistoryError(ValueError):
    """Safe message and source-assigned machine v1 code; never child output."""

    def __init__(self, message, code="history_query_failed"):
        super().__init__(message)
        self.code = code


def _signal(stderr, code):
    # Invocation-local capability supplied by machine's capture, not global state.
    record = getattr(stderr, "record_history_error", None)
    if record is not None:
        record(code)


LEGACY_ROSTER_SHA256 = "f0500be4a584f5d2c9bff9776b47a6f2597cbf9bdb18767be0a99b7460e9abd3"


class Roster(list):
    """List-compatible diagnostics API, with metadata from the same file read."""

    def __init__(self, rows, metadata):
        super().__init__(sku for sku, _ in rows)
        self.offers = dict(rows)
        self.metadata = metadata


def _identity_text(store, rows):
    return store + "\n" + "".join(sku + " " + offer + "\n" for sku, offer in sorted(rows))


def _roster_digest(store, rows, version, effective):
    # Canonical identity is lexicographically sorted; notes and row order are not identity.
    text = "SKU-ROSTER v1\n" + version + "\n" + effective + "\n" + str(len(rows)) + "\n"
    return hashlib.sha256((text + _identity_text(store, rows)).encode("utf-8")).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def table_skus(store, *, preview=None):
    """Read once. preview=(version, UTC effective time) suggests, never confirms."""
    try:
        with SKU_TABLE.open(encoding="utf-8") as source:
            text = source.read(65537)
    except (OSError, UnicodeError):
        raise HistoryError("Authoritative SKU table unavailable.", "history_unavailable") from None
    if len(text) > 65536:
        raise HistoryError("Authoritative SKU table exceeds limit.", "history_output_limit")
    lines = text.splitlines()
    preamble = []
    for line in lines:
        if re.match(r"^##(?:\s|$)", line):
            break
        preamble.append(line)
    shops = [match.group(1) for line in preamble
             if (match := re.match(r"^店铺\s+`([^`]+)`(?=$|[\s，,。；;·])", line))]
    if shops != [store] or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", store):
        raise HistoryError("Authoritative SKU table store mismatch.", "history_query_failed")
    header = "| SKU · offer_id | 当前工作方向 | 复查重点及缺口 |"
    headers = [i for i, line in enumerate(lines) if line.strip() == header]
    if len(headers) != 1:
        raise HistoryError("Invalid authoritative SKU table header.", "history_query_failed")
    index = headers[0] + 1
    if index >= len(lines) or not re.fullmatch(r"\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|", lines[index].strip()):
        raise HistoryError("Invalid authoritative SKU table separator.", "history_query_failed")
    rows = []
    for line in lines[index + 1:]:
        if not line.strip().startswith("|"):
            break
        cells = line.strip().split("|")
        if len(cells) != 5 or cells[0] or cells[-1]:
            raise HistoryError("Invalid authoritative SKU table row.", "history_query_failed")
        match = re.fullmatch(r".+?\s+([0-9]{1,30})\s+·\s+([^\s|]+)", cells[1].strip())
        if not match or not cells[2].strip() or not cells[3].strip():
            raise HistoryError("Invalid authoritative SKU identity or review evidence.", "history_query_failed")
        sku, offer = match.groups()
        if (len(sku) > 1 and sku.startswith("0")) or any(ord(c) < 32 or ord(c) == 127 for c in offer):
            raise HistoryError("Invalid authoritative SKU identity or review evidence.")
        rows.append((sku, offer))
    if (not rows or len({sku for sku, _ in rows}) != len(rows)
            or len({offer for _, offer in rows}) != len(rows)):
        raise HistoryError("Authoritative SKU table requires unique identities.", "history_query_failed")
    # A resumed identity table after a blank/non-table line is a broken roster,
    # but headings and unrelated markdown tables after the roster remain legal.
    tail = lines[index + 1 + len(rows):]
    for line in tail:
        if re.match(r"^#{1,6}(?:\s|$)", line):
            break
        first = line.strip().lstrip("|").split("|", 1)[0].strip()
        if re.fullmatch(r".+?\s+[0-9]{1,30}\s+·\s+[^\s|]+", first):
            raise HistoryError("Discontinuous authoritative SKU table.", "history_query_failed")
    declarations = [line for line in lines
                    if line.lstrip().startswith(("SKU-", "ROSTER"))
                    or re.match(r"^(?:store|version|effective|count|sha256|confirmed)=", line)]
    pattern = (r"SKU-ROSTER v1 store=([A-Za-z0-9_-]{1,64}) version=([A-Za-z0-9_.-]{1,64}) "
               r"effective=([0-9T:Z.-]+) count=([1-9][0-9]*) sha256=([0-9a-f]{64}) confirmed=yes")
    metadata = None
    if declarations:
        match = re.fullmatch(pattern, declarations[0]) if len(declarations) == 1 else None
        if not match:
            raise HistoryError("Invalid or repeated roster confirmation.", "history_query_failed")
        declared_store, version, effective, count, digest = match.groups()
        _roster_metadata(version, effective)
        if (declared_store != store or count != str(len(rows))
                or digest != _roster_digest(store, rows, version, effective)):
            raise HistoryError("Roster confirmation does not match identities or metadata.", "history_query_failed")
        metadata = {"version": version, "effective_utc": effective, "sha256": digest,
                    "status": "confirmed", "count": len(rows)}
    if preview is not None:
        version, effective = preview
        _roster_metadata(version, effective)
        digest = _roster_digest(store, rows, version, effective)
        # The caller already supplied store; do not disclose SKU/offer or notes.
        return (f"SKU-ROSTER v1 store={store} version={version} effective={effective} "
                f"count={len(rows)} sha256={digest} confirmed=no")
    if metadata is None:
        digest = hashlib.sha256(_identity_text(store, rows).encode("utf-8")).hexdigest()
        if digest != LEGACY_ROSTER_SHA256:
            raise HistoryError("Roster requires explicit confirmation.", "history_query_failed")
        metadata = {"version": None, "effective_utc": None, "sha256": digest,
                    "status": "legacy_unconfirmed", "count": len(rows),
                    "historical_uncertainty": True}
    if metadata["effective_utc"] is not None and _instant(metadata["effective_utc"]) > _now():
        raise HistoryError("Roster confirmation is not yet effective.", "history_query_failed")
    return Roster(rows, metadata)


def _roster_metadata(version, effective):
    if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", version)
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", effective)):
        raise HistoryError("Invalid roster version or UTC effective time.", "history_query_failed")
    try:
        _instant(effective)
    except HistoryError:
        raise HistoryError("Invalid roster UTC effective time.", "history_query_failed") from None


def _instant(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})", value
    ):
        raise HistoryError("as-of must be a timezone-aware RFC3339 timestamp.")
    if (int(value[11:13]) > 23 or int(value[14:16]) > 59 or int(value[17:19]) > 59
            or (value[-1] not in "Zz" and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59))):
        raise HistoryError("Invalid timestamp.")
    fraction = re.search(r"\.([0-9]+)", value)
    if fraction and any(c != "0" for c in fraction.group(1)[6:]):
        raise HistoryError("Timestamp precision cannot be represented losslessly.")
    try:
        return datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    except ValueError:
        raise HistoryError("Invalid timestamp.") from None


def _cutoff(value):
    instant = _instant(value)
    fraction = re.search(r"\.([0-9]+)", value)
    if fraction and any(c != "0" for c in fraction.group(1)[3:]):
        raise HistoryError("Go cutoff requires losslessly representable millisecond precision.")
    return instant


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise HistoryError("Dates must use YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HistoryError("Invalid calendar date.") from None


def parse_options(command, argv):
    try:
        return _parse_options(command, argv)
    except HistoryError as exc:
        # This is the request-validation boundary, not diagnostic-text inference.
        raise HistoryError(exc.args[0], "usage_error") from None


def _parse_options(command, argv):
    if command not in COMMANDS:
        raise HistoryError("Unknown history command.")
    allowed = {"live", "store", "sku", "from", "to", "days", "complete-days", "as-of", "tz"}
    observations = command == "data observations"
    if observations:
        allowed = {"store", "kind", "from", "to", "as-of", "sku", "candidate", "limit", "cursor"}
    if command in ("ops daily", "ops weekly", "ops review"):
        allowed.add("include")
    options = {}
    i = 0
    while i < len(argv):
        token = argv[i]
        if not isinstance(token, str) or not token.startswith("--"):
            raise HistoryError("Expected named options.")
        key, sep, value = token[2:].partition("=")
        if key not in allowed or key in options:
            raise HistoryError("Unknown or repeated option.")
        if observations and key == "candidate":
            if sep:
                raise HistoryError("Candidate is a standalone flag.")
            options[key] = True
            i += 1
            continue
        if not sep:
            i += 1
            if i >= len(argv) or argv[i].startswith("--"):
                raise HistoryError("Option requires a value.")
            value = argv[i]
        if not value or any(ord(c) < 32 for c in value):
            raise HistoryError("Empty or invalid option value.")
        options[key] = value
        i += 1
    if observations:
        if not all(key in options for key in ("store", "kind", "from", "to", "as-of")):
            raise HistoryError("Observations require store, kind, dates and as-of.")
        if options["kind"] not in ("order", "ads", "stock", "price"):
            raise HistoryError("Unsupported observation kind.")
        if options["kind"] == "ads" and "sku" in options:
            raise HistoryError("Ads observations do not accept SKU.")
        if len(options["store"]) > 200 or ("sku" in options and not re.fullmatch(r"[0-9]{1,30}", options["sku"])):
            raise HistoryError("Invalid store or SKU.")
        if "limit" in options and (not re.fullmatch(r"[1-9][0-9]{0,2}", options["limit"]) or int(options["limit"]) > 500):
            raise HistoryError("Observation limit must be 1..500.")
        if "cursor" in options:
            _validate_cursor(options["cursor"])
        _cutoff(options["as-of"])
        if _date(options["from"]) > _date(options["to"]):
            raise HistoryError("Date window is reversed.")
        return options, []
    if command == "data health" and not options:
        return options, []
    if "live" in options and options["live"] != "ozondata":
        raise HistoryError("Only the ozondata adapter is supported.")
    if command == "ops history" and "live" not in options:
        raise HistoryError("History requires explicit --live ozondata.")
    if (command == "ops history" or "live" in options) and "as-of" not in options:
        raise HistoryError("Explicit replay requires --as-of.")
    if "store" not in options or ("sku" not in options and command not in ("ops daily", "ops weekly", "ops review")):
        raise HistoryError("Require --store and --sku (or an authoritative operations table).")
    if len(options["store"]) > 200 or ("sku" in options and not re.fullmatch(r"[0-9]{1,30}", options["sku"])):
        raise HistoryError("Invalid store or SKU.")
    if "as-of" not in options:
        options["as-of"] = _now().isoformat(timespec="milliseconds").replace("+00:00", "Z")
        options["cutoff-source"] = "decision_time"
    else:
        options["cutoff-source"] = "explicit"
    _cutoff(options["as-of"])
    explicit = "from" in options or "to" in options
    if explicit:
        if not all(k in options for k in ("from", "to")) or any(k in options for k in ("days", "complete-days")):
            raise HistoryError("Use a date pair or one relative window, not both.")
        if _date(options["from"]) > _date(options["to"]):
            raise HistoryError("Date window is reversed.")
    if "days" in options and "complete-days" in options:
        raise HistoryError("Relative windows cannot be mixed.")
    for key in ("days", "complete-days"):
        if key in options and (not re.fullmatch(r"[1-9][0-9]{0,2}", options[key]) or int(options[key]) > 366):
            raise HistoryError("Window must contain 1..366 days.")
    if not explicit and not any(k in options for k in ("days", "complete-days")):
        options["complete-days"] = "7" if command in ("ops weekly", "ops review", "ops history") else "1"
    include = options.get("include", "ops_metrics").split(",")
    if len(include) != len(set(include)) or not set(include) <= {"history", "ops_metrics", "keywords"}:
        raise HistoryError("Invalid include subset.")
    return options, include


def resolve_window(options):
    # Shared implementation is also used by the other read-only modules.
    try:
        from windows import window
    except ImportError:
        raise HistoryError("Shared date-window support is unavailable.", "history_unavailable") from None
    try:
        resolved = window({key.replace("-", "_"): options[key] for key in
                           ("days", "complete-days", "from", "to", "tz", "as-of") if key in options})
        start, end = _date(resolved["from"]), _date(resolved["to"])
        if start > end or (end - start).days >= 366:
            raise HistoryError("Window must contain 1..366 days.")
        return resolved
    except (ValueError, TypeError, KeyError):
        raise HistoryError("Invalid history window or replay cutoff.", "usage_error") from None


def _decode(data):
    def pairs(entries):
        result = {}
        for key, value in entries:
            if key in result:
                raise HistoryError("Duplicate keys in replay response.")
            result[key] = value
        return result

    def constant(_):
        raise HistoryError("Invalid numeric value in replay response.")

    try:
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError):
        raise HistoryError("Invalid replay JSON response.") from None


def _legacy_observation_oversize(diagnostic):
    """Old Go has only invalid_request + fixed message, not a dedicated code.

    Match the entire old stderr JSON contract only for a failed observations
    query. Changed wording cannot be recognized; never infer from other errors.
    """
    if not isinstance(diagnostic, (bytes, str)) or len(diagnostic) > MAX_OUTPUT:
        return False
    try:
        return _decode(diagnostic) == {"status": "error", "error": {
            "code": "invalid_request", "message": "single observation exceeds 4MiB page capacity"}}
    except HistoryError:
        return False


def _go_process(arguments, candidate=False):
    """Fixed trusted executable and data root; no inherited process environment."""
    binary = CANDIDATE_BINARY if candidate else BINARY
    observations = arguments[0] == "observations"
    args = [str(binary)] + arguments
    try:
        result = subprocess.run(args, input=b"", stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE if observations else subprocess.DEVNULL,
                                timeout=30, check=False,
                                env={"OZON_DATA_HOME": str(CANDIDATE_BINARY.parent.parent if candidate else
                                                          Path.home() / "Data/Ozon/databases/ozondata")})
    except subprocess.TimeoutExpired:
        raise HistoryError("Go read-only query timed out.", "history_timeout") from None
    except (OSError, subprocess.SubprocessError):
        raise HistoryError("Go read-only executable unavailable.", "history_unavailable") from None
    if (result.returncode != 0 and observations
            and arguments != ["observations", "--capabilities"]
            and _legacy_observation_oversize(result.stderr)):
        raise HistoryError("Replay response missing or exceeds limit.", "history_output_limit")
    if result.returncode not in (0, 4):
        if observations:
            if arguments == ["observations", "--capabilities"]:
                raise HistoryError("Go observations v2 pagination capability required (no fallback).", "history_unsupported")
            probe_observations(candidate=candidate)
            raise HistoryError("Go observations v2 query failed (no fallback).")
        raise HistoryError("Go read-only query failed; required command must be supported (no fallback).", "history_unsupported")
    if not result.stdout or len(result.stdout) > MAX_OUTPUT:
        raise HistoryError("Replay response missing or exceeds limit.", "history_output_limit")
    return result


def probe_observations(candidate=False):
    """Doctor capability check only; does not infer table readiness from capabilities."""
    result = _go_process(["observations", "--capabilities"], candidate=candidate)
    payload = _decode(result.stdout)
    if (result.returncode != 0 or not isinstance(payload, dict)
            or type(payload.get("version")) is not int or payload["version"] != 2
            or payload.get("pagination") is not True):
        raise HistoryError("Go observations v2 pagination capability required (no fallback).", "history_unsupported")
    return True


def _validate_cursor(cursor):
    if (not isinstance(cursor, str) or not cursor.strip() or len(cursor) > MAX_CURSOR
            or any(ord(c) < 33 or ord(c) == 127 for c in cursor)):
        raise HistoryError("Invalid observation cursor.")


def _observation_page(result, options, limit, seen):
    page = _decode(result.stdout)
    if (not isinstance(page, dict) or type(page.get("version")) is not int
            or page["version"] != 2):
        raise HistoryError("Go observations v2 response required (no fallback).", "history_unsupported")
    if not {"status", "items", "next_cursor"} <= page.keys():
        raise HistoryError("Incomplete observation pagination state.")
    status, rows, cursor = page["status"], page["items"], page["next_cursor"]
    if not isinstance(status, str) or status not in ("ok", "uninitialized", "not_collected", "empty"):
        raise HistoryError("Invalid observation status.")
    if not isinstance(rows, list) or len(rows) > limit:
        raise HistoryError("Observation page exceeds limit or has invalid items.", "history_output_limit")
    if cursor is not None:
        _validate_cursor(cursor)
    if status != "ok" and (rows or cursor is not None):
        raise HistoryError("Observation status conflicts with pagination state.")
    if status == "ok" and not rows:
        raise HistoryError("Successful observation page must contain evidence.")
    if result.returncode != 0 and not (result.returncode == 4 and status in ("uninitialized", "not_collected")):
        raise HistoryError("Observation status and exit code disagree.")
    _validate_observation_rows(rows, options, seen)
    return page


def fetch_observations(options, argv):
    """Explicit pagination passes through v2; legacy entry collects bounded pages."""
    _cutoff(options["as-of"])
    resolve_window(options)
    explicit = "limit" in options or "cursor" in options
    limit = int(options.get("limit", "500"))
    base = ["observations"]
    for key in ("store", "kind", "from", "to", "as-of", "sku"):
        if key in options:
            base.extend(["--" + key, options[key]])
    base.extend(["--limit", str(limit)])
    cursor = options.get("cursor")
    cursors = {cursor} if cursor else set()
    rows, seen, total_bytes = [], set(), 0
    for index in range(MAX_OBSERVATION_PAGES):
        args = base + (["--cursor", cursor] if cursor else [])
        result = _go_process(args, candidate=options.get("candidate", False))
        total_bytes += len(result.stdout)
        if total_bytes > MAX_OBSERVATION_OUTPUT:
            raise HistoryError("Observation aggregate exceeds 16 MiB limit; use --limit/--cursor pagination.", "history_output_limit")
        page = _observation_page(result, options, limit, seen)
        following = page["next_cursor"]
        if following is not None and following in cursors:
            raise HistoryError("Observation pagination cursor loop.")
        if explicit:
            return result.stdout.decode("utf-8")
        if page["status"] in ("uninitialized", "not_collected"):
            raise HistoryError("Observation evidence unavailable: " + page["status"] + ".", "history_" + page["status"])
        if index and page["status"] == "empty":
            raise HistoryError("Observation pagination unexpectedly became empty.")
        rows.extend(page["items"])
        if len(rows) > MAX_OBSERVATION_ROWS:
            raise HistoryError("Observation aggregate exceeds row limit; use --limit/--cursor pagination.", "history_output_limit")
        if following is None:
            output = json.dumps(rows, ensure_ascii=False, allow_nan=False)
            if len(output.encode("utf-8")) > MAX_OBSERVATION_OUTPUT:
                raise HistoryError("Observation aggregate exceeds 16 MiB limit; use --limit/--cursor pagination.", "history_output_limit")
            return output
        cursors.add(following)
        cursor = following
    raise HistoryError("Observation aggregate exceeds page limit; use --limit/--cursor pagination.", "history_output_limit")


def _validate_observation_rows(rows, options, seen=None):
    """Validate the flat observations contract without rewriting source evidence."""
    cutoff = _cutoff(options["as-of"])
    start, end = _date(options["from"]), _date(options["to"])
    if seen is None:
        seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise HistoryError("Observation rows must be objects.")
        if any(value is not None and not isinstance(value, str) for value in row.values()):
            raise HistoryError("Observation column values must be strings or null.")
        if row.get("store") != options["store"] or row.get("kind") != options["kind"]:
            raise HistoryError("Observation scope does not match requested store and kind.")
        day = row.get("day")
        if day is None:
            if "day" not in row or row["kind"] != "order" or row.get("scheme") != "fbs":
                raise HistoryError("Observation day is required except for FBS processing evidence.")
            day = row.get("processing_day")
        if not start <= _date(day) <= end:
            raise HistoryError("Observation date is outside the requested window.")
        stamp = row.get("observed_at")
        if not isinstance(stamp, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}(?:000000)?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})", stamp
        ):
            raise HistoryError("Observation observed_at must be RFC3339 with milliseconds.")
        observed_at = _instant(stamp)
        if observed_at > cutoff:
            raise HistoryError("Observation evidence is later than the decision cutoff.")
        if row["kind"] == "ads":
            if row.get("sku") is not None or not row.get("campaign_id", "") or not row["campaign_id"].strip():
                raise HistoryError("Ads observations require campaign_id and no SKU.")
        else:
            sku = row.get("sku")
            if not isinstance(sku, str) or not re.fullmatch(r"[0-9]+", sku):
                raise HistoryError("Observation SKU must be a numeric string.")
            if "sku" in options and sku != options["sku"]:
                raise HistoryError("Observation SKU does not match requested scope.")
        source = (row.get("source_sha256"), row.get("source_locator"))
        if any(not isinstance(value, str) or not value.strip() for value in source):
            raise HistoryError("Observation source_sha256 and source_locator are required.")
        key = (row["store"], observed_at, *source)
        if key in seen:
            raise HistoryError("Duplicate observation source key.")
        seen.add(key)


def fetch_history(options, resolved):
    """Strict history query using the shared fixed Go process."""
    _cutoff(options["as-of"])
    result = _go_process(["sku", options["sku"], "--store", options["store"],
                          "--from", resolved["from"], "--to", resolved["to"],
                          "--as-of", options["as-of"], "--format", "json"])
    report = _decode(result.stdout)
    if (not isinstance(report, dict) or not isinstance(report.get("tool"), dict)
            or report["tool"].get("schemaVersion") != "1"
            or report["tool"].get("name") != "ozondata-sku-pilot"
            or report["tool"].get("mode") != "cli"):
        raise HistoryError("Unsupported replay schema.", "history_unsupported")
    query = report.get("query")
    if not isinstance(query, dict) or any(query.get(k) != v for k, v in {
        "store": options["store"], "sku": options["sku"], "from": resolved["from"],
        "to": resolved["to"], "format": "json",
    }.items()):
        raise HistoryError("Replay query does not match requested scope.")
    as_of = query.get("asOf")
    if not isinstance(as_of, dict) or _instant(as_of.get("value")) != _instant(options["as-of"]):
        raise HistoryError("Replay cutoff does not match requested instant.")
    if "raw" in as_of and _instant(as_of["raw"]) != _instant(options["as-of"]):
        raise HistoryError("Conflicting replay cutoff metadata.")
    identity = report.get("identity")
    if identity is not None:
        if not isinstance(identity, dict):
            raise HistoryError("Invalid replay identity.")
        if "present" in identity and type(identity["present"]) is not bool:
            raise HistoryError("Invalid replay identity presence.")
        for key in ("store", "sku"):
            if identity.get("present") is True:
                if identity.get(key) != options[key]:
                    raise HistoryError("Replay identity conflicts with requested scope.")
            elif "present" not in identity and key in identity and identity[key] != options[key]:
                raise HistoryError("Replay identity conflicts with requested scope.")
    _check_observations(report, _instant(options["as-of"]))
    status = report.get("status")
    if status not in ("ok", "partial", "no_data") or (result.returncode == 4) != (status == "no_data"):
        raise HistoryError("Replay status and exit code disagree.")
    if "coverage" not in report or not isinstance(report["coverage"], dict):
        raise HistoryError("Replay coverage metadata missing.")
    for key in ("gaps", "sources", "unavailable"):
        # Go nil slices encode as null, not an empty JSON array.
        if key not in report or (report[key] is not None and not isinstance(report[key], list)):
            raise HistoryError("Replay coverage metadata missing.")
    return {key: report[key] for key in REPORT_FIELDS if key in report}, result.returncode


def _check_observations(value, cutoff):
    """Reject future evidence without filling gaps or suppressing conflicts."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("observedAt", "capturedAt") and item is not None:
                if item == "":
                    continue
                stamps = item if isinstance(item, list) else [item]
                for stamp in stamps:
                    if _instant(stamp) > cutoff:
                        raise HistoryError("Replay evidence is later than the decision cutoff.")
            else:
                _check_observations(item, cutoff)
    elif isinstance(value, list):
        for item in value:
            _check_observations(item, cutoff)


def project_report(report, command, include):
    fields = set(COMMON_FIELDS)
    if command in ("ops history", "ops review", "data sku") or "history" in include:
        fields.update(REPORT_FIELDS)
    if command == "data price":
        fields.add("content")
    if command == "data stock":
        fields.update(("inventory", "packReconciliation"))
    if "ops_metrics" in include and not command.startswith("data "):
        fields.update(METRIC_FIELDS)
    if "keywords" in include:
        fields.add("keywords")
    projected = {key: value for key, value in report.items() if key in fields}
    projected["included"] = ["history"] if command == "ops history" else include
    missing = sorted(key for key in fields if key not in report or report[key] is None)
    if missing:
        projected["missing_fields"] = missing
    projected["read_only"] = True
    if command == "ops review":
        projected["evidence_only"] = True
        projected["review_notice"] = "Evidence and gaps only; no operational decisions or recommendations."
    return projected


def _check_roster_offers(value, expected):
    """Go uses offerId/offerIds, not only the flat observation offer_id."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("offerId", "offerIds", "offer_id", "offer_ids"):
                offers = child if isinstance(child, list) else [child]
                for offer in offers:
                    if offer is None or offer == "":
                        continue
                    if not isinstance(offer, str) or offer != expected:
                        raise HistoryError("Replay offer identity conflicts with authoritative roster.")
            else:
                _check_roster_offers(child, expected)
    elif isinstance(value, list):
        for child in value:
            _check_roster_offers(child, expected)


def run(command, argv, stdin, stdout, stderr, environ):
    # environ intentionally unused: local replay does not require seller binding.
    try:
        options, include = parse_options(command, argv)
        if command == "data health" and not options:
            # Presence check only: no child process and no database access.
            present = BINARY.is_file()
            stdout.write(json.dumps({"installed": present, "read_only": True,
                                     "database_checked": False}) + "\n")
            return 0 if present else 2
        if command == "data observations":
            output = fetch_observations(options, argv)
            stdout.write(output)
            if "limit" in options or "cursor" in options:
                status = _decode(output)["status"]
                if status in ("uninitialized", "not_collected"):
                    _signal(stderr, "history_" + status)
                    return 2
                return 0
            return 0
        resolved = resolve_window(options)
        skus = [options["sku"]] if "sku" in options else table_skus(options["store"])
        roster = skus if isinstance(skus, Roster) else None
        if (roster is not None and roster.metadata["effective_utc"] is not None
                and _cutoff(options["as-of"]) < _instant(roster.metadata["effective_utc"])):
            raise HistoryError("Replay cutoff predates roster confirmation; historical membership is unknown.")
        outputs, codes = [], []
        for sku in skus:
            scoped = dict(options, sku=sku)
            try:
                report, code = fetch_history(scoped, resolved)
                if roster is not None:
                    _check_roster_offers(report, roster.offers[sku])
                if report["status"] == "no_data" and "sku" in options:
                    _signal(stderr, "history_no_data")
                output = project_report(report, command, include)
                output["window"] = resolved
                output["decision_cutoff"] = {"value": options["as-of"], "source": options["cutoff-source"]}
                if report["status"] in ("partial", "no_data"):
                    output["coverage_notice"] = "Replay is incomplete; inspect gaps and unavailable. No missing data was inferred."
            except HistoryError as exc:
                if "sku" in options:
                    raise
                _signal(stderr, exc.code)
                code = 2
                output = {"sku": sku, "status": "error", "error_code": exc.code,
                          "gaps": [{"reason": str(exc)}], "read_only": True}
            if "sku" not in options:
                output["sku"] = sku
            outputs.append(output)
            codes.append(code)
        if "sku" in options:
            output = outputs[0]
        else:
            output = {"store": options["store"], "items": outputs, "read_only": True,
                      "window": resolved, "roster_source": "operations/sku.md",
                      "decision_cutoff": {"value": options["as-of"], "source": options["cutoff-source"]},
                      "evidence_only": command == "ops review",
                      "status": ("no_data" if all(code == 4 for code in codes) else
                                 "partial" if any(item.get("status") != "ok" for item in outputs) else "ok")}
            output["roster"] = (dict(roster.metadata) if roster is not None else
                                {"status": "unverified", "historical_uncertainty": True})
            if all(code == 4 for code in codes):
                _signal(stderr, "history_no_data")
        stdout.write(json.dumps(output, ensure_ascii=False, allow_nan=False) + "\n")
        return 2 if 2 in codes else (4 if all(code == 4 for code in codes) else 0)
    except HistoryError as exc:
        _signal(stderr, exc.code)
        stderr.write(str(exc) + "\n")
        return 2


def preview_main(argv, stdout, stderr):
    """Standalone local preview only; never writes or invokes the replay adapter."""
    try:
        if len(argv) != 7 or argv[0] != "--preview-roster":
            raise HistoryError("Use --preview-roster --store STORE --version VERSION --effective UTC.", "usage_error")
        options = {}
        for key, value in zip(argv[1::2], argv[2::2]):
            if key not in ("--store", "--version", "--effective") or key in options:
                raise HistoryError("Invalid roster preview options.", "usage_error")
            options[key] = value
        suggestion = table_skus(options["--store"], preview=(options["--version"], options["--effective"]))
        stdout.write("Suggestion only: audit the entire roster and metadata, then explicitly change confirmed=no to confirmed=yes in operations/sku.md. No files changed.\n")
        stdout.write(suggestion + "\n")
        return 0
    except HistoryError as exc:
        stderr.write(str(exc) + "\n")
        return 2


if __name__ == "__main__":
    import sys
    sys.exit(preview_main(sys.argv[1:], sys.stdout, sys.stderr))
